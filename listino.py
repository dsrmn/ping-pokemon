"""
Prezzi dal listino ufficiale di Cardmarket ("Price Guide"), scaricabile da
tutti e aggiornato una volta al giorno: UN file con tutte le carte Pokémon.
L'abbinamento usa l'ID prodotto Cardmarket che Cardtrader dà per ogni carta.

Salva listino_prices.json, usato da monitor.py per le carte di
cards_index.json e di cards_index_extra.json:
  {"updated": "...", "cards": {blueprint_id: {"low", "trend", "low_rev",
   "trend_rev", "capped", "capped_rev"}}}

"low" è il più basso tra minimo e trend: quando il minimo supera il trend, in
vendita ci sono solo copie a prezzo gonfiato, a cui la carta non si vende
("capped" segna questi casi). Senza trend non ci sono vendite: niente prezzo.

I file cards_index.json e cardmarket_prices.json (TCGdex) restano com'erano
perché li legge anche ping-ebay-lotti.

Uso:  python listino.py
"""
import json
import re
import sys
from datetime import datetime, timezone

import requests

URL = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json"
INDEX_FILE = "cards_index.json"
EXTRA_INDEX_FILE = "cards_index_extra.json"
LISTINO_FILE = "listino_prices.json"
MIN_PRODUCTS = 10000  # sotto, il file è incompleto
CHINESE_CODE = re.compile(r"^(cs[\dmvbgu]|cbb)")


def is_chinese(exp):
    """Set cinesi: niente inserzioni inglesi o giapponesi, inutile guardarli."""
    name = (exp.get("name") or "").lower()
    return "chinese" in name or bool(CHINESE_CODE.match((exp.get("code") or "").lower()))


def number(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return round(float(value), 2) if ok else None


def convert(row):
    """Riga del listino -> prezzi per il bot, None se non c'è un prezzo credibile."""
    out = {}
    for low_key, trend_keys, suffix in (("low", ("trend", "avg30"), ""),
                                        ("low-holo", ("trend-holo", "avg30-holo"), "_rev")):
        low = number(row.get(low_key))
        trend = next((t for t in (number(row.get(k)) for k in trend_keys) if t), None)
        if not low or not trend:
            continue
        out["low" + suffix] = min(low, trend)
        out["trend" + suffix] = trend
        if low > trend:
            out["capped" + suffix] = True
    return out or None


def download_guide():
    """{idProduct: prezzi}. Solleva un errore se il listino non è utilizzabile."""
    resp = requests.get(URL, timeout=120)
    resp.raise_for_status()
    rows = resp.json().get("priceGuides") or []
    if len(rows) < MIN_PRODUCTS:
        raise ValueError(f"listino incompleto: {len(rows)} prodotti")
    return {r["idProduct"]: p for r in rows if (p := convert(r))}


def card_price(bp, guide):
    """Prezzi di una carta; None se manca o se l'abbinamento è ambiguo."""
    found = [guide[i] for i in bp.get("cm_ids") or [] if i in guide]
    return found[0] if len(found) == 1 else None


def write_prices(guide, *indexes):
    cards = {}
    for index in indexes:
        for exp in index.get("expansions", {}).values():
            if is_chinese(exp):
                continue
            for bp_id, bp in exp["blueprints"].items():
                price = card_price(bp, guide)
                if price:
                    cards[bp_id] = price
    with open(LISTINO_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "cards": cards},
                  f, separators=(",", ":"), sort_keys=True)
        f.write("\n")
    print(f"Listino Cardmarket: prezzo per {len(cards)} carte, salvato in {LISTINO_FILE}")


def main():
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            index = json.load(f)
    except FileNotFoundError:
        sys.exit("cards_index.json mancante: esegui prima build_card_index.py")
    try:
        with open(EXTRA_INDEX_FILE, encoding="utf-8") as f:
            extra = json.load(f)
    except FileNotFoundError:
        extra = {}
    try:
        guide = download_guide()
    except (requests.RequestException, ValueError, KeyError) as e:
        sys.exit(f"Listino Cardmarket non scaricato ({e}): resta il file di ieri.")
    write_prices(guide, index, extra)


if __name__ == "__main__":
    main()
