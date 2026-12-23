"""File di stato del bot, salvati nel repository dal workflow a ogni giro.

  bot_state.json      pausa, impostazioni cambiate da Telegram, ultimo riepilogo
  sent_alerts.json    inserzioni già notificate (con prezzo e data)
  price_history.json  una mediana al giorno per ogni versione di carta
"""
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Rome")
CONFIG_FILE = "config.json"
BOT_STATE_FILE = "bot_state.json"
SENT_ALERTS_FILE = "sent_alerts.json"
HISTORY_FILE = "price_history.json"


def now():
    return datetime.now(TZ)


def today():
    return now().date().isoformat()


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data, indent=2, compact=False):
    # scrive su un file temporaneo e poi lo sostituisce in un colpo solo: se il
    # giro viene interrotto a metà scrittura il file vecchio resta intatto
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        else:
            json.dump(data, f, indent=indent, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def load_bot_state():
    st = load_json(BOT_STATE_FILE, {})
    st.setdefault("paused", False)
    st.setdefault("overrides", {})
    st.setdefault("telegram_offset", 0)
    st.setdefault("last_summary_date", None)
    return st


def effective_profit(config, bot_state):
    """(guadagno netto minimo in €, margine minimo in %) per segnalare un'occasione."""
    crit = config["deal_criteria"]
    ov = bot_state["overrides"]
    return (ov.get("min_profit_eur", crit.get("min_profit_eur", 5)),
            ov.get("min_profit_pct", crit.get("min_profit_pct", 10)))


def load_sent_alerts():
    """{chiave: {"p": prezzo_cent, "d": data, "n": carta, "s": sconto%}}.
    Converte il vecchio formato (lista di chiavi)."""
    raw = load_json(SENT_ALERTS_FILE, {})
    if isinstance(raw, list):
        d = today()
        return {k: {"p": None, "d": d} for k in raw}
    return raw


def prune_sent_alerts(sent, days):
    limit = (now() - timedelta(days=days)).date().isoformat()
    return {k: v for k, v in sent.items() if (v.get("d") or "") >= limit}


def effective_min_reference(config, bot_state):
    """Prezzo di riferimento minimo in € (sotto questo la carta è ignorata)."""
    return bot_state["overrides"].get(
        "min_reference_eur", config["deal_criteria"].get("min_reference_eur", 2.0))
