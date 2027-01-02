"""
Verifica quotidiana: il bot sta perdendo occasioni?

    python verifica.py foto            (workflow "Verifica quotidiana")
        Scarica tutto il mercato per conto suo, cerca le occasioni con le regole
        del bot come se non ne avesse ancora segnalata nessuna e segna quali il
        bot ha già segnalato. Scrive verifica.json. Non manda messaggi e non
        tocca gli stati del bot.
    python verifica.py rapporto FILE   (senza rete)
        FILE = verifica.json del ramo "verifica-dati". Va lanciato dalla versione
        più recente di main: ciò che il bot ha segnalato nel frattempo non conta.
"""
import json
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from cardtrader_api import CardTraderClient
from monitor import CONFIG_FILE, SUSPICIOUS_DISCOUNT, build_settings, check_expansion, load_cards
from state import load_bot_state, load_json, load_sent_alerts, now

FILE = "verifica.json"
WORKERS = 3              # circa 3 richieste al secondo: il limite di Cardtrader è 10
MAX_SECONDS = 15 * 60
KEEP = ("name", "expansion", "language", "condition", "price", "ref", "profit", "margin", "discount",
        "seller", "alert_key", "url")


def status(x, sent, bot_state, renotify_pct):
    """Cosa ha fatto il bot di questa occasione."""
    previous = sent.get(x["alert_key"])
    if previous:
        cents = previous.get("p")
        dropped = not cents or x["price"] * 100 <= cents * (1 - renotify_pct / 100)
        return "ribasso non segnalato" if dropped else "segnalata"
    if bot_state.get("paused"):
        return "bot in pausa"
    seen = bot_state.get("max_listing_id")
    if not seen:
        return "da ricontrollare"   # il bot non ha ancora fatto un giro con questa versione
    return "nuova" if int(x["alert_key"].split(":")[1]) > seen else "persa"


MISSED = ("persa", "ribasso non segnalato", "da ricontrollare")


def take_photo():
    config, bot_state, sent = load_json(CONFIG_FILE, {}), load_bot_state(), load_sent_alerts()
    settings = build_settings(config, bot_state)
    index, _, prices, age_h = load_cards(config)
    expansions = {k: e for k, e in index["expansions"].items() if any(b in prices for b in e["blueprints"])}
    stats = {"listings": 0, "ct_zero": 0, "no_cm": 0, "suspect_ref": 0, "closest": [], "near": [], "near_suspect": 0}
    start, lock, local = time.time(), threading.Lock(), threading.local()
    deals, done = [], []

    def check(item):
        exp_id, exp = item
        if time.time() - start > MAX_SECONDS:
            return
        if not hasattr(local, "client"):
            local.client = CardTraderClient(os.environ["CARDTRADER_TOKEN"])
        try:
            products = local.client.get_marketplace_products_by_expansion(int(exp_id))
        except Exception as e:
            print(f"  ! {exp['name']}: {str(e)[:120]}")
            return
        with lock:   # le risposte sono grandi: si tengono solo le occasioni
            for card, found in check_expansion(exp, products, settings, {}, {}, prices, stats).items():
                deals.extend(dict(x, name=card) for x in found)
            done.append(exp_id)

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(check, expansions.items()))
    photo = {
        "start": start, "expansions": len(done), "expansions_total": len(expansions),
        "listings": stats["listings"], "prices_age_h": None if age_h is None else round(age_h, 1),
        "deals": [{k: x.get(k) for k in KEEP} | {"status": status(x, sent, bot_state, settings["renotify_pct"])}
                  for x in sorted(deals, key=lambda x: -x["profit"])],
        # guadagno sopra soglia ma saltate perché il prezzo Cardmarket è incoerente
        "skipped": [list(c[:7]) for c in sorted(stats["closest"], key=lambda c: -c[0]) if c[7]],
    }
    with open(FILE, "w", encoding="utf-8") as f:
        json.dump(photo, f, ensure_ascii=False, indent=1)
    print(f"Espansioni {len(done)}/{len(expansions)} · occasioni in vendita {len(deals)} · {round(time.time() - start)} s")
    if len(done) < 0.9 * len(expansions):
        sys.exit("Fotografia incompleta")


def build_report(photo, sent, bot_state, renotify_pct):
    missed = [x for x in photo["deals"] if x["status"] in MISSED
              and status(x, sent, bot_state, renotify_pct) != "segnalata"]
    day = (now() - timedelta(days=1)).date()
    alerts = [v for v in sent.values() if v.get("n")]
    per_day = Counter(v.get("d") for v in alerts)
    week = [per_day.get((day - timedelta(days=i)).isoformat(), 0) for i in range(1, 8)]
    yesterday = [v for v in alerts if v.get("d") == day.isoformat()]
    counts = ", ".join(f"{k} {n}" for k, n in Counter(x["status"] for x in photo["deals"]).most_common())
    lines = [
        f"Foto del {datetime.fromtimestamp(photo['start'], now().tzinfo).strftime('%d/%m alle %H:%M')}: "
        f"{photo['expansions']}/{photo['expansions_total']} espansioni, {photo['listings']} inserzioni, "
        f"prezzi Cardmarket di {photo['prices_age_h']} ore fa",
        f"Ultimo giro del bot riuscito: {bot_state.get('last_run_at')} · ultimi formati: {bot_state.get('last_formats')}",
        f"Occasioni in vendita: {len(photo['deals'])}" + (f" · {counts}" if counts else ""),
        f"Avvisi del {day.strftime('%d/%m')}: {len(yesterday)} (media dei 7 giorni prima: {sum(week) / 7:.0f})"
        f" · guadagno da 20 € in su: {sum((v.get('g') or 0) >= 20 for v in yesterday)}",
        f"Saltate per prezzo Cardmarket incoerente: {len(photo['skipped'])}",
    ]
    for profit, margin, name, exp, price, ref, lang in photo["skipped"][:10]:
        lines.append(f"- {name} · {exp} · {lang} · {price:.2f} € contro {ref:.2f} € (+{profit:.2f} €, +{margin}%)")
    lines.append(f"OCCASIONI NON SEGNALATE: {len(missed)}")
    for x in missed[:25]:
        lines.append(f"- {x['name']} · {x['expansion']} · {x['language']} · {x['condition']} · {x['price']:.2f} €"
                     f" contro {x['ref']:.2f} € (+{x['profit']:.2f} €, +{x['margin']}%"
                     f"{', sospetta' if x['discount'] >= SUSPICIOUS_DISCOUNT else ''})"
                     f" · {x['seller']} · {x['status']} · {x['url']}")
    return "\n".join(lines), missed


def main():
    if sys.argv[1:] == ["foto"]:
        return take_photo()
    if len(sys.argv) != 3 or sys.argv[1] != "rapporto":
        sys.exit(__doc__)
    with open(sys.argv[2], encoding="utf-8") as f:
        photo = json.load(f)
    bot_state = load_bot_state()
    renotify = build_settings(load_json(CONFIG_FILE, {}), bot_state)["renotify_pct"]
    print(build_report(photo, load_sent_alerts(), bot_state, renotify)[0])


if __name__ == "__main__":
    main()
