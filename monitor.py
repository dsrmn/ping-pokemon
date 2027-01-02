"""
Esegue UNA scansione dei prezzi Cardtrader delle carte Pokémon Double Rare o
superiore (cards_index.json) e notifica su Telegram le occasioni.
Pensato per essere lanciato da GitHub Actions ogni 15-20 minuti.

CARTE: quelle di cards_index.json (Double Rare o superiore) più quelle di
cards_index_extra.json (tutte le altre rarità di un certo valore).

PREZZO DI RIVENDITA: prezzo minimo ("From") della carta su Cardmarket
(deal_criteria.sell_price = "low", oppure "trend"), scaricato una volta al
giorno da listino.py (listino_prices.json); se il minimo supera il trend si usa
il trend, perché le copie rimaste sono a prezzo gonfiato. Senza listino si usano
i prezzi TCGdex di update_cardmarket_prices.py (cardmarket_prices.json). Per le
reverse holo il prezzo delle reverse. Le carte senza prezzo Cardmarket
vengono saltate.

OCCASIONE: inserzione Cardtrader (di un venditore CT Zero se ct_zero_only) che,
rivenduta su Cardmarket, lascia un guadagno netto di almeno min_profit_eur €
e almeno min_profit_pct % del prezzo d'acquisto:
    guadagno = rivendita × (1 − cardmarket_fee_pct) − extra_cost_per_card_eur − prezzo
Carte con prezzo Cardmarket sotto min_reference_eur ignorate. Se anche la
mediana delle inserzioni Cardtrader (stessa lingua) sta sotto il prezzo
massimo d'acquisto, il prezzo Cardmarket è probabilmente di un'altra versione:
niente avviso. Un'inserzione già notificata torna solo se scende ancora di
notifications.renotify_if_cheaper_pct%.

QUASI OCCASIONE: guadagno netto di almeno daily_summary.near_deal_min_profit_eur €
ma sotto una delle due soglie. Niente messaggio singolo: finisce solo nel
riepilogo serale.

CARTA PER CARTA: la risposta di Cardtrader per espansione può restare ferma per
ore. Le carte che valgono abbastanza da poter dare un'occasione si chiedono
quindi anche una per una (refresh_cards) e vale quella risposta.

INVIO: le occasioni partono appena trovate, un'espansione alla volta, in
messaggi da MAX_LISTINGS_PER_MESSAGE inserzioni per carta: nessuna aspetta il
giro dopo. Quelle che Telegram rifiuta non vengono segnate e si ritentano al
giro dopo. Se il giro si interrompe gli stati si salvano lo stesso.

Lo storico (price_history.json) tiene il trend Cardmarket di ogni giorno,
per il riepilogo serale delle carte salite/scese.

Variabili d'ambiente: CARDTRADER_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Opzioni: --dry-run  stampa i messaggi nel log senza mandarli né salvare nulla
"""
import html
import os
import signal
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from cardtrader_api import CardTraderClient
from state import (TZ, CONFIG_FILE, HISTORY_FILE, SENT_ALERTS_FILE, BOT_STATE_FILE,
                   now, today, load_json, save_json, load_bot_state, load_sent_alerts,
                   prune_sent_alerts, effective_profit, effective_min_reference)
from telegram_bot import Telegram

INDEX_FILE = "cards_index.json"
EXTRA_INDEX_FILE = "cards_index_extra.json"
PRICES_FILE = "cardmarket_prices.json"
LISTINO_FILE = "listino_prices.json"
PRICES_MAX_AGE_HOURS = 48
INDEX_VERSION = 2

CONDITION_ORDER = ["Mint", "Near Mint", "Slightly Played", "Moderately Played", "Played", "Poor"]
CONDITION_SHORT = {"Mint": "M", "Near Mint": "NM", "Slightly Played": "SP",
                   "Moderately Played": "MP", "Played": "PL", "Poor": "PO"}
LANG_LABEL = {"en": "🇬🇧 Inglese", "jp": "🇯🇵 Giapponese"}
LANG_ALIASES = {"ja": "jp", "jap": "jp", "japanese": "jp", "english": "en"}
MAX_LISTINGS_PER_MESSAGE = 5
MAX_SEND_FAILS = 3  # invii Telegram rifiutati di fila dopo cui si aspetta il prossimo giro
TREND_DAYS = (7, 30)  # confronti col trend Cardmarket di giorni fa, nei messaggi
RISING_PCT = 25  # da questo aumento il messaggio avvisa che il prezzo è salito da poco
MAX_TREND_RATIO = 10  # oltre 10 volte in più o in meno è quasi sempre un errore, non un trend
HISTORY_MIN_EUR = 2  # sotto questo trend niente storico: al riepilogo serale non serve
SELL_LABEL = ["low"]  # impostato da main() per i messaggi
SUSPICIOUS_DISCOUNT = 80  # oltre questo sconto il riferimento è probabilmente falsato


def condition_rank(condition_name):
    try:
        return CONDITION_ORDER.index(condition_name)
    except ValueError:
        return None


def find_prop(product, *needles):
    props = product.get("properties_hash", {}) or {}
    for key, value in props.items():
        if any(n in key.lower() for n in needles):
            return value
    return None


def is_true(value):
    return value is True or str(value).lower() in ("true", "1", "yes")


def is_graded_or_altered(product):
    """Carta gradata, alterata o firmata: prezzi a parte, mai un'occasione.
    Ogni proprietà si controlla da sola: find_prop con più nomi insieme
    restituiva solo la prima trovata ("signed": False) e una carta alterata
    passava."""
    return bool(product.get("graded")) or any(is_true(find_prop(product, k))
                                              for k in ("graded", "altered", "signed"))


def get_language(product):
    """Codice lingua dell'inserzione ('en', 'jp', ...) o None se manca."""
    value = find_prop(product, "language")
    if value in (None, ""):
        return None
    v = str(value).strip().lower()
    return LANG_ALIASES.get(v, v)


def is_ct_zero(product):
    """Il venditore spedisce tramite CT Zero (hub di Cardtrader)."""
    user = product.get("user") or {}
    for obj in (user, product):
        for key in ("can_sell_via_hub", "ct_zero", "hub"):
            if obj.get(key) is True:
                return True
    return False


def eur(value):
    return f"{value:.2f} €".replace(".", ",")


def flag(country_code):
    if not country_code or len(country_code) != 2 or not country_code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in country_code.upper())


# ---------------------------------------------------------------------------
# Storico prezzi
# ---------------------------------------------------------------------------

