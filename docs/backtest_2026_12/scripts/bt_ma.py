import sys, io, json
from contextlib import redirect_stdout
from multiprocessing import Pool
sys.path.insert(0, '/private/tmp/claude-501/s/462258085611/scratchpad')
import pandas as pd
import bt_variants as b
from bt_engine2 import simulate
VAR = ['M0', 'M1', 'M2']
def make(v):
    a = b.make_analyzer('V0_baseline')   # stessi parametri di produzione
    if v == 'M1':
        a.ema20_period = 10; a.sma200_period = 100
    if v == 'M2':
        a.ema20_period = 30; a.sma50_period = 100
    return a
def run(item):
    t, recs = item
    recs = sorted(recs)
    idx = pd.to_datetime([r[0] for r in recs])
    hi = pd.Series([r[1] for r in recs], index=idx)
    lo = pd.Series([r[2] for r in recs], index=idx)
    cl = pd.Series([r[3] for r in recs], index=idx)
    dates = [d for d in idx if b.START <= d <= b.END]
    out = {}
    if len(dates) < 30:
        return t, out
    for v in VAR:
        with redirect_stdout(io.StringIO()):
            out[v] = simulate(make(v), cl, hi, lo, idx, dates, require_macd=True,
                              exit_model='clean', exit_variant='V0')
    return t, out
if __name__ == '__main__':
    data = b.load()
    items = [(t, r) for t, r in data.items() if len(r) > 300]
    res = {}
    with Pool(4) as p:
        for t, out in p.imap_unordered(run, items):
            res[t] = out
    summary = {}
    for v in VAR:
        allt = []
        for t, out in res.items():
            for tr in out.get(v, []):
                tr = dict(tr); tr['ticker'] = t; allt.append(tr)
        summary[v] = {'IN': b.metrics(allt, b.START, b.SPLIT), 'OUT': b.metrics(allt, b.SPLIT, b.OUT_END)}
        json.dump(allt, open(f'/private/tmp/claude-501/s/462258085611/scratchpad/ma_trades_{v}.json', 'w'), default=str)
    json.dump(summary, open('/private/tmp/claude-501/s/462258085611/scratchpad/ma_summary.json', 'w'), indent=2, default=str)
    for v in VAR:
        for per in ['IN', 'OUT']:
            print(v, per, summary[v][per], flush=True)
    print('WROTE', flush=True)
