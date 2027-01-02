"""Sola lettura: la versione dei dati dipende dalla connessione?"""
import os, time
import requests
from concurrent.futures import ThreadPoolExecutor
U = "https://api.cardtrader.com/api/v2/marketplace/products"
H = {"Authorization": "Bearer " + os.environ["CARDTRADER_TOKEN"], "Accept": "application/json"}
def ask(get, **params):
    r = get(U, headers=H, params=params, timeout=90)
    if r.status_code != 200: return f"err{r.status_code}"
    d = r.json(); ids = [p["id"] for l in d.values() for p in l]
    return f"{len(ids)}/{max(ids, default=0)}"
CASI = [{"expansion_id": 2917}, {"expansion_id": 2917, "language": "jp"}, {"expansion_id": 4368, "language": "jp"},
        {"expansion_id": 3156, "language": "jp"}, {"blueprint_id": 212422}, {"blueprint_id": 212422, "language": "en"}]
r = requests.get(U, headers=H, params=CASI[2], timeout=60)
print("DATO intestazioni", {k: v for k, v in r.headers.items() if k.lower() not in ("etag", "content-type", "set-cookie")}, "cookie", [c.name for c in r.cookies])
def caso(p):
    nuove = []
    for _ in range(12): nuove.append(ask(requests.get, **p)); time.sleep(1)
    s = requests.Session(); stessa = [ask(s.get, **p) for _ in range(4)]
    return f"DATO {p} nuove connessioni {nuove} | stessa {stessa}"
with ThreadPoolExecutor(3) as pool:
    for riga in pool.map(caso, CASI): print(riga, flush=True)