def value_days_ago(series, days):
    for delta in (days, days + 1, days - 1):
        day = (now() - timedelta(days=delta)).date().isoformat()
        if day in series:
            return series[day] / 100
    return None


def trend_changes(series, current):
    """{giorni: variazione %} del trend Cardmarket rispetto a 7 e 30 giorni fa,
    solo per i periodi già coperti dallo storico."""
    out = {}
    for days in TREND_DAYS:
        old = value_days_ago(series, days)
        if old and current and 1 / MAX_TREND_RATIO <= current / old <= MAX_TREND_RATIO:
            out[days] = round((current / old - 1) * 100)
    return out


def prune_history(history, keep_days):
    limit = (now() - timedelta(days=keep_days)).date().isoformat()
    for key in list(history):
        history[key] = {d: c for d, c in history[key].items() if d >= limit}
        if not history[key]:
            del history[key]


# ---------------------------------------------------------------------------
# Scansione
# ---------------------------------------------------------------------------

# Errori di fila di Cardtrader dopo cui il giro si ferma e risulta fallito
MAX_ERRORS_IN_A_ROW = 15


def is_reverse(product):
    return is_true(find_prop(product, "reverse"))


def resale(cm, reverse, settings):
    """Prezzo di rivendita su Cardmarket e incasso netto (commissione e costi tolti)."""
    if settings["sell_price"] == "trend":
        sell = cm.get("trend_rev") if reverse else cm.get("trend")
    else:
        sell = cm.get("low_rev") if reverse else cm.get("low")
    if not sell:
        return None, None
    net = sell * (1 - settings["fee_pct"] / 100) - settings["extra_cost"]
    return sell, net


def max_buy_price(net, settings):
    """Prezzo massimo d'acquisto per guadagnare almeno min_profit € e min_pct %."""
    return min(net - settings["min_profit"], net / (1 + settings["min_pct"] / 100))


def can_give_deal(bp, cm, settings):
    """La carta vale abbastanza perché una sua copia possa essere un'occasione?"""
    if not cm or (bp.get("name") or "").lower() in settings["excluded"]:
        return False
    for reverse in (False, True):
        ref, net = resale(cm, reverse, settings)
        if ref and ref >= settings["min_reference"] and max_buy_price(net, settings) > 0:
            return True
    return False


def deals_for_group(bp_id, bp, exp, reverse, eligible, settings, sent_alerts, cm, stats):
    """Occasioni tra le inserzioni di UNA carta (normale o reverse holo): carte
    che, rivendute su Cardmarket, lasciano un guadagno netto sufficiente.
    Le quasi occasioni finiscono in stats["near"]."""
    found = []
    ref, net = resale(cm, reverse, settings)
    if not ref or ref < settings["min_reference"]:
        return found
    max_price = max_buy_price(net, settings)
    # per il log: la migliore inserzione CT Zero della carta, anche sotto soglia
    cands = [(x, p) for x, p, hub in eligible if hub or not settings["ct_zero_only"]]
    if cands:
        x, p = min(cands, key=lambda c: c[0])
        already = sent_alerts.get(f"{bp_id}:{p.get('id')}")
        # penultimo campo: scartata perché il prezzo Cardmarket è incoerente
        stats["closest"].append((round(net - x, 2), round((net - x) / x * 100), bp.get("name"),
                                 exp["name"], x, ref, get_language(p) or "?", False,
                                 (already or {}).get("d") or ("?" if already else None)))
    # sotto questo prezzo (ma sopra max_price) è una quasi occasione
    near_price = net - settings["near_min_profit"]
    if max(max_price, near_price) <= 0:
        return found
    if len(eligible) >= 3:
        median_ct = statistics.median_low([x for x, _, _ in eligible])
        if median_ct <= max_price:
            # quasi tutte le inserzioni sarebbero "occasioni": il prezzo
            # Cardmarket è di un'altra carta o è sballato -> nessun avviso
            stats["suspect_ref"] += 1
            if cands:
                # nel log "più vicine" non deve sembrare un'occasione persa
                stats["closest"][-1] = stats["closest"][-1][:7] + (True,) + stats["closest"][-1][8:]
            return found
        if median_ct <= near_price:
            # stesso controllo per le quasi occasioni
            stats["near_suspect"] += 1
            near_price = 0

    for price, p, hub in eligible:
        if settings["ct_zero_only"] and not hub:
            continue
        country = (p.get("user") or {}).get("country_code")
        if settings["deal_countries"] and country not in settings["deal_countries"]:
            continue
        if price > max_price:
            if price <= near_price:
                stats["near"].append({
                    "name": bp.get("name") or "?", "expansion": exp["name"], "rarity": bp.get("rarity"),
                    "language": get_language(p) or "?", "reverse": reverse,
                    "condition": CONDITION_SHORT.get((p.get("properties_hash") or {}).get("condition"), "?"),
                    "price": price, "ref": round(ref, 2), "profit": round(net - price, 2),
                    "margin": round((net - price) / price * 100),
                    "url": f"https://www.cardtrader.com/en/cards/{bp_id}"})
            continue
        alert_key = f"{bp_id}:{p.get('id')}"
        previous = sent_alerts.get(alert_key)
        cheaper_than = None
        if previous is not None:
            prev_cents = previous.get("p")
            if not prev_cents or price * 100 > prev_cents * (1 - settings["renotify_pct"] / 100):
                continue
            cheaper_than = prev_cents / 100
        user = p.get("user") or {}
        found.append({
            "price": price,
            "ref": round(ref, 2),
            "trend": cm.get("trend_rev" if reverse else "trend"),
            "capped": bool(cm.get("capped_rev" if reverse else "capped")),
            "discount": round((1 - price / ref) * 100),
            "profit": round(net - price, 2),
            "margin": round((net - price) / price * 100),
            "n_listings": len(eligible),
            "expansion": exp["name"],
            "set_code": exp.get("code"),
            "number": bp.get("number"),
            "rarity": bp.get("rarity"),
            "language": get_language(p) or "?",
            "reverse": reverse,
            "condition": (p.get("properties_hash") or {}).get("condition"),
            "seller": user.get("username", "?"),
            "country": country,
            "hub": hub,
            "cheaper_than": cheaper_than,
            "alert_key": alert_key,
            "url": f"https://www.cardtrader.com/en/cards/{bp_id}",
            "cm_url": "https://www.cardmarket.com/en/Pokemon/Products/Search?searchString="
                      + quote_plus(bp.get("name") or ""),
            "image": bp.get("image"),
        })
    return found


