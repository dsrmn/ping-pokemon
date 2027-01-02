"""Test senza rete con Cardtrader e Telegram finti.
Uso: python tests/test_offline.py"""
import json, os, shutil, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import build_card_index, listino, monitor, telegram_bot, state  # noqa: E402


def prod(pid, bp, eur, lang="en", country="DE", cond="Near Mint", hub=True, **extra):
    props = {"condition": cond, "pokemon_language": lang, **extra}
    return {"id": pid, "blueprint_id": bp, "price": {"cents": int(round(eur * 100)), "currency": "EUR"},
            "user": {"username": f"venditore{pid}", "country_code": country, "can_sell_via_hub": hub},
            "properties_hash": props}


MARKET = {
    # Charizard ex SIR inglese: mediana 98 €; 55 € CT Zero = occasione; 50 € non CT Zero = no
    # giapponese a parte: mediana 40 €, 38 € non è un'occasione
    100: {1: [prod(1, 1, 100), prod(2, 1, 105), prod(3, 1, 98), prod(4, 1, 102), prod(5, 1, 55), prod(6, 1, 50, hub=False),
              prod(7, 1, 40, lang="jp"), prod(8, 1, 41, lang="jp"), prod(9, 1, 39, lang="jp"), prod(10, 1, 38, lang="jp"),
              prod(11, 1, 5, lang="it"), prod(12, 1, 6, cond="Played")],
          # Double Rare da ~1,50 €: sotto i 2 € → ignorata anche a −50%
          2: [prod(20, 2, 1.5), prod(21, 2, 1.6), prod(22, 2, 1.4), prod(23, 2, 1.5), prod(24, 2, 0.4)],
          # Pikachu ex giapponese: mediana 10 €, 6 € = occasione (risparmio 4 €)
          3: [prod(30, 3, 10, lang="jp"), prod(31, 3, 11, lang="jp"), prod(32, 3, 9.5, lang="jp"),
              prod(33, 3, 10.5, lang="jp"), prod(34, 3, 5, lang="jp", country="JP")],
          # graded: ignorata
          9: [prod(90, 9, 1, graded=True)]},
}


DIRETTE = {}     # {carta: inserzioni} diverse chiedendo la carta da sola
CHIESTE = []     # carte chieste da sole


class FakeCT:
    SOLE = None
    def __init__(self, token=None, request_delay=0): pass
    def get_pokemon_game_id(self): return 5
    def get_expansions(self, gid):
        return [{"id": 100, "game_id": 5, "name": "Obsidian Flames", "code": "obf"},
                {"id": 200, "game_id": 5, "name": "Base Set", "code": "bs"}]
    def get_blueprints_for_expansion(self, eid):
        return {100: [{"id": 1, "name": "Charizard ex", "card_market_ids": [555], "fixed_properties": {"collector_number": "223", "pokemon_rarity": "Special Illustration Rare"},
                       "image": {"url": "/uploads/1/c.jpg", "show": {"url": "/uploads/1/show_c.jpg"}}},
                      {"id": 2, "name": "Tyranitar ex", "fixed_properties": {"collector_number": "002/197", "pokemon_rarity": "Double Rare"}},
                      {"id": 3, "name": "Pikachu ex", "fixed_properties": {"collector_number": "3", "pokemon_rarity": "Ultra Rare"}},
                      {"id": 4, "name": "Pidgey", "fixed_properties": {"pokemon_rarity": "Common"}},
                      {"id": 9, "name": "Mew ex", "card_market_ids": [777], "fixed_properties": {"collector_number": "9", "pokemon_rarity": "Hyper Rare"}},
                      {"id": 5, "name": "Booster Box"}],
                200: [{"id": 6, "name": "Charizard", "fixed_properties": {"pokemon_rarity": "Rare Holo"}}]}[eid]
    def get_marketplace_products_by_expansion(self, eid, language=None):
        # come Cardtrader: la risposta per espansione è vecchia
        return dict(MARKET.get(eid, {}))
    def get_marketplace_products(self, bp_id, language=None):
        CHIESTE.append(bp_id)
        if bp_id in DIRETTE:
            return DIRETTE[bp_id]
        return self.SOLE.get(bp_id, []) if self.SOLE else [p for m in MARKET.values() for p in m.get(bp_id, [])]


class FakeTG:
    sent, images = [], []
    def __init__(self, token, chat_id, dry_run=False):
        self.chat_id = str(chat_id)
        self.updates = []
    def send_rich(self, content): return False     # tabella rifiutata: parte lo stesso avviso come testo
    def send(self, text, image_url=None):
        FakeTG.sent.append(text)
        FakeTG.images.append(image_url)
        return True
    def get_updates(self, offset):
        return [u for u in self.updates if u["update_id"] >= offset]


