"""Test multi-finestra: M0 (20/50/200) vs M2 (EMA30 / SMA50->100 / SMA200) per anno.

Una simulazione per ticker e per variante sull'intero periodo disponibile; i trade
vengono poi assegnati all'anno della data di ingresso (metrics(), come in bt_variants.py).
Dati: frozen_all.csv (export di etf_price_history_frozen, batch 2026-08-07, dal 2022-02-15).
Mappa ticker->famiglia: ticker_family.csv (detect_family su etf_monitoraggio.xlsx).

Uso (dalla cartella scripts/, con il repo in PYTHONPATH tramite bt_variants):
    python3 run_multiwindow.py <frozen_all.csv> <ticker_family.csv> <output_dir>

Nota: i trade in apertura a fine finestra non sono conteggiati (come in metrics()).
"""
import sys, io, json, csv, collections, time
from contextlib import redirect_stdout
from multiprocessing import Pool
import pandas as pd

FRAMEWORK_SCRIPTS = __file__.rsplit('/', 1)[0]
sys.path.insert(0, FRAMEWORK_SCRIPTS)
import bt_variants as b
from bt_engine2 import simulate

FAMILIES = ['equity_sviluppati', 'settoriali_growth', 'settoriali_difensivi', 'mercati_emergenti']
WINDOWS = {
    '2022': ('2022-01-01', '2022-12-31'),
    '2023': ('2023-01-01', '2023-12-31'),
    '2024': ('2024-01-01', '2024-12-31'),
    '2025-2026': ('2025-01-01', '2026-08-07'),
}
VARIANTS = ['M0', 'M2']


def make(v, fam):
    b.FAM = fam
    a = b.make_analyzer('V0_baseline')          # parametri di produzione
    if v == 'M2':
        a.ema20_period = 30
        a.sma50_period = 100                    # SMA200 invariata
    return a


def run(item):
    t, fam, recs = item
    recs = sorted(recs)
    idx = pd.to_datetime([r[0] for r in recs])
    hi = pd.Series([r[1] for r in recs], index=idx)
    lo = pd.Series([r[2] for r in recs], index=idx)
    cl = pd.Series([r[3] for r in recs], index=idx)
    start = pd.Timestamp('2022-03-01')          # dopo i primi giorni di storico
    end = pd.Timestamp('2026-08-07')
    dates = [d for d in idx if start <= d <= end]
    out = {}
    if len(dates) < 30:
        return t, out
    for v in VARIANTS:
        with redirect_stdout(io.StringIO()):
            out[v] = simulate(make(v, fam), cl, hi, lo, idx, dates, require_macd=True,
                              exit_model='clean', exit_variant='V0')
    return t, out


def load_data(frozen_csv, family_csv):
    fam_map = {}
    with open(family_csv) as f:
        r = csv.reader(f); next(r)
        for t, fam in r:
            fam_map[t] = fam
    data = collections.defaultdict(list)
    with open(frozen_csv) as f:
        for t, dt, h, l, c in csv.reader(f):
            if not c:
                continue
            data[t].append((dt, float(h or c), float(l or c), float(c)))
    return data, fam_map


if __name__ == '__main__':
    frozen_csv, family_csv, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    data, fam_map = load_data(frozen_csv, family_csv)
    results = {}
    t0 = time.time()
    for fam in FAMILIES:
        tickers = [t for t, f in fam_map.items() if f == fam and len(data.get(t, [])) > 300]
        items = [(t, fam, data[t]) for t in tickers]
        trades = {v: [] for v in VARIANTS}
        with Pool(4) as p:
            for t, out in p.imap_unordered(run, items):
                for v, tr_list in out.items():
                    for tr in tr_list:
                        tr = dict(tr); tr['ticker'] = t; trades[v].append(tr)
        results[fam] = {}
        for v in VARIANTS:
            results[fam][v] = {}
            for win, (lo_s, hi_s) in WINDOWS.items():
                lo_d, hi_d = pd.Timestamp(lo_s), pd.Timestamp(hi_s) + pd.Timedelta(days=1)
                results[fam][v][win] = b.metrics(trades[v], lo_d, hi_d)
        print(f'{fam}: {len(tickers)} ticker, {time.time()-t0:.0f}s', flush=True)
        with open(f'{out_dir}/multiwindow_results.json', 'w') as f:
            json.dump(results, f, indent=2, default=str)
    print('WROTE', flush=True)
