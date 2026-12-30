import json, os, time, requests, statistics
import build_card_index as B, monitor as M
old = json.load(open("cards_index.json"))["expansions"]
tcg = json.load(open("cardmarket_prices.json"))["cards"]
r = requests.get("https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json", timeout=120)
print("LISTINO", r.status_code, len(r.content)); r.raise_for_status()
g = r.json(); print("LISTINO data", g.get("createdAt"), "esempio", g["priceGuides"][0])
guide = {x["idProduct"]: x for x in g["priceGuides"]}
# indice con TUTTE le rarità (solo in memoria)
cfg = json.load(open("config.json"))
cfg["allowed_rarities"] += [k for k in json.load(open("rarities_seen.json"))]
json.dump(cfg, open("config.json", "w"))
import sys
sys.argv = ["x"]; t = time.time(); B.main(); print("INDICE in", round(time.time() - t), "s")
allx = json.load(open("cards_index.json"))["expansions"]
f = lambda v: round(float(v), 2) if v else None
gp = {}; multi = 0
for e in allx.values():
    for i, b in e["blueprints"].items():
        ids = [x for x in (b.get("cm_ids") or []) if x in guide]
        multi += len(ids) > 1
        if len(ids) == 1:
            x = guide[ids[0]]
            if x.get("low"):
                gp[i] = {k: v for k, v in {"low": f(x.get("low")), "trend": f(x.get("trend") or x.get("avg")),
                         "low_rev": f(x.get("low-holo")), "trend_rev": f(x.get("trend-holo"))}.items() if v}
both = [i for i in tcg if i in gp]
print("CONFRONTO stesso minimo (±2%):", sum(abs(gp[i]["low"] / tcg[i]["low"] - 1) < .02 for i in both), "su", len(both), "ambigue", multi)
oldids = {i for e in old.values() for i in e["blueprints"]}
print("PREZZI: indice attuale", len(oldids), "tcgdex", len(tcg), "listino", len(oldids & set(gp)), "| tutte", sum(len(e["blueprints"]) for e in allx.values()), "listino", len(gp))
mid = lambda P: {i: {**p, "low": round((p["low"] + p.get("trend", p["low"])) / 2, 2), "low_rev": None} for i, p in P.items()}
base = dict(sell_price="low", fee_pct=5, extra_cost=.5, min_profit=5, min_pct=10, near_min_profit=1, min_reference=2,
            ct_zero_only=True, languages={"en", "jp"}, countries=set(), deal_countries=set(), excluded=set(),
            min_condition_rank=2, renotify_pct=10)
EU = {"en", "jp", "it"}
S = {"1 attuale": (old, tcg, {}), "2 +listino": (old, gp, {}), "3 +listino+IT": (old, gp, {"languages": EU}),
     "4 tutte le carte": (allx, gp, {}), "5 tutte+IT": (allx, gp, {"languages": EU}),
     "6 attuale, meta strada": (old, mid(tcg), {}), "7 attuale, trend": (old, tcg, {"sell_price": "trend"}),
     "8 listino+IT meta strada": (old, mid(gp), {"languages": EU}), "9 tutte+IT meta strada": (allx, mid(gp), {"languages": EU})}
res = {k: ([], {"listings": 0, "ct_zero": 0, "no_cm": 0, "suspect_ref": 0, "closest": [], "near": [], "near_suspect": 0}) for k in S}
ct = M.CardTraderClient(os.environ["CARDTRADER_TOKEN"]); t = time.time(); err = 0
for n, (eid, exp) in enumerate(allx.items(), 1):
    if n % 100 == 0: print("..", n, len(allx), round(time.time() - t))
    try: prods = ct.get_marketplace_products_by_expansion(int(eid))
    except Exception as e: err += 1; continue
    for k, (idx, pr, kw) in S.items():
        if eid not in idx: continue
        d = M.check_expansion(idx[eid], prods, {**base, **kw}, {}, {}, pr, res[k][1])
        for name, L in d.items():
            for x in L: res[k][0].append((x["profit"], x["margin"], name, x["expansion"], x["rarity"], x["language"], x["condition"], x["price"], x["ref"], x["trend"], x["url"]))
print("SCAN", round(time.time() - t), "s errori", err)
for k, (d, st) in res.items():
    cards = {}
    for x in sorted(d, key=lambda x: -x[0]): cards.setdefault((x[-1], x[5]), x)
    n = M.best_near_deals(st["near"])
    print(f"\n=== {k}: occasioni {len(cards)} carte ({len(d)} copie) | quasi {len(n)} | incoerenti {st['suspect_ref']}")
    for x in list(cards.values())[:12]: print("  ", *x[:10], sep=" | ")
print("FINE")
