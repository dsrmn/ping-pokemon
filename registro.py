"""Registro permanente dei prezzi Cardmarket e tendenze delle carte.

price_history.json tiene solo gli ultimi giorni (config: price_history.keep_days).
Qui ogni giorno resta per sempre, in file CSV che si aprono con Excel:

  registro/prezzi-AAAA-MM.csv  una riga per carta, una colonna al giorno
  registro/tendenze.csv        prezzo di oggi e variazione a 7, 30 e 90 giorni,
                               prima le carte salite di più in una settimana

Il prezzo è il trend Cardmarket. Lo aggiorna ogni mattina il workflow dei
prezzi: se un giorno salta, i giorni mancanti si recuperano dallo storico.

Uso:  python registro.py
"""
import csv
import glob
import os
import statistics
import sys
from datetime import timedelta

from state import CONFIG_FILE, HISTORY_FILE, load_json, now

FOLDER = "registro"
INDEXES = ("cards_index.json", "cards_index_extra.json")
PERIODS = (7, 30, 90)
MAX_RATIO = 10   # oltre 10 volte in più o in meno è quasi sempre un errore, non un trend
INFO = ["id", "carta", "espansione", "numero", "rarità"]


def card_names():
    names = {}
    for path in INDEXES:
        for exp in (load_json(path, None) or {}).get("expansions", {}).values():
            for bp_id, bp in exp["blueprints"].items():
                names[bp_id] = [bp_id] + [str(x or "") for x in (bp.get("name"), exp.get("name"),
                                                                bp.get("number"), bp.get("rarity"))]
    return names


def _euro(cents):
    return "" if cents is None else f"{cents / 100:.2f}".replace(".", ",")


def _write(path, header, rows):
    tmp = path + ".tmp"
    # utf-8-sig, ";" e virgola decimale: Excel in italiano lo apre senza importazione
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    os.replace(tmp, path)


def read_month(path):
    """{id carta: [colonne descrittive, {giorno: centesimi}]}"""
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f, delimiter=";")
        days = next(rows)[len(INFO):]
        for r in rows:
            out[r[0]] = [r[:len(INFO)], {d: round(float(v.replace(",", ".")) * 100)
                                         for d, v in zip(days, r[len(INFO):]) if v}]
    return out


def update(history, names, folder=FOLDER):
    """Aggiunge lo storico del bot ai file mensili."""
    os.makedirs(folder, exist_ok=True)
    months = {}
    for bp_id, series in history.items():
        if ":" in bp_id:   # vecchio formato dello storico
            continue
        for d, cents in series.items():
            months.setdefault(d[:7], {}).setdefault(bp_id, {})[d] = cents
    for month, fresh in months.items():
        path = os.path.join(folder, f"prezzi-{month}.csv")
        table = read_month(path) if os.path.exists(path) else {}
        for bp_id, vals in fresh.items():
            row = table.setdefault(bp_id, [None, {}])
            # una carta tolta dall'indice conserva la descrizione che aveva
            row[0] = names.get(bp_id) or row[0] or [bp_id] + [""] * (len(INFO) - 1)
            row[1].update(vals)
        days = sorted({d for _, vals in table.values() for d in vals})
        rows = sorted(table.values(), key=lambda r: (r[0][1:], r[0][0]))
        _write(path, INFO + days, [i + [_euro(v.get(d)) for d in days] for i, v in rows])


def read_series(first, folder=FOLDER):
    """{id carta: {giorno: centesimi}} dal giorno `first` in poi."""
    series = {}
    for path in glob.glob(os.path.join(folder, "prezzi-*.csv")):
        if os.path.basename(path)[7:14] < first[:7]:
            continue
        for bp_id, (_, vals) in read_month(path).items():
            series.setdefault(bp_id, {}).update({d: c for d, c in vals.items() if d >= first})
    return series


def _around(series, today, newest, oldest):
    """Mediana di qualche giorno: un solo giorno strano non sembra un trend."""
    days = ((today - timedelta(days=i)).isoformat() for i in range(newest, oldest + 1))
    vals = [series[d] for d in days if d in series]
    return statistics.median_low(vals) if len(vals) >= 2 else None


def changes(series, today):
    """(prezzo di adesso, {periodo: prezzo di allora})."""
    current = _around(series, today, 0, 2)
    then = {}
    for p in PERIODS:
        old = _around(series, today, p - 1, p + 1) if current else None
        if old and 1 / MAX_RATIO <= current / old <= MAX_RATIO:
            then[p] = old
    return current, then


def write_trends(series, names, today, min_eur, folder=FOLDER):
    header = INFO + ["prezzo ora"]
    for p in PERIODS:
        header += [f"prezzo {p} giorni fa", f"variazione % {p} giorni"]
    out = []
    for bp_id, s in series.items():
        current, then = changes(s, today)
        if bp_id not in names or not then or max(current, *then.values()) < min_eur * 100:
            continue
        pct = {p: round((current / old - 1) * 100) for p, old in then.items()}
        row = names[bp_id] + [_euro(current)]
        for p in PERIODS:
            row += [_euro(then.get(p)), pct.get(p, "")]
        out.append((-pct.get(7, -1000), names[bp_id][1:], row))
    out.sort(key=lambda x: x[:2])
    _write(os.path.join(folder, "tendenze.csv"), header, [row for _, _, row in out])
    return len(out)


def main():
    history, names = load_json(HISTORY_FILE, None), card_names()
    if not history or not names:
        sys.exit("Storico o indice carte mancante: registro non aggiornato.")
    update(history, names)
    today = now().date()
    series = read_series((today - timedelta(days=max(PERIODS) + 5)).isoformat())
    min_eur = (load_json(CONFIG_FILE, {}).get("daily_summary") or {}).get("min_reference_eur", 5)
    n = write_trends(series, names, today, min_eur)
    print(f"Registro prezzi: {len(series)} carte, tendenze per {n} carte da almeno {min_eur} €.")


if __name__ == "__main__":
    main()
