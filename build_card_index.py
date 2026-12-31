"""
Costruisce cards_index.json: tutte le carte Pokémon su Cardtrader con rarità
Double Rare o superiore (config.json → allowed_rarities), raggruppate per
espansione. Non serve una lista di carte: entra tutto ciò che ha la rarità giusta.

Il raggruppamento per espansione serve a monitor.py, che così scarica le
inserzioni di un'intera espansione con UNA richiesta.

Le altre rarità (comuni, rare, promo, ...) finiscono in cards_index_extra.json
se valgono almeno extra_cards.min_price_eur sul listino Cardmarket, escluse
extra_cards.excluded_rarities. Sono in un file a parte perché cards_index.json
lo legge anche ping-ebay-lotti.

Salva anche rarities_seen.json: tutte le rarità trovate su Cardtrader con
il numero di carte, per capire che nome usare se ne vuoi aggiungere una.

Viene lanciato:
  - a mano dal workflow "Build card index";
  - da solo ogni lunedì (per i set nuovi);
  - dal monitor, in automatico, se cambi allowed_rarities o l'indice manca.

Uso:
    python build_card_index.py               # ricostruisce sempre
    python build_card_index.py --if-outdated # solo se le rarità sono cambiate
"""
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

import listino
from cardtrader_api import CardTraderClient

CONFIG_FILE = "config.json"
INDEX_FILE = "cards_index.json"
RARITIES_FILE = "rarities_seen.json"
INDEX_VERSION = 2
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def normalize(text) -> str:
    return " ".join(str(text).split()).lower()


def find_prop(bp, *needles):
    """Cerca nelle proprietà della blueprint una chiave che contenga una
    delle parole date (Cardtrader usa nomi come 'pokemon_rarity')."""
    for container in (bp.get("fixed_properties"), bp.get("properties_hash"), bp):
        if not isinstance(container, dict):
            continue
        for key, value in container.items():
            if any(n in key.lower() for n in needles) and value not in (None, "") \
                    and not isinstance(value, (dict, list)):
                return str(value).strip()
    return None


def find_image(bp):
    """URL dell'immagine (preferita la versione media 'show')."""
    found = {}

    def walk(obj, path):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, path + [k.lower()])
        elif isinstance(obj, str) and obj.lower().split("?")[0].endswith(IMAGE_EXT):
            found[".".join(path)] = obj

    walk({k: v for k, v in bp.items() if "image" in k.lower()}, [])
    if not found:
        return None
    order = ("show", "preview", "url")
    best = sorted(found.items(), key=lambda kv: next((i for i, w in enumerate(order) if w in kv[0]), 9))[0][1]
    if best.startswith("/"):
        best = "https://www.cardtrader.com" + best
    return best


def find_cardmarket_ids(bp):
    """ID prodotto Cardmarket della carta, se Cardtrader li fornisce
    (campo tipo 'card_market_ids'): servono a verificare l'abbinamento."""
    for key, value in bp.items():
        if "card_market" in key.lower() or "cardmarket" in key.lower():
            vals = value if isinstance(value, list) else [value]
            out = []
            for v in vals:
                try:
                    out.append(int(v))
                except (TypeError, ValueError):
                    pass
            return out
    return []


def rarities_fingerprint(config) -> str:
    rar = sorted(normalize(r) for r in config["allowed_rarities"])
    extra = config.get("extra_cards") or {}
    if extra.get("enabled"):
        rar.append(["extra", extra.get("min_price_eur", 1),
                    sorted(normalize(r) for r in extra.get("excluded_rarities", []))])
    return hashlib.sha1(json.dumps(rar).encode()).hexdigest()[:12]


def index_is_current(config) -> bool:
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            idx = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return (isinstance(idx, dict) and idx.get("version") == INDEX_VERSION
            and idx.get("fingerprint") == rarities_fingerprint(config))


