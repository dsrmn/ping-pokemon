"""Invio singolo chiesto da dsr: tutte le occasioni in vendita adesso, anche
già segnalate. Non salva gli stati. Da non unire a main."""
import os, threading, time
from concurrent.futures import ThreadPoolExecutor
from cardtrader_api import CardTraderClient
from monitor import CONFIG_FILE, HISTORY_FILE, Notifier, build_settings, check_expansion, load_cards
from state import load_bot_state, load_json
from telegram_bot import Telegram

config, bot_state = load_json(CONFIG_FILE, {}), load_bot_state()
settings, history = build_settings(config, bot_state), load_json(HISTORY_FILE, {})
index, _, prices, _ = load_cards(config)
exps = {k: e for k, e in index["expansions"].items() if any(b in prices for b in e["blueprints"])}
stats = {"listings": 0, "ct_zero": 0, "no_cm": 0, "suspect_ref": 0, "closest": [], "near": [], "near_suspect": 0}
deals, done, lock, local = {}, [], threading.Lock(), threading.local()

def check(item):
    if not hasattr(local, "c"):
        local.c = CardTraderClient(os.environ["CARDTRADER_TOKEN"])
    try:
        products = local.c.get_marketplace_products_by_expansion(int(item[0]))
    except Exception as e:
        print("  !", item[1]["name"], str(e)[:120])
        return
    with lock:
        for card, found in check_expansion(item[1], products, settings, {}, history, prices, stats).items():
            deals.setdefault(card, []).extend(found)
        done.append(item[0])

with ThreadPoolExecutor(3) as pool:
    list(pool.map(check, exps.items()))
n = sum(map(len, deals.values()))
print(f"Espansioni {len(done)}/{len(exps)} · occasioni {n} su {len(deals)} carte")
if len(done) < 0.9 * len(exps):
    raise SystemExit("Scansione incompleta: non mando nulla")
tg = Telegram(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
ok = tg.send(f"📬 <b>Le occasioni in vendita adesso: {n}</b>\nLe avevi chieste tutte: ci sono anche quelle già segnalate.")
time.sleep(1)
notifier = Notifier(tg, {"paused": False}, {}, 60, False)
notifier.send(deals)
print(f"Intestazione: {ok} · messaggi {notifier.msgs} · occasioni {notifier.total}/{n} · formati {notifier.bot_state.get('last_formats')}")
if notifier.total < n:
    raise SystemExit("Non tutte mandate")