def too_old(prices_file, max_days=4):
    try:
        return now() - datetime.fromisoformat(prices_file["updated"]) > timedelta(days=max_days)
    except (KeyError, ValueError, TypeError):
        return True


def merge_extra(index, extra):
    """Aggiunge all'indice le carte di cards_index_extra.json."""
    if not isinstance(extra, dict) or extra.get("version") != INDEX_VERSION:
        return 0
    n = 0
    for exp_id, exp in extra["expansions"].items():
        target = index["expansions"].setdefault(exp_id, {**exp, "blueprints": {}})
        for bp_id, bp in exp["blueprints"].items():
            if bp_id not in target["blueprints"]:
                target["blueprints"][bp_id] = bp
                n += 1
    return n


def check_expansion(exp, products_by_bp, settings, sent_alerts, history, prices, stats):
    """Ritorna {nome carta: [occasioni]} per una espansione e aggiorna lo storico."""
    found = {}
    d = today()
    for bp_id, bp in exp["blueprints"].items():
        if (bp.get("name") or "").lower() in settings["excluded"]:
            continue
        cm = prices.get(bp_id)
        if not cm:
            stats["no_cm"] += 1
            continue
        if (cm.get("trend") or 0) >= HISTORY_MIN_EUR:
            series = history.setdefault(bp_id, {})
            series.setdefault(d, int(round(cm["trend"] * 100)))
        groups = {}
        for p in products_by_bp.get(int(bp_id), []):
            price_info = p.get("price", {}) or {}
            cents = price_info.get("cents")
            # prezzo mancante, zero o non numerico: inserzione scartata (con 0
            # il calcolo del margine dividerebbe per zero e fermerebbe il giro)
            if (not isinstance(cents, (int, float)) or isinstance(cents, bool) or cents <= 0
                    or price_info.get("currency", "EUR") != "EUR"):
                continue
            if p.get("on_vacation") or (p.get("user") or {}).get("on_vacation"):
                continue
            if is_graded_or_altered(p):
                continue
            lang = get_language(p)
            if lang and lang not in settings["languages"]:
                continue
            if settings["countries"] and (p.get("user") or {}).get("country_code") not in settings["countries"]:
                continue
            if settings["min_condition_rank"] is not None:
                rank = condition_rank((p.get("properties_hash") or {}).get("condition"))
                if rank is None or rank > settings["min_condition_rank"]:
                    continue
            hub = is_ct_zero(p)
            stats["listings"] += 1
            stats["ct_zero"] += hub
            groups.setdefault((is_reverse(p), lang), []).append((cents / 100.0, p, hub))

        # per lingua: il controllo "prezzo Cardmarket incoerente" confronta
        # inserzioni della stessa lingua (le giapponesi costano spesso meno)
        for (reverse, _lang), items in groups.items():
            deals = deals_for_group(bp_id, bp, exp, reverse, items, settings, sent_alerts, cm, stats)
            if deals:
                # lo storico è del trend normale: non vale per le reverse holo
                changes = {} if reverse else trend_changes(history.get(bp_id, {}), cm.get("trend"))
                for x in deals:
                    x["changes"] = changes
                found.setdefault(bp["name"], []).extend(deals)
    return found


# ---------------------------------------------------------------------------
# Messaggi
# ---------------------------------------------------------------------------

def details_line(d):
    parts = []
    if d["condition"]:
        parts.append(f"{d['condition']} ({CONDITION_SHORT.get(d['condition'], '?')})")
    parts.append(LANG_LABEL.get(d["language"], "lingua ?" if d["language"] == "?" else d["language"].upper()))
    if d["reverse"]:
        parts.append("Reverse holo")
    if d["hub"]:
        parts.append("CT Zero")
    return " · ".join(parts)