def load_previous_index(path=INDEX_FILE):
    """Espansioni dell'indice attuale ({id: dati}), per riusarle se Cardtrader
    non risponde su un set durante la ricostruzione. {} se non c'è."""
    try:
        with open(path, encoding="utf-8") as f:
            idx = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    exps = idx.get("expansions") if isinstance(idx, dict) else None
    return exps if isinstance(exps, dict) else {}


def reuse_previous(prev_exp, allowed):
    """Le carte di un'espansione prese dall'indice precedente, solo per le
    rarità ancora monitorate. None se non ne resta nessuna."""
    if not isinstance(prev_exp, dict) or not isinstance(prev_exp.get("blueprints"), dict):
        return None
    kept = {bp_id: bp for bp_id, bp in prev_exp["blueprints"].items()
            if isinstance(bp, dict) and normalize(bp.get("rarity") or "") in allowed}
    return (prev_exp | {"blueprints": kept}) if kept else None


def reuse_previous_extra(prev_exp, allowed, excluded, guide, min_price):
    """Come reuse_previous, per le carte in più (cards_index_extra.json): solo
    le rarità non monitorate e non escluse che valgono ancora almeno
    min_price sul listino di oggi. None se non ne resta nessuna."""
    if not isinstance(prev_exp, dict) or not isinstance(prev_exp.get("blueprints"), dict):
        return None
    kept = {}
    for bp_id, bp in prev_exp["blueprints"].items():
        if not isinstance(bp, dict):
            continue
        rarity = normalize(bp.get("rarity") or "")
        if not rarity or rarity in allowed or rarity in excluded:
            continue
        price = listino.card_price(bp, guide)
        if price and max(price.get("low", 0), price.get("low_rev", 0)) >= min_price:
            kept[bp_id] = bp
    return (prev_exp | {"blueprints": kept}) if kept else None