tmp = tempfile.mkdtemp()
shutil.copy(os.path.join(ROOT, "config.json"), tmp)
os.chdir(tmp)
cfg = json.load(open("config.json"))
cfg["daily_summary"]["hour"] = 0          # riepilogo subito, per il test
json.dump(cfg, open("config.json", "w"))
build_card_index.CardTraderClient = FakeCT
monitor.CardTraderClient = FakeCT
monitor.Telegram = FakeTG
monitor.time.sleep = lambda s: None
os.environ.update({"CARDTRADER_TOKEN": "x", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42"})

def _listino_giu():
    raise ValueError("listino finto non disponibile")
listino.download_guide = _listino_giu        # i primi test usano i prezzi TCGdex
sys.argv = ["build_card_index.py"]
build_card_index.main()
assert not os.path.exists("cards_index_extra.json")
idx = json.load(open("cards_index.json"))
assert list(idx["expansions"]) == ["100"], idx["expansions"].keys()           # Base Set: nessuna rarità alta
assert set(idx["expansions"]["100"]["blueprints"]) == {"1", "2", "3", "9"}     # niente Common né box
assert build_card_index.index_is_current(cfg)
assert json.load(open("rarities_seen.json"))["Common"] == {"cards": 1, "monitored": False}
# set in errore durante la ricostruzione: si tengono le carte dell'indice precedente
_orig_bp = FakeCT.get_blueprints_for_expansion
def _bp_100_down(self, eid):
    if eid == 100:
        raise RuntimeError("503 Service Unavailable")
    return _orig_bp(self, eid)
FakeCT.get_blueprints_for_expansion = _bp_100_down
_prev = json.load(open("cards_index.json"))
_prev["expansions"]["100"]["blueprints"]["99"] = {"name": "Pidgey", "rarity": "Common"}   # rarità non più monitorata
json.dump(_prev, open("cards_index.json", "w"))
build_card_index.main()
_idx = json.load(open("cards_index.json"))
assert set(_idx["expansions"]["100"]["blueprints"]) == {"1", "2", "3", "9"}, _idx["expansions"]["100"]["blueprints"].keys()
FakeCT.get_blueprints_for_expansion = _orig_bp
build_card_index.main()
assert json.load(open("cards_index.json"))["expansions"].keys() == idx["expansions"].keys()
print("INDICE CON SET IN ERRORE OK")

# --- prezzi Cardmarket da TCGdex finto --------------------------------------
import update_cardmarket_prices as ucp  # noqa: E402
assert idx["expansions"]["100"]["blueprints"]["1"]["cm_ids"] == [555]
TCGDEX = {
    ("en", "/sets"): [{"id": "sv03", "name": "Obsidian Flames"}],
    ("ja", "/sets"): [{"id": "SV3", "name": "黒炎の支配者"}],
    ("en", "/sets/sv03"): {"cards": [{"id": "sv03-223", "localId": "223"}, {"id": "sv03-2", "localId": "002"},
                                     {"id": "sv03-3", "localId": "3"}, {"id": "sv03-9", "localId": "9"}]},
    # Charizard: minimo 90 €; Tyranitar 1,50 €; Pikachu 10 €; Mew: ID Cardmarket sbagliato
    ("en", "/cards/sv03-223"): {"pricing": {"cardmarket": {"idProduct": 555, "low": 90, "trend": 100, "avg30": 98}}},
    ("en", "/cards/sv03-2"): {"pricing": {"cardmarket": {"low": 1.5, "trend": 2}}},
    ("en", "/cards/sv03-3"): {"pricing": {"cardmarket": {"low": 12, "trend": 14}}},
    ("en", "/cards/sv03-9"): {"pricing": {"cardmarket": {"idProduct": 1, "low": 50}}},
}
ucp.get = lambda path, lang: TCGDEX.get((lang, path))
ucp.main()
cmp = json.load(open("cardmarket_prices.json"))["cards"]
assert set(cmp) == {"1", "2", "3"}, cmp            # Mew scartato (ID diverso)
assert cmp["1"]["low"] == 90 and cmp["1"]["trend"] == 100
assert ucp.norm_number("223/197") == "223" and ucp.norm_number("TG01") == "tg1"
assert ucp.norm_name("Pokémon GO") == "go" and ucp.norm_name("Sword & Shield") == "swordandshield"

# --- 1° giro -----------------------------------------------------------------
# Guadagno = rivendita × 0,95 − 0,50 € − prezzo; servono almeno 5 € e 10%.
# Charizard: rivendita 90 € -> incasso 85 € -> compro fino a 77,27 €: 55 € sì (+30 €), 50 € non CT Zero no
# Pikachu: rivendita 12 € -> incasso 10,90 € -> compro fino a 5,90 €: 5 € sì (+5,90 €)
# Tyranitar: minimo 1,50 € sotto i 2 € -> ignorata
sys.argv = ["monitor.py"]
monitor.main()
sent = json.load(open("sent_alerts.json"))
assert set(sent) == {"1:5", "3:34"}, sent
msgs = [m for m in FakeTG.sent if m.startswith("⚡")]
assert len(msgs) == 2 and "Charizard ex" in msgs[0], msgs     # prima il guadagno più alto
assert "rivendi a 90,00 €" in msgs[0] and "+30,00 €" in msgs[0] and "minimo Cardmarket" in msgs[0], msgs[0]
assert "Cerca su Cardmarket" in msgs[0]
assert "Pikachu ex" in msgs[1] and "Giapponese" in msgs[1] and "🇯🇵 JP" in msgs[1] and "+5,90 €" in msgs[1], msgs[1]
assert sent["1:5"]["g"] == 30.0 and sent["3:34"]["g"] == 5.9, sent
assert any(m.startswith("📊") for m in FakeTG.sent), "manca il riepilogo"
assert FakeTG.images[0] == "https://www.cardtrader.com/uploads/1/show_c.jpg", FakeTG.images
hist = json.load(open("price_history.json"))
assert hist["1"][state.today()] == 10000, hist            # trend Cardmarket
print(msgs[0], "\n")

# --- 2° giro: niente doppioni; ribasso di un'inserzione già notificata ------
FakeTG.sent = []
MARKET[100][1][4] = prod(5, 1, 48)          # da 55 € a 48 € (−13%)
monitor.main()
msgs = [m for m in FakeTG.sent if m.startswith("⚡")]
assert len(msgs) == 1 and "Ribassata: prima era 55,00 €" in msgs[0], FakeTG.sent
assert not any(m.startswith("📊") for m in FakeTG.sent), "riepilogo già inviato oggi"

# --- /minimo e /escludi cambiano i risultati --------------------------------
bs = state.load_bot_state()
c = json.load(open("config.json"))
sa = state.load_sent_alerts()
telegram_bot.handle_command("/minimo 1", c, bs, sa)
assert bs["overrides"]["min_reference_eur"] == 1.0
telegram_bot.handle_command("/guadagno 0,3", c, bs, sa)
telegram_bot.handle_command("/margine 0", c, bs, sa)
assert bs["overrides"]["min_profit_eur"] == 0.3 and bs["overrides"]["min_profit_pct"] == 0
telegram_bot.handle_command("/escludi pikachu ex", c, bs, sa)
state.save_json("bot_state.json", bs); state.save_json("config.json", c)
FakeTG.sent = []
MARKET[100][3][4] = prod(35, 3, 4, lang="jp")
monitor.main()
msgs = [m for m in FakeTG.sent if m.startswith("⚡")]
assert len(msgs) == 1 and "Tyranitar ex" in msgs[0], msgs     # 0,40 € -> +0,53 €; Pikachu escluso

# --- prezzo Cardmarket incoerente: tutte le inserzioni sotto la soglia -> niente
cmf = json.load(open("cardmarket_prices.json")); cmf["cards"]["1"]["low"] = 500
json.dump(cmf, open("cardmarket_prices.json", "w"))
FakeTG.sent = []
MARKET[100][1].append(prod(99, 1, 30))
monitor.main()
assert not [m for m in FakeTG.sent if m.startswith("⚡")], FakeTG.sent

# --- altri comandi Telegram ---------------------------------------------------
r, ch = telegram_bot.handle_command("/guadagno 8", c, bs, sa); assert bs["overrides"]["min_profit_eur"] == 8
r, ch = telegram_bot.handle_command("/margine 15%", c, bs, sa); assert bs["overrides"]["min_profit_pct"] == 15
r, ch = telegram_bot.handle_command("/sconto 40", c, bs, sa); assert "/guadagno" in r
r, ch = telegram_bot.handle_command("/minimo 2,5", c, bs, sa); assert bs["overrides"]["min_reference_eur"] == 2.5
r, ch = telegram_bot.handle_command("/pausa", c, bs, sa); assert bs["paused"]
r, ch = telegram_bot.handle_command("/includi PIKACHU EX", c, bs, sa); assert ch and c["excluded_cards"] == []
r, ch = telegram_bot.handle_command("/oggi", c, bs, sa); assert "Charizard ex" in r and "guadagno +" in r, r
r, ch = telegram_bot.handle_command("/stato", c, bs, sa); assert "in pausa" in r and "8,00 €" in r and "15%" in r and "2,50 €" in r, r
r, ch = telegram_bot.handle_command("/guadagno", c, bs, sa); assert "min_profit_eur" not in bs["overrides"]
r, ch = telegram_bot.handle_command("/minimo", c, bs, sa); assert "min_reference_eur" not in bs["overrides"]
tg = FakeTG("t", "42")
tg.updates = [{"update_id": 5, "message": {"chat": {"id": 999}, "text": "/pausa"}},     # altra chat: ignorato
              {"update_id": 6, "message": {"chat": {"id": 42}, "text": "/riprendi"}}]
FakeTG.sent = []
telegram_bot.process_commands(tg, c, bs, sa)
assert bs["telegram_offset"] == 7 and not bs["paused"] and len(FakeTG.sent) == 1
# --- log "più vicine": segna le inserzioni già segnalate ----------------------
st = {"closest": [], "suspect_ref": 0, "near": [], "near_suspect": 0}
sett = {"sell_price": "low", "fee_pct": 5, "extra_cost": 0.5, "min_reference": 2, "min_profit": 5,
        "min_pct": 10, "ct_zero_only": True, "deal_countries": set(), "renotify_pct": 10,
        "near_min_profit": 1}
items = [(60.0, prod(501, 7, 60), True), (90.0, prod(502, 7, 90), True), (95.0, prod(503, 7, 95), True)]
bp7, exp7 = {"name": "Aqua Patch"}, {"name": "Alolan Moonlight"}
found = monitor.deals_for_group("7", bp7, exp7, False, items, sett, {"7:501": {"p": 6000, "d": "2026-11-22"}},
                                {"low": 80}, st)
assert found == [] and st["closest"][0][-1] == "2026-11-22", st      # già mandata: niente doppione
st["closest"] = []
found = monitor.deals_for_group("7", bp7, exp7, False, items, sett, {}, {"low": 80}, st)
assert len(found) == 1 and st["closest"][0][-1] is None and st["closest"][0][-2] is False, (found, st)
# prezzo Cardmarket incoerente (tutte le copie sotto la soglia): nel log è segnata come saltata
st["closest"] = []
cheap = [(20.0, prod(511, 7, 20), True), (21.0, prod(512, 7, 21), True), (22.0, prod(513, 7, 22), True)]
found = monitor.deals_for_group("7", bp7, exp7, False, cheap, sett, {}, {"low": 80}, st)
assert found == [] and st["suspect_ref"] == 1 and st["closest"][0][-2] is True and st["closest"][0][0] > 5, st
print("LOG PIÙ VICINE OK")

# --- quasi occasioni nel riepilogo serale -------------------------------------
def quasi(items, low, **kw):
    st = {"closest": [], "suspect_ref": 0, "near": [], "near_suspect": 0}
    found = monitor.deals_for_group("7", bp7, exp7, False, items, {**sett, **kw}, {}, {"low": low}, st)
    return found, st
# incasso 75,50 €: 72 € -> +3,50 € quasi; 73 € doppione della stessa carta; 75 € -> +0,50 € no; 71 € non CT Zero no
items = [(72.0, prod(601, 7, 72), True), (73.0, prod(602, 7, 73), True), (75.0, prod(603, 7, 75), True),
         (71.0, prod(604, 7, 71), False), (90.0, prod(605, 7, 90), True), (95.0, prod(606, 7, 95), True),
         (99.0, prod(607, 7, 99), True)]
found, st = quasi(items, 80)
assert found == [] and [n["price"] for n in st["near"]] == [72, 73], st
# guadagno sopra i 5 € ma margine sotto il 10%: quasi occasione
found, st2 = quasi([(70.0, prod(608, 7, 70), True)], 80)
assert found == [] and st2["near"][0]["profit"] == 5.5, st2
# un'occasione vera non è anche una quasi occasione
found, st2 = quasi([(60.0, prod(609, 7, 60), True)], 80)
assert len(found) == 1 and st2["near"] == [], st2
# carta economica: non può dare 5 € di guadagno, ma una quasi occasione sì (incasso 4,25 €)
found, st2 = quasi([(2.0, prod(610, 7, 2), True)], 5)
assert found == [] and st2["near"][0]["profit"] == 2.25, st2
# quasi tutte le copie sotto soglia: prezzo Cardmarket incoerente, niente
found, st2 = quasi([(72.0, prod(611 + i, 7, 72), True) for i in range(3)], 80)
assert st2["near"] == [] and st2["near_suspect"] == 1, st2
scfg = {"min_reference_eur": 5, "move_pct": 25, "max_lines": 10}
txt = monitor.build_daily_summary({"expansions": {}}, {}, {}, scfg, st["near"], sett)
assert txt.count("•") == 1 and "Quasi occasioni" in txt and "72,00 €" in txt and "+3,50 €" in txt, txt
assert "Quasi occasioni" not in monitor.build_daily_summary({"expansions": {}}, {}, {}, scfg, [], sett)
print(txt)
# riepilogo pieno (10 salite, 10 discese, 10 quasi occasioni con nomi lunghi): sta nel limite di Telegram
_lname = "Carta dal nome molto lungo ex Special Illustration Rare"
_idx = {"expansions": {"1": {"name": "Scarlet & Violet—Espansione dal nome lungo", "blueprints": {
    str(i): {"name": f"{_lname} {i}", "rarity": "Special Illustration Rare"} for i in range(20)}}}}
from datetime import timedelta  # noqa: E402
_d0, _d7 = state.today(), (state.now() - timedelta(days=7)).date().isoformat()
_hist = {str(i): {_d7: 1000, _d0: (2000 if i < 10 else 500)} for i in range(20)}
_near = [dict(st["near"][0], name=f"{_lname} {i}", url=f"https://www.cardtrader.com/en/cards/{900000 + i}",
              profit=3 + i / 10) for i in range(10)]
_full = monitor._summary_text(_idx, _hist, {}, scfg, _near, sett)
_fit = monitor.build_daily_summary(_idx, _hist, {}, scfg, _near, sett)
assert len(_full) > 4096 and len(_fit) <= monitor.SUMMARY_MAX_CHARS and "Quasi occasioni" in _fit, (len(_full), len(_fit))
assert monitor.build_daily_summary({"expansions": {}}, {}, {}, scfg, st["near"], sett) == txt
print("QUASI OCCASIONI OK")

# --- Cardtrader che risponde solo errori: il giro risulta fallito -------------
orig = FakeCT.get_marketplace_products_by_expansion
def always_401(self, eid, language=None):
    raise RuntimeError("401 Unauthorized")
FakeCT.get_marketplace_products_by_expansion = always_401
try:
    monitor.main()
    raise AssertionError("doveva fallire")
except SystemExit as e:
    assert "GIRO FALLITO" in str(e), e
FakeCT.get_marketplace_products_by_expansion = orig
monitor.main()        # con Cardtrader di nuovo a posto il giro torna normale
print("CARDTRADER IN ERRORE: GIRO FALLITO OK")

# --- inserzione a 0 €: scartata, il giro non si ferma ------------------------
MARKET[100][1].append(prod(700, 1, 0))
monitor.main()
MARKET[100][1].pop()
print("PREZZO ZERO OK")

# --- carte alterate o firmate: escluse anche se "signed" viene prima di "altered"
assert monitor.is_graded_or_altered(prod(1, 1, 5, signed=False, altered=True))
assert monitor.is_graded_or_altered(prod(1, 1, 5, signed="true", altered=False))
assert monitor.is_graded_or_altered(prod(1, 1, 5, graded=True))
assert not monitor.is_graded_or_altered(prod(1, 1, 5, signed=False, altered=False))
print("ALTERATE E FIRMATE ESCLUSE OK")

# --- più di 5 occasioni sulla stessa carta: più messaggi nello stesso giro -----
cmf = json.load(open("cardmarket_prices.json")); cmf["cards"]["1"]["low"] = 90
json.dump(cmf, open("cardmarket_prices.json", "w"))
for i in range(8):
    MARKET[100][1].append(prod(800 + i, 1, 95))            # inserzioni normali: mediana alta
for i in range(6):
    MARKET[100][1].append(prod(601 + i, 1, 31 + i))         # 6 nuove + la n. 99 a 30 € = 7 occasioni
prima = open("sent_alerts.json").read()
FakeTG.sent = []
monitor.main()
msgs = [m for m in FakeTG.sent if m.startswith("⚡") and "Charizard ex" in m]
assert len(msgs) == 2 and "5 occasioni" in msgs[0] and "2 occasioni" in msgs[1], FakeTG.sent
sent = json.load(open("sent_alerts.json"))
tutte = {"1:99"} | {f"1:{601 + i}" for i in range(6)}
assert tutte <= set(sent), set(sent)
FakeTG.sent = []
monitor.main()
assert not [m for m in FakeTG.sent if m.startswith("⚡")], FakeTG.sent          # niente doppioni

# --- Telegram rifiuta un messaggio: gli altri partono, quello si ritenta al giro dopo
open("sent_alerts.json", "w").write(prima)
class TGRifiuta(FakeTG):
    def send(self, text, image_url=None):
        if "5 occasioni" in text:
            return False
        return super().send(text, image_url)
monitor.Telegram = TGRifiuta
FakeTG.sent = []
monitor.main()
sent = json.load(open("sent_alerts.json"))
assert {"1:605", "1:606"} <= set(sent) and "1:99" not in sent and "1:601" not in sent, set(sent)
monitor.Telegram = FakeTG
FakeTG.sent = []
monitor.main()
msgs = [m for m in FakeTG.sent if m.startswith("⚡")]
assert len(msgs) == 1 and "5 occasioni" in msgs[0], FakeTG.sent

# dopo 3 rifiuti di fila si smette; un messaggio riuscito azzera il conto; limite per giro
def deal(i, profit=10):
    return {"price": 5, "ref": 20, "trend": 20, "capped": False, "discount": 50, "profit": profit, "margin": 99,
            "expansion": "E", "number": "1", "rarity": "R", "language": "en", "reverse": False,
            "condition": "Near Mint", "seller": "s", "country": "DE", "hub": True, "cheaper_than": None,
            "alert_key": f"9:{i}", "url": "u", "cm_url": "c", "image": None}
class TGEsiti:
    def __init__(self, esiti): self.esiti, self.n = list(esiti), 0
    def send_rich(self, content): return False
    def send(self, text, image_url=None):
        self.n += 1
        return self.esiti.pop(0)
def invia(esiti, n, max_msgs=500):
    tgx, sa2 = TGEsiti(esiti), {}
    nt = monitor.Notifier(tgx, {"paused": False}, sa2, max_msgs, False)
    nt.send({f"C{i}": [deal(i, 100 - i)] for i in range(n)})
    nt.send({"Altra": [deal(99)]})                          # espansione successiva
    return tgx.n, set(sa2)
assert invia([False] * 9, 5) == (3, set())
assert invia([False, False, True, False, True, True], 5) == (6, {"9:2", "9:4", "9:99"})
assert invia([True] * 9, 5, max_msgs=2) == (2, {"9:0", "9:1"})
print("INVII OK")

# --- giro interrotto a metà: i messaggi già mandati restano segnati ------------
open("sent_alerts.json", "w").write(prima)
_exps = FakeCT.get_marketplace_products_by_expansion
_idx0 = open("cards_index.json").read()
_i = json.loads(_idx0)
_i["expansions"]["200"] = {"name": "Base Set", "code": "bs", "blueprints": {"2": {"name": "Tyranitar ex"}}}
json.dump(_i, open("cards_index.json", "w"))
def interrotto(self, eid, language=None):
    if eid == 200:
        os.kill(os.getpid(), monitor.signal.SIGTERM)
    return _exps(self, eid, language)
FakeCT.get_marketplace_products_by_expansion = interrotto
_run = state.load_bot_state()["last_run_at"]
try:
    monitor.main()
    raise AssertionError("doveva interrompersi")
except SystemExit as e:
    assert "interrotto" in str(e), e
assert tutte <= set(json.load(open("sent_alerts.json"))) and state.load_bot_state()["last_run_at"] == _run
FakeCT.get_marketplace_products_by_expansion = _exps
open("cards_index.json", "w").write(_idx0)
print("GIRO INTERROTTO OK")

# --- carta per carta: la risposta per espansione può essere ferma da ore ---------
_sa = open("sent_alerts.json").read()
def giro():
    FakeTG.sent = []
    CHIESTE.clear()
    open("sent_alerts.json", "w").write(prima)
    monitor.main()
    return set(json.load(open("sent_alerts.json"))) - set(json.loads(prima))
# 1:601-606 e 1:99 già vendute, 1:950 appena caricata: conta la risposta della singola carta
DIRETTE[1] = [p for p in MARKET[100][1] if p["price"]["cents"] >= 9000] + [prod(950, 1, 33)]
assert giro() == {"1:950"}, FakeTG.sent
assert 1 in CHIESTE and 3 not in CHIESTE, CHIESTE          # Pikachu ex è tra le carte escluse
_reg = monitor.build_settings(json.load(open("config.json")), {"overrides": {}})
assert monitor.can_give_deal({"name": "X"}, {"low": 6}, _reg)
assert monitor.can_give_deal({"name": "X"}, {"low": 1, "low_rev": 6}, _reg)     # vale solo la reverse
assert not monitor.can_give_deal({"name": "X"}, {"low": 5.5}, _reg)           # mai 5 € di guadagno
assert not monitor.can_give_deal({"name": "X"}, None, _reg)
# la stessa copia costa 100 volte tanto nella risposta della singola carta: vale l'altra
DIRETTE[1] = [prod(602, 1, 3200), prod(950, 1, 33)]
assert giro() == {"1:950", "1:602"} and "32,00 €" in "".join(FakeTG.sent), FakeTG.sent
DIRETTE[1] = DIRETTE[1][1:]
# la richiesta della singola carta non riesce: vale la risposta per espansione
_sola = FakeCT.get_marketplace_products
def sola_giu(self, bp_id, language=None):
    raise RuntimeError("503 Service Unavailable")
FakeCT.get_marketplace_products = sola_giu
assert giro() == tutte
FakeCT.get_marketplace_products = _sola
# tempo finito: il giro dopo riparte dalla prima espansione non completata
_c = json.load(open("config.json"))
json.dump({**_c, "scan": {"max_minutes": -1}}, open("config.json", "w"))
assert giro() == tutte and not CHIESTE and state.load_bot_state()["next_expansion"] == "100"
json.dump(_c, open("config.json", "w"))
assert giro() == {"1:950"} and "next_expansion" not in state.load_bot_state()
DIRETTE.clear()
open("sent_alerts.json", "w").write(_sa)
print("CARTA PER CARTA OK")

# --- salute: bot fermo e giri falliti --------------------------------------------
from datetime import timedelta  # noqa: E402
def fermo(minuti):
    return monitor.stopped_message({"last_run_at": (state.now() - timedelta(minutes=minuti)).isoformat()},
                                   {"max_gap_minutes": 180})
assert fermo(130) is None and "5 h 10 min" in fermo(310) and monitor.stopped_message({}, {}) is None
import health  # noqa: E402
health.Telegram = FakeTG
FakeTG.sent = []
health.main(); health.main()
bs2 = state.load_bot_state()
assert len(FakeTG.sent) == 1 and "fallito" in FakeTG.sent[0] and bs2["failures_in_a_row"] == 2, FakeTG.sent
monitor.main()
assert state.load_bot_state()["failures_in_a_row"] == 0
print("SALUTE OK")

# --- andamento del prezzo nel messaggio -------------------------------------------
def giorni_fa(n):
    return (state.now() - timedelta(days=n)).date().isoformat()
assert monitor.trend_changes({giorni_fa(7): 1000, giorni_fa(31): 800}, 12) == {7: 20, 30: 50}
assert monitor.trend_changes({giorni_fa(7): 50}, 12) == {} and monitor.trend_changes({}, 12) == {}
msg = monitor.format_message("X", [dict(deal(1), changes={7: 20, 30: 50})])
assert "20,00 € (+20% in 7 giorni, +50% in 30 giorni)" in msg and "salito da poco" in msg, msg
msg = monitor.format_message("X", [dict(deal(1), changes={7: -12})])
assert "(-12% in 7 giorni)" in msg and "salito da poco" not in msg, msg
print("ANDAMENTO PREZZO OK")

# --- registro permanente dei prezzi -------------------------------------------------
import registro  # noqa: E402
nomi = {"1": ["1", "Charizard ex", "Obsidian Flames", "223", "SIR"], "2": ["2", "Pidgey", "Base; Set", "", ""]}
oggi = state.now().date()
storia = {"1": {giorni_fa(i): 1500 if i < 4 else 1000 for i in range(35)}, "2": {giorni_fa(0): 100}, "1:en": {giorni_fa(0): 1}}
registro.update(storia, nomi, "reg")
registro.update({"1": {giorni_fa(0): 1600}}, {}, "reg")       # giorno aggiornato, descrizione conservata
serie = registro.read_series(giorni_fa(95), "reg")
assert serie["1"] == {**storia["1"], giorni_fa(0): 1600} and serie["2"] == storia["2"] and "1:en" not in serie, serie
assert registro.write_trends(serie, nomi, oggi, 5, "reg") == 1
righe = open("reg/tendenze.csv", encoding="utf-8-sig").read().splitlines()
assert righe[1] == "1;Charizard ex;Obsidian Flames;223;SIR;15,00;10,00;50;10,00;50;;", righe
assert registro.changes({giorni_fa(0): 100, giorni_fa(1): 100, giorni_fa(7): 1, giorni_fa(8): 1}, oggi) == (100, {})
print("REGISTRO OK")

# --- messaggi strutturati: scheda, tabella, riepilogo ----------------------------------
import xml.etree.ElementTree as ET  # noqa: E402
def albero(contenuto):
    assert len(contenuto) <= 32768
    return ET.fromstring("<x>" + contenuto.replace(" bordered striped compact", "").replace(" bordered striped", "") + "</x>")
def testo(el):
    return "".join(el.itertext()).replace("\u00a0", " ").replace("\u2011", "-")
def celle(el):
    return [[testo(c) for c in r] for r in el.iter("tr")]
x1 = deal(1, 10) | {"expansion": "A & B", "set_code": "obf", "number": "223/197", "url": "https://x/1?a=1&b=2",
                    "image": "https://x/i.jpg", "changes": {7: 30}, "seller": "S <3 1-Day Ready"}
x2 = deal(2, 20) | {"set_code": None, "language": "jp", "reverse": True, "cheaper_than": 9, "discount": 85}
a1 = albero(monitor.format_deals_rich("Koa <x>", [x1]))
scheda = dict(celle(a1))
assert testo(a1.find("h3")) == "⚡ Koa <x>" and scheda["Compri a"] == "5,00 €", scheda
assert scheda["Rivendi a"] == "20,00 € (minimo Cardmarket)" and scheda["Guadagno netto"] == "+10,00 € (+99%)", scheda
assert scheda["Trend"] == "20,00 € (+30% in 7 giorni)" and "📈" in testo(a1) and scheda["Set"] == "A & B", scheda
assert scheda["Stato"] == "Near Mint · 🇬🇧 Inglese" and scheda["Venditore"] == "🇩🇪 S <3", scheda
assert a1.find("details/img").get("src") == "https://x/i.jpg" and a1.find("p/a") is not None
a2 = albero(monitor.format_deals_rich("Koa", [x2, x1]))
assert celle(a2)[1:] == [["OBF-223 NM 🇬🇧 📈", "5,00 €", "20,00 €", "+10,00 €", "🇩🇪 S <3"],
                         ["E NM 🇯🇵 Rev. ⬇️⚠️", "5,00 €", "20,00 €", "+20,00 €", "🇩🇪 s"]], celle(a2)   # sospetta in fondo
a3 = albero(monitor.build_summary_rich(_idx, _hist, {}, scfg, _near, sett))
assert len(list(a3.iter("table"))) == 3 and "Quasi occasioni" in testo(a3) and "+100%" in testo(a3) and "-50%" in testo(a3)
assert "Nessuna carta" in testo(albero(monitor.build_summary_rich({"expansions": {}}, {}, {}, scfg, [], sett)))
class TGRicco:
    def __init__(self, ok): self.ok, self.ricchi, self.testi = ok, [], []
    def send_rich(self, c): self.ricchi.append(c); return self.ok
    def send(self, t, image_url=None): self.testi.append(t); return True
for ok in (True, False):
    tgx, stato, sa3 = TGRicco(ok), {"paused": False}, {}
    monitor.Notifier(tgx, stato, sa3, 500, True).send({"X": [dict(x1)]})
    assert len(tgx.ricchi) == 1 and len(tgx.testi) == (0 if ok else 1) and list(sa3) == ["9:1"]
    assert list(stato["last_formats"]) == ["tabella" if ok else "testo"]
print("MESSAGGI STRUTTURATI OK")

# --- verifica quotidiana ------------------------------------------------------------------
import verifica  # noqa: E402
verifica.CardTraderClient = FakeCT
monitor.main()
bs3 = state.load_bot_state()
ids_mercato = [p["id"] for l in MARKET[100].values() for p in l if p["properties_hash"]["pokemon_language"] in ("en", "jp")]
assert bs3["max_listing_id"] == bs3["newest_listing_id"] == max(ids_mercato), bs3
_since = bs3["newest_listing_since"]
monitor.main()
assert state.load_bot_state()["newest_listing_since"] == _since        # dati fermi: la data non cambia
bs3 = state.load_bot_state()
verifica.take_photo()
foto = json.load(open("verifica.json"))
assert foto["expansions"] == 1 and foto["deals"] and {x["status"] for x in foto["deals"]} == {"segnalata"}, foto
sa4 = state.load_sent_alerts()
x = foto["deals"][0]
assert verifica.status(x, {}, bs3, 10) == "persa" and verifica.status(x, {}, {"max_listing_id": 0}, 10) == "da ricontrollare"
assert verifica.status(x, {}, {"max_listing_id": 1}, 10) == "nuova" and verifica.status(x, {}, {"paused": True}, 10) == "bot in pausa"
assert verifica.status(x | {"price": x["price"] / 2}, sa4, bs3, 10) == "ribasso non segnalato"
foto["deals"][0]["status"] = "persa"
foto["skipped"] = [[10.0, 50, "N's Zorua", "Pokémon Center", 40.0, 60.0, "en"]]
assert verifica.build_report(foto, sa4, bs3, 10)[1] == []             # segnalata nel frattempo
rap, perse = verifica.build_report(foto, {}, bs3, 10)
assert foto["direct_cards"] >= 1 and foto["direct_new"] == foto["direct_deals"] == 0, foto
# un'occasione che la risposta per espansione non mostra: la trova il controllo diretto
DIRETTE[1] = [prod(99999, 1, 20)]
verifica.take_photo()
foto2 = json.load(open("verifica.json"))
assert foto2["direct_new"] == foto2["direct_deals"] == 1, foto2
# e le copie già vendute non contano come perse
assert [x["alert_key"] for x in foto2["deals"] if x["alert_key"].startswith("1:")] == ["1:99999"], foto2
DIRETTE.clear()
assert len(perse) == 1 and "NON SEGNALATE: 1" in rap and x["url"] in rap and "N's Zorua" in rap, rap
print("VERIFICA QUOTIDIANA OK")
del MARKET[100][1][-14:]

# --- salvataggio atomico: nessun file .tmp lasciato in giro --------------------
state.save_json("prova.json", {"a": 1})
assert state.load_json("prova.json", None) == {"a": 1} and not os.path.exists("prova.json.tmp")

# --- Retry-After: decimali o date non fanno fallire la richiesta --------------
import cardtrader_api  # noqa: E402
assert cardtrader_api.retry_after_seconds("7") == 7
assert cardtrader_api.retry_after_seconds("1.5") == 1.5
assert cardtrader_api.retry_after_seconds("Wed, 21 Oct 2026 07:28:00 GMT") == 10
assert cardtrader_api.retry_after_seconds(None) == 10
# dopo un "troppe richieste" il ritmo si dimezza, al massimo fino a una richiesta ogni 2 secondi
_ct = cardtrader_api.CardTraderClient("x", request_delay=0.5)
_ct.slow_down(); assert _ct.request_delay == 1
_ct.slow_down(); _ct.slow_down(); assert _ct.request_delay == 2
assert cardtrader_api.retry_after_seconds("3600") == 60
print("RETRY-AFTER OK")
# --- prezzi Cardmarket: una carta in errore non ferma l'aggiornamento ----------
import requests  # noqa: E402
import update_cardmarket_prices as ucp  # noqa: E402
cwd = os.getcwd()
os.chdir(tempfile.mkdtemp())
json.dump({"expansions": {"1": {"name": "Set", "blueprints": {
    "10": {"name": "A", "number": "1"}, "11": {"name": "B", "number": "2"}}}}}, open("cards_index.json", "w"))
def finto_get(path, lang):
    if path == "/sets":
        return [{"id": "s1", "name": "Set"}]
    if path == "/sets/s1":
        return {"cards": [{"id": "s1-1", "localId": "1"}, {"id": "s1-2", "localId": "2"}]}
    if path == "/cards/s1-1":
        raise requests.ConnectionError("giù")
    return {"pricing": {"cardmarket": {"low": 3.0, "trend": 4.0}}}
ucp.get = finto_get
ucp.main()
assert list(json.load(open("cardmarket_prices.json"))["cards"]) == ["11"]
print("PREZZI CARDMARKET CON UN ERRORE OK")
# --- TCGdex sovraccarico (503 a ogni tentativo): errore, non "senza prezzo" ----
import importlib, types  # noqa: E402
ucp = importlib.reload(ucp)  # di nuovo la get vera (sopra era stata sostituita)
class RispTcg:
    status_code, headers = 503, {}
_chiamate = []
ucp.session.get = lambda url, timeout=None: (_chiamate.append(url), RispTcg())[1]
ucp.time = types.SimpleNamespace(sleep=lambda s: None, time=ucp.time.time)
try:
    ucp.get("/cards/x", "en")
    raise AssertionError("doveva sollevare un errore")
except requests.HTTPError as e:
    assert "503" in str(e) and len(_chiamate) == 4, (e, _chiamate)
# un set che non si scarica non ferma l'aggiornamento: le altre carte hanno il prezzo
json.dump({"expansions": {
    "1": {"name": "Set", "blueprints": {"10": {"name": "A", "number": "1"}, "11": {"name": "B", "number": "2"}}},
    "2": {"name": "Altro", "blueprints": {"20": {"name": "C", "number": "1"}}}}}, open("cards_index.json", "w"))
def finto_get2(path, lang):
    if path == "/sets":
        return [{"id": "s1", "name": "Set"}, {"id": "s2", "name": "Altro"}]
    if path == "/sets/s1":
        raise requests.HTTPError("TCGdex: errore 503 dopo 4 tentativi")
    if path == "/sets/s2":
        return {"cards": [{"id": "s2-1", "localId": "1"}]}
    return {"pricing": {"cardmarket": {"low": 3.0, "trend": 4.0}}}
ucp.get = finto_get2
ucp.main()
assert list(json.load(open("cardmarket_prices.json"))["cards"]) == ["20"]
# elenco set non scaricabile: niente file nuovo (resta quello di ieri)
def finto_get3(path, lang):
    raise requests.HTTPError("TCGdex: errore 503 dopo 4 tentativi")
ucp.get = finto_get3
try:
    ucp.main()
    raise AssertionError("doveva fermarsi")
except SystemExit as e:
    assert "TCGdex non risponde" in str(e), e
assert list(json.load(open("cardmarket_prices.json"))["cards"]) == ["20"]
os.chdir(cwd)
print("TCGDEX SOVRACCARICO OK")
# --- Telegram: un 429 o una connessione caduta si riprovano una volta ----------
class Risp:
    def __init__(self, code, data=None, headers=None):
        self.status_code, self._data, self.headers, self.text = code, data, headers or {}, str(data)
    def json(self):
        if self._data is None:
            raise ValueError("niente JSON")
        return self._data
risposte = []
def finto_post(url, json=None, timeout=None):
    r = risposte.pop(0)
    if isinstance(r, Exception):
        raise r
    return r
telegram_bot.requests.post = finto_post
tgr = telegram_bot.Telegram("t", "42")
risposte[:] = [Risp(429, {"ok": False, "parameters": {"retry_after": 3}}), Risp(200, {"ok": True})]
assert tgr.send("ciao") and risposte == []
risposte[:] = [requests.ConnectionError("giù"), Risp(200, {"ok": True})]
assert tgr.send("ciao") and risposte == []
risposte[:] = [Risp(429, {}), Risp(429, {})]           # due rifiuti di fila: niente terzo tentativo
assert not tgr.send("ciao") and risposte == []
assert telegram_bot.retry_after(Risp(429, None, {"Retry-After": "7"})) == 7
assert telegram_bot.retry_after(Risp(429, {"parameters": {"retry_after": 999}})) == 30
assert telegram_bot.retry_after(Risp(429, None)) == 5
print("TELEGRAM 429 OK")
# --- listino Cardmarket e carte di altre rarità --------------------------------
assert listino.convert({"low": 400, "trend": 10}) == {"low": 10, "trend": 10, "capped": True}   # minimo gonfiato
assert listino.convert({"low": 8, "trend": 10, "low-holo": 3, "avg30-holo": 4}) == {
    "low": 8, "trend": 10, "low_rev": 3, "trend_rev": 4}
assert listino.convert({"low": 500, "trend": None}) is None                                    # mai venduta
assert listino.card_price({"cm_ids": [1, 2]}, {1: {"low": 1}, 2: {"low": 2}}) is None            # ambigua
assert listino.is_chinese({"name": "CSV8: Brilliant Fantasy", "code": "csv8"})
assert listino.is_chinese({"name": "Gem Pack Vol.7", "code": "cbb7c"})
assert not listino.is_chinese({"name": "Celestial Storm", "code": "ces"})
os.chdir(tempfile.mkdtemp())
c = json.load(open(os.path.join(ROOT, "config.json")))
c["daily_summary"]["hour"] = 24
json.dump(c, open("config.json", "w"))
BPS = [("1", "Charizard ex", "Ultra Rare", 11), ("2", "Pidgey", "Common", 12), ("3", "Snorlax", "Holo Rare", 13),
       ("4", "Blastoise", "Fixed", 14), ("5", "Swinub", "Common", 15)]
class CT2(FakeCT):
    def get_expansions(self, gid):
        return [{"id": 300, "name": "Jungle", "code": "ju"}, {"id": 301, "name": "CSV1: Eternal Birth", "code": "csv1"}]
    def get_blueprints_for_expansion(self, eid):
        off = 0 if eid == 300 else 100
        return [{"id": int(i) + off, "name": n, "card_market_ids": [m], "fixed_properties": {"pokemon_rarity": r}}
                for i, n, r, m in BPS]
    def get_marketplace_products_by_expansion(self, eid, language=None):
        assert eid == 300, "i set cinesi non si scaricano"
        return self.SOLE
    SOLE = {3: [prod(1, 3, 10), prod(2, 3, 30), prod(3, 3, 31), prod(4, 3, 32)],
            5: [prod(5, 5, 6), prod(6, 5, 30), prod(7, 5, 31)]}
GUIDE = {11: {"low": 50, "trend": 60}, 12: {"low": .02, "trend": .1}, 13: {"low": 20, "trend": 25},
         14: {"low": 400, "trend": 450}, 15: listino.convert({"low": 115, "trend": 13})}
listino.download_guide = lambda: GUIDE
build_card_index.CardTraderClient = monitor.CardTraderClient = CT2
assert not build_card_index.index_is_current(c)
build_card_index.main()
assert build_card_index.index_is_current(c)
assert set(json.load(open("cards_index.json"))["expansions"]["300"]["blueprints"]) == {"1"}     # resta com'era
ex = json.load(open("cards_index_extra.json"))["expansions"]
assert list(ex) == ["300"] and set(ex["300"]["blueprints"]) == {"3", "5"}, ex     # no Pidgey (0,02 €), no Fixed, no cinesi
assert set(json.load(open("listino_prices.json"))["cards"]) == {"1", "3", "5"}
FakeTG.sent = []
monitor.main()
msgs = [m for m in FakeTG.sent if m.startswith("⚡")]
assert len(msgs) == 2 and "Snorlax" in msgs[0] and "+8,50 €" in msgs[0] and "(minimo Cardmarket)" in msgs[0], msgs
assert "Swinub" in msgs[1] and "rivendi a 13,00 € (trend Cardmarket)" in msgs[1], msgs            # non 115 €
listino.main()
assert not monitor.too_old(json.load(open("listino_prices.json"))) and monitor.too_old({"updated": "2026-01-01T00:00:00+00:00"})
print("LISTINO E ALTRE RARITÀ OK")

# set in errore durante la ricostruzione: anche le carte in più restano
_ex_prev = json.load(open("cards_index_extra.json"))
_ex_prev["expansions"]["300"]["blueprints"]["2"] = {"name": "Pidgey", "rarity": "Common", "cm_ids": [12]}  # 0,02 €
_ex_prev["expansions"]["300"]["blueprints"]["4"] = {"name": "Blastoise", "rarity": "Fixed", "cm_ids": [14]}  # esclusa
_ex_prev["expansions"]["302"] = {"name": "Solo carte in più", "code": "sx",
                                 "blueprints": {"7": {"name": "Eevee", "rarity": "Common", "cm_ids": [13]}}}
json.dump(_ex_prev, open("cards_index_extra.json", "w"))
class CT3(CT2):
    def get_expansions(self, gid):
        return super().get_expansions(gid) + [{"id": 302, "name": "Solo carte in più", "code": "sx"}]
    def get_blueprints_for_expansion(self, eid):
        raise RuntimeError("503 Service Unavailable")
build_card_index.CardTraderClient = CT3
build_card_index.main()
ex = json.load(open("cards_index_extra.json"))["expansions"]
assert set(ex) == {"300", "302"}, ex.keys()
assert set(ex["300"]["blueprints"]) == {"3", "5"}, ex["300"]["blueprints"].keys()      # no Pidgey, no Fixed
assert set(json.load(open("cards_index.json"))["expansions"]["300"]["blueprints"]) == {"1"}
assert {"1", "3", "5", "7"} <= set(json.load(open("listino_prices.json"))["cards"])
build_card_index.CardTraderClient = CT2
print("CARTE IN PIÙ CON SET IN ERRORE OK")
print("TUTTI I TEST OK")
