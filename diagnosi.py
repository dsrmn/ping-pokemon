"""Sola lettura: quale richiesta a Cardtrader dà inserzioni aggiornate?"""
import json, os, time
import requests
from concurrent.futures import ThreadPoolExecutor
U = "https://api.cardtrader.com/api/v2/marketplace/products"
S = requests.Session(); S.headers.update({"Authorization": "Bearer " + os.environ["CARDTRADER_TOKEN"], "Accept": "application/json"})
def ask(**params):
    t = time.time(); r = S.get(U, params=params, timeout=90); dt = time.time() - t; time.sleep(.5)
    if r.status_code != 200: return {"err": r.status_code}, {}
    d = r.json(); groups = d if isinstance(d, dict) else {"": d}
    by = {}
    for k, l in groups.items():
        for p in l: by.setdefault(str(p.get("blueprint_id", k)), {})[p["id"]] = (p["price"]["cents"], (p.get("properties_hash") or {}).get("pokemon_language"))
    ids = [i for l in by.values() for i in l]
    h = {k.lower(): v for k, v in r.headers.items() if k.lower() in ("age", "cf-cache-status", "x-cache", "cache-control", "etag", "last-modified", "x-runtime")}
    return {"n": len(ids), "max": max(ids, default=0), "s": round(dt, 1), "kb": len(r.content) // 1024, "h": h}, by
idx = json.load(open("cards_index.json"))["expansions"]
pick = sorted(idx, key=lambda e: -int(e))[:4] + sorted(idx, key=lambda e: -len(idx[e]["blueprints"]))[:5]
for e in dict.fromkeys(pick):
    print("==", e, idx[e]["name"])
    res = {}
    for name, q in (("senza lingua", {}), ("senza lingua bis", {}), ("en", {"language": "en"}), ("jp", {"language": "jp"}), ("ja", {"language": "ja"}), ("extra", {"_": int(time.time())})):
        info, res[name] = ask(expansion_id=e, **q); print("  ", name, info)
    base = res["senza lingua"]
    for b in sorted(base, key=lambda b: -len(base[b]))[:3]:
        for name, q in (("carta", {}), ("carta en", {"language": "en"})):
            info, one = ask(blueprint_id=b, **q); one = one.get(b, {})
            A = {i: v for i, v in base[b].items() if name == "carta" or v[1] == "en"}
            both = set(A) & set(one)
            print("  ", name, b, info, "| solo carta", len(set(one) - set(A)), "solo espansione", len(set(A) - set(one)),
                  "prezzi diversi", sum(A[i][0] != one[i][0] for i in both), "su", len(both))