def format_message(card_name, deals):
    deals = sorted(deals, key=lambda d: (d["discount"] >= SUSPICIOUS_DISCOUNT, -d["profit"]))
    n = len(deals)
    best = deals[0]
    lines = [f"⚡ <b>{html.escape(card_name)}</b>",
             f"{n} occasion{'e' if n == 1 else 'i'} · la migliore: <b>+{eur(best['profit'])}</b> netti"
             f" (+{best['margin']}%) comprando a {eur(best['price'])}"]
    for d in deals[:MAX_LISTINGS_PER_MESSAGE]:
        edition = " · ".join(html.escape(str(x)) for x in (d["expansion"], d["number"], d["rarity"]) if x)
        lines += ["", f"💰 Compri a <b>{eur(d['price'])}</b> · rivendi a {eur(d['ref'])}"
                      f" ({'trend' if SELL_LABEL[0] == 'trend' or d.get('capped') else 'minimo'} Cardmarket)",
                  f"💵 Guadagno netto: <b>+{eur(d['profit'])}</b> (+{d['margin']}%), già tolti commissione e costi"]
        if d.get("trend"):
            changes = d.get("changes") or {}
            diff = ", ".join(f"{ch:+d}% in {days} giorni" for days, ch in changes.items())
            lines.append(f"📊 Trend Cardmarket: {eur(d['trend'])}" + (f" ({diff})" if diff else ""))
            if max(changes.values(), default=0) >= RISING_PCT:
                lines.append("📈 Prezzo salito da poco: potrebbe riscendere prima che tu la rivenda")
        if d["discount"] >= SUSPICIOUS_DISCOUNT:
            lines.append("⚠️ Sconto sospetto: forse il prezzo Cardmarket è di un'altra versione, controlla")
        if d["cheaper_than"]:
            lines.append(f"⬇️ Ribassata: prima era {eur(d['cheaper_than'])}")
        lines.append(f"📦 {edition}")
        lines.append(f"✅ {html.escape(details_line(d))}")
        country = d.get("country") or ""
        lines.append(f"👤 {html.escape(str(d['seller']))} {flag(country)} {html.escape(country)}".rstrip())
        lines.append(f"🔗 <a href=\"{html.escape(d['url'], quote=True)}\">Apri su Cardtrader</a>"
                     f" · <a href=\"{html.escape(d['cm_url'], quote=True)}\">Cerca su Cardmarket</a>")
    if n > MAX_LISTINGS_PER_MESSAGE:
        lines += ["", f"…e altre {n - MAX_LISTINGS_PER_MESSAGE} inserzioni"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Messaggi strutturati: schede e tabelle vere di Telegram. Se Telegram li
# rifiuta parte lo stesso avviso come testo (format_message).
# ---------------------------------------------------------------------------

RICH_MAX_CHARS = 30000  # limite di Telegram: 32768


def esc(value):
    return html.escape(str(value), quote=True)


def link(url, label):
    return f'<a href="{esc(url)}">{label}</a>'


def rich_table(rows, head=None, aligns=()):
    """Tabella da righe di celle HTML già pronte; aligns = allineamento per colonna."""
    def row(cells, tag):
        return "<tr>" + "".join(f'<{tag} align="{aligns[i] if i < len(aligns) else "left"}">{c}</{tag}>'
                                for i, c in enumerate(cells)) + "</tr>"
    return ("<table bordered striped" + (" compact>" + row(head, "th") if head else ">")
            + "".join(row(r, "td") for r in rows) + "</table>")


def rich_text(parts):
    """Unisce le parti tenendo insieme importo ed €."""
    return "".join(p for p in parts if p).replace(" €", "\u00a0€")


def card_version(x):
    """Versione in breve per le tabelle: sigla del set e numero (es. OBF-223)."""
    number, code = str(x.get("number") or "").split("/")[0], str(x.get("set_code") or "").upper()
    return f"{code}-{number}" if code and number else code or x["expansion"]


def lang_flag(code):
    return LANG_LABEL[code].split(" ")[0] if code in LANG_LABEL else ("" if code == "?" else code.upper())


def changes_text(d):
    return ", ".join(f"{ch:+d}% in {days} giorni" for days, ch in (d.get("changes") or {}).items())


def deal_marks(d):
    """[(simbolo, spiegazione)] delle particolarità di un'occasione."""
    marks = []
    if max((d.get("changes") or {}).values(), default=0) >= RISING_PCT:
        marks.append(("📈", "Prezzo salito da poco: potrebbe riscendere"))
    if d.get("cheaper_than"):
        marks.append(("⬇️", "Ribassata"))
    if d["discount"] >= SUSPICIOUS_DISCOUNT:
        marks.append(("⚠️", "Sconto sospetto: forse è un'altra versione, controlla"))
    return marks


def format_deals_rich(card_name, deals):
    """Avviso strutturato: una scheda se l'occasione è una sola, una tabella se
    sono di più. L'immagine della carta sta in una parte da aprire."""
    deals = sorted(deals, key=lambda d: (d["discount"] >= SUSPICIOUS_DISCOUNT, -d["profit"]))
    best = deals[0]
    # "1-Day Ready" è un'etichetta di Cardtrader in coda al nome: qui occupa solo spazio
    seller = lambda d: f"{flag(d.get('country'))} {esc(str(d['seller']).removesuffix(' 1-Day Ready'))}".strip()
    source = lambda d: "trend" if SELL_LABEL[0] == "trend" or d.get("capped") else "minimo"
    parts = [f"<h3>⚡ {esc(card_name)}</h3>"]
    if len(deals) == 1:
        d = best
        rows = [("Compri a", f"<b>{eur(d['price'])}</b>"),
                ("Rivendi a", f"{eur(d['ref'])} ({source(d)} Cardmarket)"),
                ("Guadagno netto", f"<b>+{eur(d['profit'])}</b> (+{d['margin']}%)")]
        if d.get("trend"):
            rows.append(("Trend", eur(d["trend"]) + (f" ({changes_text(d)})" if changes_text(d) else "")))
        if d.get("cheaper_than"):
            rows.append(("Prima costava", f"{eur(d['cheaper_than'])} ⬇️"))
        rows += [("Set", esc(d["expansion"])),
                 ("Versione", " · ".join(esc(v) for v in (d["number"], d["rarity"],
                                                          "Reverse holo" if d["reverse"] else "") if v)),
                 ("Stato", " · ".join(esc(v) for v in (d["condition"], LANG_LABEL.get(d["language"],
                                                                                      lang_flag(d["language"]))) if v)),
                 ("Venditore", seller(d))]
        parts.append(rich_table([(k, v) for k, v in rows if v]))
        notes = [f"{s} {t}" for s, t in deal_marks(d) if s != "⬇️"]
        if notes:
            parts.append(f"<p>{' · '.join(notes)}</p>")
        parts.append(f"<p>{link(d['url'], 'Apri su Cardtrader')} · {link(d['cm_url'], 'Cerca su Cardmarket')}</p>")
        foot = ["Guadagno già al netto di commissione e costi"]
    else:
        parts.append(f"<p>{len(deals)} occasioni, la migliore: <b>+{eur(best['profit'])}</b> netti"
                     f" comprando a {eur(best['price'])}</p>")
        rows, legend = [], {}
        for d in deals:
            marks = deal_marks(d)
            legend.update(marks)
            state = " ".join(v for v in (CONDITION_SHORT.get(d["condition"], "?"), lang_flag(d["language"]),
                                         "Rev." if d["reverse"] else "", "".join(s for s, _ in marks)) if v)
            version = esc(card_version(d)).replace("-", "\u2011")
            rows.append((f"{link(d['url'], version)} {state}", f"<b>{eur(d['price'])}</b>", eur(d["ref"]),
                         f"<b>+{eur(d['profit'])}</b>", seller(d)))
        parts.append(rich_table(rows, ("Versione", "Compri", "Rivendi", "Netto", "Venditore"),
                                ("left", "right", "right", "right", "left")))
        parts.append(f"<p>{link(best['cm_url'], 'Cerca su Cardmarket')}</p>")
        foot = [f"{s} {t}" for s, t in legend.items()] + ["Netto = già tolti commissione e costi"]
    if best.get("image"):
        parts.append(f'<details><summary>Mostra la carta</summary><img src="{esc(best["image"])}"/></details>')
    parts.append(f"<footer>{' · '.join(foot)}</footer>")
    return rich_text(parts)


def build_summary_rich(index, history, sent_alerts, cfg, near, settings):
    """Il riepilogo serale con una tabella per le quasi occasioni, una per le
    carte in salita e una per quelle in discesa."""
    n_max = cfg.get("max_lines", 10)
    n_today = sum(1 for v in sent_alerts.values() if v.get("d") == today() and v.get("n"))
    parts = [f"<h3>📊 Riepilogo Pokémon del {now().strftime('%d/%m')}</h3>",
             f"<p>Occasioni notificate oggi: {n_today} (dettagli con /oggi)</p>"]
    rows = [(f"{link(n['url'], esc(n['name']))} " + esc(" ".join(
                v for v in (n["condition"], lang_flag(n["language"]), "Rev." if n["reverse"] else "") if v)),
             f"<b>{eur(n['price'])}</b>", eur(n["ref"]), f"<b>+{eur(n['profit'])}</b>")
            for n in best_near_deals(near)[:n_max]]
    if rows:
        parts += ["<p><b>👀 Quasi occasioni</b>, ancora in vendita</p>",
                  rich_table(rows, ("Carta", "Compri", "Rivendi", "Netto"), ("left", "right", "right", "right"))]
    moves = price_moves(index, history, cfg)
    for title, group in (("📈 In salita", sorted((m for m in moves if m[0] > 0), key=lambda m: -m[0])),
                         ("📉 In discesa", sorted((m for m in moves if m[0] < 0), key=lambda m: m[0]))):
        if group:
            parts += [f"<p><b>{title}</b> in 7 giorni (trend Cardmarket)</p>",
                      rich_table([(esc(label), eur(old), f"<b>{eur(cur)}</b>", f"{change:+d}%")
                                  for change, label, old, cur in group[:n_max]],
                                 ("Carta", "Prima", "Ora", "Var."), ("left", "right", "right", "right"))]
    if not moves:
        parts.append(f"<p>Nessuna carta salita o scesa di più del {cfg['move_pct']}% in una settimana.</p>")
    if rows:
        parts.append(f"<footer>Quasi occasioni: almeno {eur(settings['near_min_profit'])} netti, ma sotto"
                     f" {eur(settings['min_profit'])} o sotto il {settings['min_pct']}%</footer>")
    return rich_text(parts)


def best_near_deals(near):
    """Una riga per versione di carta (la copia più conveniente), prima il
    guadagno più alto."""
    best = {}
    for n in near:
        k = (n["url"], n["language"], n["reverse"])
        if k not in best or n["profit"] > best[k]["profit"]:
            best[k] = n
    return sorted(best.values(), key=lambda n: -n["profit"])


def near_deals_section(near, cfg, settings):
    rows = best_near_deals(near)[:cfg.get("max_lines", 10)]
    if not rows:
        return []
    lines = ["", f"👀 <b>Quasi occasioni</b> (guadagno di almeno {eur(settings['near_min_profit'])} ma sotto"
                 f" {eur(settings['min_profit'])} o sotto il {settings['min_pct']}%, ancora in vendita)"]
    for n in rows:
        lang = LANG_LABEL.get(n["language"], "").split(" ")[0]
        label = " · ".join(html.escape(str(x)) for x in (
            n["name"], n["expansion"], n["rarity"], "Reverse holo" if n["reverse"] else "", n["condition"], lang) if x)
        lines.append(f"• <a href=\"{html.escape(n['url'], quote=True)}\">{label}</a>: compri a {eur(n['price'])},"
                     f" rivendi a {eur(n['ref'])} → <b>+{eur(n['profit'])}</b> (+{n['margin']}%)")
    return lines


# Telegram rifiuta i messaggi oltre 4096 caratteri: il riepilogo resta sotto
# (contando anche i tag HTML, quindi con margine)
SUMMARY_MAX_CHARS = 4000


def build_daily_summary(index, history, sent_alerts, cfg, near=None, settings=None):
    """Come _summary_text, ma se il messaggio è troppo lungo per Telegram
    accorcia le liste (salite, discese, quasi occasioni) una riga alla volta.
    Prima un riepilogo troppo lungo veniva rifiutato e riprovato a vuoto a
    ogni giro fino a mezzanotte."""
    short_cfg = dict(cfg)
    short_cfg["max_lines"] = cfg.get("max_lines", 10)
    text = _summary_text(index, history, sent_alerts, short_cfg, near, settings)
    while len(text) > SUMMARY_MAX_CHARS and short_cfg["max_lines"] > 1:
        short_cfg["max_lines"] -= 1
        text = _summary_text(index, history, sent_alerts, short_cfg, near, settings)
    return text


def price_moves(index, history, cfg):
    """[(variazione %, carta, prezzo 7 giorni fa, prezzo di oggi)] delle carte
    salite o scese di almeno move_pct%."""
    d = today()
    labels = {}
    for exp in index["expansions"].values():
        for bp_id, bp in exp["blueprints"].items():
            labels[bp_id] = " · ".join(x for x in (bp["name"], exp["name"], bp.get("rarity")) if x)
    moves = []
    for key, series in history.items():
        bp_id = key.split(":")[0]
        if ":" in key or bp_id not in labels or d not in series:
            continue
        cur = series[d] / 100
        old = value_days_ago(series, 7)
        if old is None or max(cur, old) < cfg["min_reference_eur"]:
            continue
        change = round((cur / old - 1) * 100)
        if abs(change) >= cfg["move_pct"]:
            label = labels[bp_id]
            moves.append((change, label, old, cur))
    return moves


def _summary_text(index, history, sent_alerts, cfg, near=None, settings=None):
    """Carte salite/scese di più rispetto a 7 giorni fa + occasioni del giorno
    + quasi occasioni ancora in vendita."""
    d = today()
    moves = price_moves(index, history, cfg)
    n_today = sum(1 for v in sent_alerts.values() if v.get("d") == d and v.get("n"))
    lines = [f"📊 <b>Riepilogo Pokémon del {now().strftime('%d/%m')}</b>",
             f"Occasioni notificate oggi: {n_today} (dettagli con /oggi)"]
    near_lines = near_deals_section(near, cfg, settings) if near and settings else []
    if not moves:
        if any(value_days_ago(s, 7) is not None for s in history.values()):
            lines.append(f"Nessuna carta salita o scesa di più del {cfg['move_pct']}% in una settimana.")
        else:
            lines.append("Il confronto con la settimana scorsa partirà quando avrò 7 giorni di prezzi Cardmarket.")
        return "\n".join(lines + near_lines)
    ups = sorted([m for m in moves if m[0] > 0], key=lambda m: -m[0])[:cfg["max_lines"]]
    downs = sorted([m for m in moves if m[0] < 0], key=lambda m: m[0])[:cfg["max_lines"]]
    if ups:
        lines += ["", "📈 <b>In salita</b> (trend Cardmarket rispetto a 7 giorni fa)"]
        lines += [f"• {html.escape(l)}: {eur(o)} → {eur(c)} (+{ch}%)" for ch, l, o, c in ups]
    if downs:
        lines += ["", "📉 <b>In discesa</b>"]
        lines += [f"• {html.escape(l)}: {eur(o)} → {eur(c)} ({ch}%)" for ch, l, o, c in downs]
    return "\n".join(lines + near_lines)


# ---------------------------------------------------------------------------
# Salute del bot e invio
# ---------------------------------------------------------------------------

def stopped_message(bot_state, cfg):
    """Avviso se dall'ultimo giro riuscito è passato troppo tempo, o None."""
    last = bot_state.get("last_run_at")
    if not last:
        return None
    last_dt = datetime.fromisoformat(last)
    gap = int((now() - last_dt).total_seconds() // 60)
    if gap <= cfg.get("max_gap_minutes", 180):
        return None
    return (f"⚠️ <b>Il bot Pokémon è rimasto fermo per {gap // 60} h {gap % 60} min</b>, dalle "
            f"{last_dt.astimezone(TZ).strftime('%H:%M del %d/%m')} a ora. "
            "Se succede spesso, controlla il job su cron-job.org.")


class Notifier:
    """Manda le occasioni man mano che il giro le trova. Quelle non partite non
    vengono segnate in sent_alerts: il giro dopo le ritrova e le ritenta."""

    def __init__(self, tg, bot_state, sent_alerts, max_msgs, dry_run):
        self.tg, self.bot_state, self.sent_alerts = tg, bot_state, sent_alerts
        self.max_msgs, self.dry_run = max_msgs, dry_run
        self.msgs = self.total = self.found = self.fails = 0
        self.stop_said = False

    def _can_send(self):
        """Un rifiuto isolato di Telegram non ferma gli altri messaggi; dopo
        MAX_SEND_FAILS di fila, o al limite di messaggi, si riprova al prossimo giro."""
        if self.msgs < self.max_msgs and self.fails < MAX_SEND_FAILS:
            return True
        if not self.stop_said:
            why = (f"Limite di {self.max_msgs} messaggi raggiunto" if self.msgs >= self.max_msgs
                   else f"Telegram ha rifiutato {self.fails} messaggi di fila")
            print(f"  {why}: il resto al prossimo giro.")
            self.stop_said = True
        return False

    def deliver(self, rich, text, image_url=None):
        """Prima il messaggio strutturato; se Telegram lo rifiuta, lo stesso come testo."""
        ok = len(rich) <= RICH_MAX_CHARS and self.tg.send_rich(rich)
        self.bot_state.setdefault("last_formats", {})["tabella" if ok else "testo"] = (
            now().isoformat(timespec="seconds"))
        return ok or self.tg.send(text, image_url=image_url)

    def send(self, deals_by_card):
        self.found += sum(len(v) for v in deals_by_card.values())
        if self.bot_state["paused"]:
            return
        # prima i guadagni netti credibili più alti, in fondo gli sconti sospetti
        order = lambda x: (x["discount"] >= SUSPICIOUS_DISCOUNT, -x["profit"])
        for card, deals in sorted(deals_by_card.items(), key=lambda kv: min(map(order, kv[1]))):
            deals = sorted(deals, key=order)
            # più di MAX_LISTINGS_PER_MESSAGE occasioni: più messaggi di fila
            for i in range(0, len(deals), MAX_LISTINGS_PER_MESSAGE):
                if not self._can_send():
                    return
                shown = deals[i:i + MAX_LISTINGS_PER_MESSAGE]
                if not self.deliver(format_deals_rich(card, shown), format_message(card, shown),
                                    shown[0].get("image")):
                    self.fails += 1
                    print(f"  Messaggio non partito ({card}): verrà ritentato al prossimo giro.")
                    continue
                self.fails = 0
                for x in shown:
                    self.sent_alerts[x["alert_key"]] = {"p": int(round(x["price"] * 100)), "d": today(),
                                                        "n": card, "s": x["margin"], "g": x["profit"]}
                self.msgs += 1
                self.total += len(shown)
                print(f"  -> Notificata: {card} ({len(shown)})")
                if not self.dry_run:
                    time.sleep(1)  # Telegram: al massimo ~1 messaggio al secondo nella stessa chat


# ---------------------------------------------------------------------------

def load_cards(config):
    """(indice con le carte in più, quante sono quelle in più, prezzi, ore dei prezzi)."""
    index = load_json(INDEX_FILE, None)
    if not isinstance(index, dict) or index.get("version") != INDEX_VERSION:
        sys.exit("cards_index.json mancante o nel formato vecchio: esegui build_card_index.py")
    n_extra = merge_extra(index, load_json(EXTRA_INDEX_FILE, None))
    prices_file = load_json(LISTINO_FILE, None)
    if not isinstance(prices_file, dict) or not prices_file.get("cards") or too_old(prices_file):
        print("Listino Cardmarket mancante o troppo vecchio: uso i prezzi TCGdex.")
        prices_file = load_json(PRICES_FILE, None)
    if not isinstance(prices_file, dict) or not prices_file.get("cards"):
        sys.exit("cardmarket_prices.json mancante: esegui update_cardmarket_prices.py")
    prices = prices_file["cards"]
    try:
        age_h = (now() - datetime.fromisoformat(prices_file["updated"])).total_seconds() / 3600
    except (KeyError, ValueError, TypeError):
        age_h = None
    return index, n_extra, prices, age_h


def build_settings(config, bot_state):
    """Le regole delle occasioni, lette da config.json e dai comandi Telegram."""
    crit, notif = config["deal_criteria"], config.get("notifications", {})
    return {
        "sell_price": crit.get("sell_price", "low"),
        "fee_pct": crit.get("cardmarket_fee_pct", 5),
        "extra_cost": crit.get("extra_cost_per_card_eur", 0.5),
        "min_profit": effective_profit(config, bot_state)[0],
        "min_pct": effective_profit(config, bot_state)[1],
        "near_min_profit": config.get("daily_summary", {}).get("near_deal_min_profit_eur", 1),
        "min_reference": effective_min_reference(config, bot_state),
        "ct_zero_only": config.get("ct_zero_only", True),
        "languages": {LANG_ALIASES.get(l.lower(), l.lower()) for l in config.get("languages", ["en", "jp"])},
        "countries": set(config.get("allowed_seller_countries", [])),
        "deal_countries": set(config.get("deal_seller_countries", [])),
        "excluded": {c.strip().lower() for c in config.get("excluded_cards", [])},
        "min_condition_rank": condition_rank(config.get("min_condition", "Slightly Played")),
        "renotify_pct": notif.get("renotify_if_cheaper_pct", 10),
    }


def main():
    dry_run = "--dry-run" in sys.argv
    ct_token = os.environ.get("CARDTRADER_TOKEN")
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID")
    required = [("CARDTRADER_TOKEN", ct_token)]
    if not dry_run:
        required += [("TELEGRAM_BOT_TOKEN", tg_token), ("TELEGRAM_CHAT_ID", tg_chat)]
    missing_env = [n for n, v in required if not v]
    if missing_env:
        sys.exit(f"Errore: variabili d'ambiente mancanti: {', '.join(missing_env)}")

    config = load_json(CONFIG_FILE, None)
    if config is None:
        sys.exit("config.json non trovato!")
    index, n_extra, prices, age_h = load_cards(config)
    bot_state = load_bot_state()
    settings = build_settings(config, bot_state)
    sent_alerts = load_sent_alerts()
    history = load_json(HISTORY_FILE, {})
    # vecchio formato (mediane Cardtrader per lingua "id:en"): non serve più
    history = {k: v for k, v in history.items() if ":" not in k}
    tg = Telegram(tg_token, tg_chat, dry_run)
    notif = config.get("notifications", {})
    ph = config.get("price_history", {})

    stopped = stopped_message(bot_state, config.get("health", {}))
    if stopped and tg.send(stopped):
        # se anche i prossimi giri falliscono non si ripete a ogni giro
        bot_state["last_run_at"] = now().isoformat(timespec="seconds")

    SELL_LABEL[0] = settings["sell_price"]
    scan_cfg = config.get("scan", {})
    client = CardTraderClient(ct_token, request_delay=1 / scan_cfg.get("requests_per_second", 3))
    # le espansioni senza nemmeno un prezzo (es. set cinesi) non si scaricano
    expansions = {k: e for k, e in index["expansions"].items() if any(b in prices for b in e["blueprints"])}
    n_bp = sum(len(e["blueprints"]) for e in expansions.values())
    start = time.time()
    print(f"[{now().strftime('%Y-%m-%d %H:%M:%S')}] Scansione di {n_bp} carte ({n_extra} di altre rarità) in {len(expansions)} espansioni"
          f" · guadagno minimo {settings['min_profit']} € e {settings['min_pct']}%"
          f" · rivendita al {settings['sell_price']} Cardmarket · min {settings['min_reference']} €"
          f" · solo CT Zero: {settings['ct_zero_only']}{' · IN PAUSA' if bot_state['paused'] else ''}")

    if age_h is not None and age_h > PRICES_MAX_AGE_HOURS:
        print(f"ATTENZIONE: prezzi Cardmarket vecchi di {round(age_h)} ore (workflow 'Update Cardmarket prices').")
    stats = {"listings": 0, "ct_zero": 0, "no_cm": 0, "suspect_ref": 0, "closest": [],
             "near": [], "near_suspect": 0}
    notifier = Notifier(tg, bot_state, sent_alerts, notif.get("max_messages_per_run", 500), dry_run)

    def save_all(success):
        if dry_run:
            return
        prune_history(history, ph.get("keep_days", 40))
        save_json(HISTORY_FILE, history, compact=True)
        save_json(SENT_ALERTS_FILE, prune_sent_alerts(sent_alerts, notif.get("forget_after_days", 60)), indent=0)
        if success:
            bot_state["last_run_at"] = now().isoformat(timespec="seconds")
            bot_state["failures_in_a_row"] = 0
            bot_state["max_listing_id"] = stats.get("max_id", 0)
            if stats.get("newest_id") != bot_state.get("newest_listing_id"):
                # da quando i dati di Cardtrader sono fermi (se lo sono)
                bot_state["newest_listing_id"] = stats.get("newest_id")
                bot_state["newest_listing_since"] = bot_state["last_run_at"]
        save_json(BOT_STATE_FILE, bot_state)

    def stop_on_sigterm(signum, frame):
        raise SystemExit(f"Giro interrotto (segnale {signum})")
    signal.signal(signal.SIGTERM, stop_on_sigterm)
    try:
        scan(expansions, client, settings, sent_alerts, history, prices, notifier, stats,
             index, config, bot_state, tg)
    except BaseException:
        # i messaggi già mandati restano segnati e non arrivano doppi al giro dopo
        print("Giro interrotto: salvo comunque gli stati.")
        save_all(False)
        raise
    save_all(True)
    print(f"Scansione completata in {round(time.time() - start)}s. "
          f"Messaggi: {notifier.msgs}, occasioni notificate: {notifier.total}.")


WRONG_PRICE_RATIO = 10  # come nel bot Yu-Gi-Oh!


def listing_cents(products):
    """{numero inserzione: prezzo in centesimi}"""
    return {p.get("id"): (p.get("price") or {}).get("cents") for p in products}


def fix_wrong_prices(listings, old_cents):
    """Dal 30/12/2026 la risposta della singola carta dà, per le copie di alcuni
    venditori, prezzi circa 100 volte più alti di quella per espansione: per
    quelle copie vale il prezzo della risposta per espansione."""
    fixed = 0
    for p in listings:
        price, old = p.get("price") or {}, old_cents.get(p.get("id"))
        cents = price.get("cents")
        if isinstance(cents, (int, float)) and isinstance(old, (int, float)) and 0 < old * WRONG_PRICE_RATIO <= cents:
            p["price"] = dict(price, cents=old)
            fixed += 1
    return fixed


def refresh_cards(client, pool, products, cards, deadline, stats):
    """Chiede le carte una per una e sostituisce in products (risposta per
    espansione) le loro inserzioni. Dove la richiesta non riesce resta la
    risposta per espansione. Ritorna False se è finito il tempo."""
    def ask(bp_id):
        if time.time() > deadline:
            return "tempo"
        if stats["direct_errors"] >= MAX_ERRORS_IN_A_ROW:
            return None
        try:
            listings = client.get_marketplace_products(int(bp_id), language=None)
        except Exception as e:
            stats["direct_errors"] += 1
            print(f"  ! Carta {bp_id}: {str(e)[:120]}")
            return None
        stats["direct_errors"] = 0
        return listings

    in_time = True
    for bp_id, listings in zip(cards, pool.map(ask, cards)):
        if listings == "tempo":
            in_time = False
        elif listings is None:
            stats["direct_failed"] += 1
        else:
            old, new = listing_cents(products.get(int(bp_id), [])), listing_cents(listings)
            stats["direct_fixed"] += fix_wrong_prices(listings, old)
            stats["direct"] += 1
            stats["direct_new"] += len(new.keys() - old.keys())
            stats["direct_gone"] += len(old.keys() - new.keys())
            products[int(bp_id)] = listings
    return in_time


def scan(expansions, client, settings, sent_alerts, history, prices, notifier, stats,
         index, config, bot_state, tg):
    """Controlla tutte le espansioni, manda le occasioni e il riepilogo serale.
    Solleva SystemExit se Cardtrader non risponde."""
    langs_seen = {}
    sample_printed = False
    errors = errors_in_a_row = 0
    failure = None
    scan_cfg = config.get("scan", {})
    deadline = time.time() + scan_cfg.get("max_minutes", 75) * 60
    stats.update(direct=0, direct_new=0, direct_gone=0, direct_failed=0, direct_fixed=0, direct_errors=0)
    # se il giro prima non ha fatto in tempo a chiedere tutte le carte, si riparte da lì
    order = list(expansions)
    first = bot_state.pop("next_expansion", None)
    if first in expansions:
        order = order[order.index(first):] + order[:order.index(first)]
    pool = ThreadPoolExecutor(scan_cfg.get("parallel_requests", 4))
    for i, exp_id in enumerate(order, 1):
        exp = expansions[exp_id]
        if i % 25 == 0 or i == len(expansions):
            print(f"  ...controllate {i}/{len(expansions)} espansioni")
        try:
            products = client.get_marketplace_products_by_expansion(int(exp_id))
        except Exception as e:
            print(f"  ! Errore recuperando le inserzioni di {exp['name']}: {e}")
            errors += 1
            errors_in_a_row += 1
            if errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
                # token scaduto o Cardtrader giù: inutile insistere. Il giro
                # risulterà fallito (GitHub lo segnala) invece che "riuscito" a vuoto
                failure = f"Cardtrader non risponde: {errors_in_a_row} errori di fila ({e})"
                print(f"  ! {failure}: interrompo la scansione")
                break
            continue
        errors_in_a_row = 0
        cards = [b for b, bp in exp["blueprints"].items() if can_give_deal(bp, prices.get(b), settings)]
        if not refresh_cards(client, pool, products, cards, deadline, stats):
            bot_state.setdefault("next_expansion", exp_id)
        ids = [p["id"] for lst in products.values() for p in lst if isinstance(p.get("id"), int)]
        stats["newest_id"] = max(ids + [stats.get("newest_id", 0)])
        if i <= max(1, len(expansions) // 10):
            # numero di inserzione più alto all'inizio del giro: quelle con un
            # numero più basso c'erano già (serve a verifica.py)
            stats["max_id"] = stats["newest_id"]
        for lst in products.values():
            for p in lst:
                lg = get_language(p) or "?"
                langs_seen[lg] = langs_seen.get(lg, 0) + 1
            if lst and not sample_printed:
                p = lst[0]
                print(f"  Proprietà di un'inserzione: {p.get('properties_hash')}; "
                      f"venditore: {sorted((p.get('user') or {}))}")
                sample_printed = True
        notifier.send(check_expansion(exp, products, settings, sent_alerts, history, prices, stats))

    pool.shutdown()
    print(f"Carte chieste una per una: {stats['direct']} (non riuscite: {stats['direct_failed']}): "
          f"{stats['direct_new']} inserzioni che la risposta per espansione non aveva, "
          f"{stats['direct_gone']} già sparite, {stats['direct_fixed']} prezzi corretti"
          + (" · tempo finito, il prossimo giro riparte da lì" if bot_state.get("next_expansion") else ""))
    print(f"Lingue delle inserzioni scaricate: {dict(sorted(langs_seen.items(), key=lambda kv: -kv[1]))}")
    print(f"Inserzioni idonee: {stats['listings']}, di cui CT Zero: {stats['ct_zero']}")
    print(f"Carte senza prezzo Cardmarket (saltate): {stats['no_cm']}; "
          f"prezzo Cardmarket incoerente con Cardtrader (saltate): {stats['suspect_ref']}")
    if settings["ct_zero_only"] and stats["listings"] and not stats["ct_zero"]:
        print("ATTENZIONE: nessuna inserzione riconosciuta come CT Zero: controlla is_ct_zero().")

    closest = sorted(stats["closest"], key=lambda c: -c[0])[:15]
    print("Le 15 carte più vicine a un'occasione (guadagno netto comprando la copia CT Zero più economica):")
    for g, m, name, exp_name, price, ref, lang, suspect, notified in closest:
        # "già segnalata": la stessa inserzione è già stata mandata e torna solo
        # se scende di almeno renotify_if_cheaper_pct%
        seen = f" · già segnalata il {notified}" if notified else ""
        if suspect:
            seen += " · saltata: prezzo Cardmarket incoerente (quasi tutte le copie costano meno)"
        print(f"  {g:+.2f} € ({m:+d}%)  {name} · {exp_name} · {lang} · compri a {price:.2f} €, "
              f"rivendi a {ref:.2f} €{seen}")
    for soglia in (0, 1, 2, 3, 5):
        n = sum(1 for c in stats["closest"] if c[0] >= soglia and c[1] >= 0)
        print(f"  carte con guadagno >= {soglia} €: {n}")

    near = best_near_deals(stats["near"])
    print(f"Quasi occasioni (guadagno >= {settings['near_min_profit']} € ma sotto soglia): {len(near)}; "
          f"scartate per prezzo Cardmarket incoerente: {stats['near_suspect']}")
    for n in near[:10]:
        print(f"  {n['profit']:+.2f} € ({n['margin']:+d}%)  {n['name']} · {n['expansion']} · {n['language']}"
              f" · compri a {n['price']:.2f} €, rivendi a {n['ref']:.2f} €")

    print(f"Occasioni trovate: {notifier.found} (mandate subito, appena trovate)")
    if bot_state["paused"]:
        print("Bot in pausa: nessuna notifica inviata.")
    else:
        summary_cfg = config.get("daily_summary", {})
        if (summary_cfg and bot_state.get("last_summary_date") != today()
                and now().hour >= summary_cfg.get("hour", 20)):
            args = (index, history, sent_alerts, summary_cfg, stats["near"], settings)
            if notifier.deliver(build_summary_rich(*args), build_daily_summary(*args)):
                bot_state["last_summary_date"] = today()
                print("  -> Inviato il riepilogo giornaliero")

    if errors:
        print(f"Espansioni non scaricate per errore: {errors}/{len(expansions)}")
    if failure is None and expansions and errors == len(expansions):
        failure = f"Cardtrader ha dato errore su tutte le {errors} espansioni"
    if failure:
        # occasioni trovate già mandate: il giro fallisce e main() salva gli stati
        sys.exit(f"GIRO FALLITO: {failure}")


if __name__ == "__main__":
    main()