def main():
    with open(CONFIG_FILE, encoding="utf-8") as f:
        config = json.load(f)

    if "--if-outdated" in sys.argv and index_is_current(config):
        print("Indice carte già aggiornato, niente da fare.")
        return

    token = os.environ.get("CARDTRADER_TOKEN")
    if not token:
        sys.exit("Errore: variabile d'ambiente CARDTRADER_TOKEN non impostata.")

    client = CardTraderClient(token)
    allowed = {normalize(r) for r in config["allowed_rarities"]}

    extra_cfg = config.get("extra_cards") or {}
    extra_excluded = {normalize(r) for r in extra_cfg.get("excluded_rarities", [])}
    guide = None
    try:
        guide = listino.download_guide()
    except Exception as e:
        print(f"  ! Listino Cardmarket non scaricato, carte in più non aggiornate: {e}")
    extra_out = {}
    extra_total = 0

    print("Recupero l'ID del gioco Pokémon...")
    game_id = client.get_pokemon_game_id()
    print(f"  -> game_id = {game_id}")
    expansions = client.get_expansions(game_id)
    print(f"  -> {len(expansions)} espansioni Pokémon")

    previous = load_previous_index()
    use_extra = bool(guide) and bool(extra_cfg.get("enabled"))
    previous_extra = load_previous_index(listino.EXTRA_INDEX_FILE) if use_extra else {}
    out = {}
    seen = Counter()
    total = 0
    failed = reused = 0
    for i, exp in enumerate(expansions, 1):
        exp_id = exp["id"]
        exp_name = exp.get("name", str(exp_id))
        if i % 50 == 0 or i == len(expansions):
            print(f"[{i}/{len(expansions)}] ...")
        try:
            blueprints = client.get_blueprints_for_expansion(exp_id)
        except Exception as e:
            failed += 1
            old = reuse_previous(previous.get(str(exp_id)), allowed)
            old_extra = None
            if use_extra and not listino.is_chinese(exp):
                old_extra = reuse_previous_extra(previous_extra.get(str(exp_id)), allowed, extra_excluded,
                                                 guide, extra_cfg.get("min_price_eur", 1))
            if old is None and old_extra is None:
                print(f"  ! Errore sul set '{exp_name}', salto: {e}")
                continue
            # Cardtrader non risponde per questo set: teniamo le carte
            # dell'indice precedente invece di perderle fino alla prossima
            # ricostruzione (anche quelle in più, di cards_index_extra.json)
            n_old = len(old["blueprints"]) if old else 0
            n_old_extra = len(old_extra["blueprints"]) if old_extra else 0
            print(f"  ! Errore sul set '{exp_name}', tengo le {n_old} carte "
                  f"(+{n_old_extra} in più) dell'indice precedente: {e}")
            reused += 1
            if old:
                out[str(exp_id)] = old
                total += n_old
            if old_extra:
                extra_out[str(exp_id)] = old_extra
                extra_total += n_old_extra
            continue

        kept = {}
        extra_kept = {}
        for bp in blueprints:
            if not isinstance(bp, dict) or "id" not in bp:
                continue
            rarity = find_prop(bp, "rarity")
            if not rarity:
                continue  # prodotti sigillati, accessori, ecc.
            seen[rarity] += 1
            high = normalize(rarity) in allowed
            if not high and (not guide or not extra_cfg.get("enabled") or normalize(rarity) in extra_excluded
                             or listino.is_chinese(exp)):
                continue
            card = {
                "name": bp.get("name"),
                "number": find_prop(bp, "collector_number", "card_number"),
                "rarity": rarity,
                "image": find_image(bp),
                "cm_ids": find_cardmarket_ids(bp),
            }
            if high:
                kept[str(bp["id"])] = card
                continue
            price = listino.card_price(card, guide)
            if price and max(price.get("low", 0), price.get("low_rev", 0)) >= extra_cfg.get("min_price_eur", 1):
                extra_kept[str(bp["id"])] = card
        if extra_kept:
            extra_out[str(exp_id)] = {
                "name": exp_name,
                "code": (exp.get("code") or "").lower(),
                "blueprints": extra_kept,
            }
            extra_total += len(extra_kept)
        if kept:
            out[str(exp_id)] = {
                "name": exp_name,
                "code": (exp.get("code") or "").lower(),
                "blueprints": kept,
            }
            total += len(kept)

    print("\n=== RISULTATO ===")
    print(f"Carte da monitorare: {total} in {len(out)} espansioni")
    if failed:
        print(f"Espansioni con errore Cardtrader: {failed} (riprese dall'indice precedente: {reused})")
    with_img = sum(1 for e in out.values() for b in e["blueprints"].values() if b.get("image"))
    print(f"Con immagine: {with_img}/{total}")
    print("\nRarità trovate su Cardtrader (✓ = monitorata):")
    for r, n in seen.most_common():
        print(f"  {'✓' if normalize(r) in allowed else ' '} {r}: {n}")
    unused = sorted(allowed - {normalize(r) for r in seen})
    if unused:
        print("\nRarità in config.json che Cardtrader non usa (nome sbagliato?): " + ", ".join(unused))

    if total == 0:
        sys.exit("Nessuna carta trovata: controlla allowed_rarities con l'elenco qui sopra. Indice NON salvato.")

    with open(INDEX_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "version": INDEX_VERSION,
            "fingerprint": rarities_fingerprint(config),
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "expansions": out,
        }, f, indent=1, ensure_ascii=False)
    with open(RARITIES_FILE, "w", encoding="utf-8") as f:
        json.dump({r: {"cards": n, "monitored": normalize(r) in allowed} for r, n in seen.most_common()},
                  f, indent=1, ensure_ascii=False)
    print(f"\nSalvato in {INDEX_FILE} e {RARITIES_FILE}")
    if guide:
        extra_index = {"version": INDEX_VERSION, "expansions": extra_out}
        with open(listino.EXTRA_INDEX_FILE, "w", encoding="utf-8") as f:
            json.dump(extra_index, f, indent=1, ensure_ascii=False)
        print(f"Carte in più (altre rarità): {extra_total}, salvate in {listino.EXTRA_INDEX_FILE}")
        listino.write_prices(guide, {"expansions": out}, extra_index)


if __name__ == "__main__":
    main()
