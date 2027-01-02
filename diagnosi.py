"""Sola lettura: ogni quanto si aggiornano le risposte di Cardtrader?"""
import os, time
import requests
U = "https://api.cardtrader.com/api/v2/marketplace/products"
S = requests.Session(); S.headers.update({"Authorization": "Bearer " + os.environ["CARDTRADER_TOKEN"], "Accept": "application/json"})
def ask(**params):
    r = S.get(U, params=params, timeout=90); time.sleep(.4)
    if r.status_code != 200: return f"err{r.status_code}"
    d = r.json(); ids = [p["id"] for l in (d.values() if isinstance(d, dict) else [d]) for p in l]
    return f"{len(ids)}/{max(ids, default=0)}"
print("legenda: espansione tutte|lingua|lingua bis (numero inserzioni/id piu' alto)", flush=True)
for giro in range(6):
    if giro: time.sleep(540)
    t = time.strftime("%H:%M")
    for e, l in ((4400, "en"), (3007, "en"), (2917, "jp"), (3156, "jp"), (4368, "jp")):
        print("DATO", t, e, ask(expansion_id=e), ask(expansion_id=e, language=l), ask(expansion_id=e, language=l), flush=True)
    print("DATO", t, "carta 212422", ask(blueprint_id=212422), "carta 370828", ask(blueprint_id=370828), flush=True)
