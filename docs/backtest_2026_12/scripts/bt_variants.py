"""Backtest IN/OUT — 4 varianti L1 su equity_sviluppati.
Scratch: non tocca produzione, YAML, né il repo (lettura sola di technical_analysis).
Motore: simulate() + apply_costs_and_tax() recuperati da git 6e2e4c9^:backtest_l1.py
(copiati in bt_engine.py). Uscita reale: calculate_sl_suggerito_l1 + calculate_stop_gain_dynamic.
"""
import sys, csv, copy, json, io, collections
from contextlib import redirect_stdout
from multiprocessing import Pool
import numpy as np
import pandas as pd

REPO = '/Users/user/Documents/CODICE/PERSONALI/etf-monitor-system'
SP = '/private/tmp/claude-501/s/462258085611/scratchpad'
sys.path.insert(0, REPO)
sys.path.insert(0, SP)
from technical_analysis import ETFTechnicalAnalyzer
from bt_engine import simulate, apply_costs_and_tax

FAM = 'equity_sviluppati'
SIZE = 10000.0
START = pd.Timestamp('2023-08-05')
SPLIT = pd.Timestamp('2025-08-05')
END = pd.Timestamp('2026-08-07')
IN_END = SPLIT
OUT_END = pd.Timestamp('2026-08-07')

# ── varianti ──────────────────────────────────────────────────────────────
def _make_space_override(analyzer, breakout):
    """Restituisce una funzione che sostituisce l'istanza l1_check_space_residuo_minimo.
    breakout=False: solo resistenza con iloc[-31:-1] (candela odierna esclusa).
    breakout=True : come sopra + bypass se Close > max(High[-31:-1]) e ADX > 20."""
    orig = analyzer.l1_check_space_residuo_minimo
    def check(current_price, high_series, low_series, atr_14, volume, volume_20ma):
        if current_price <= 0:
            return {'valid': False, 'method': 'none', 'space_pct': 0.0, 'threshold': 0.0}
        cfg = analyzer.p.get('l1_space_residuo', {})
        minr = cfg.get('min_reward_pct', 0.03)
        atr_mult = cfg.get('atr_multiplier', 1.8)
        hs = high_series
        res_window = hs.iloc[-31:-1] if len(hs) >= 31 else hs.iloc[:-1]
        res_high = float(res_window.max()) if len(res_window) else float(current_price)
        dist_res = (res_high - current_price) / current_price if res_high > 0 else 0.0
        dist_atr = (atr_14 * atr_mult) / current_price if atr_14 and atr_14 > 0 else 0.0
        best = max(dist_res, dist_atr)
        if breakout and res_high > 0 and current_price > res_high:
            cl = getattr(analyzer, '_last_close', None)
            if cl is not None and len(cl) >= 30 and len(low_series) == len(hs):
                adx_s = analyzer._adx(hs, low_series, cl)
                adx_last = float(adx_s.iloc[-1]) if len(adx_s) and pd.notna(adx_s.iloc[-1]) else 0.0
                if adx_last > 20:
                    return {'valid': True, 'method': 'breakout', 'space_pct': best, 'threshold': minr}
        if best >= minr:
            return {'valid': True, 'method': 'resistance' if dist_res >= dist_atr else 'atr',
                    'space_pct': best, 'threshold': minr}
        return {'valid': False, 'method': 'none', 'space_pct': best, 'threshold': minr}
    return check

def make_analyzer(variant):
    a = ETFTechnicalAnalyzer(famiglia=FAM)
    a.p = copy.deepcopy(a.p)
    if variant == 'V1_sma200_12':
        a.p['mm200_distance_max'] = 12.0
    if variant == 'V3_res_breakout':
        a.l1_check_space_residuo_minimo = _make_space_override(a, breakout=True)
    if variant == 'V4_space_1_5':
        a.p.setdefault('l1_space_residuo', {})['min_reward_pct'] = 0.015
    if variant == 'V3_res_breakout' or variant == 'V0_baseline':
        pass
    # tiene in memoria la chiusura passata a suggest_level (serve all'ADX del breakout)
    orig_sl = a.suggest_level
    def wrapped(prices, *args, **kwargs):
        a._last_close = prices
        return orig_sl(prices, *args, **kwargs)
    a.suggest_level = wrapped
    return a

VARIANTS = ['V0_baseline', 'V1_sma200_12', 'V3_res_breakout', 'V4_space_1_5']

# ── dati ──────────────────────────────────────────────────────────────────
def load():
    data = collections.defaultdict(list)
    for t, dt, h, l, c in csv.reader(open(f'{SP}/eq_frozen.csv')):
        if not c:
            continue
        data[t].append((dt, float(h or c), float(l or c), float(c)))
    return data

def run_ticker(args):
    t, recs = args
    recs.sort()
    idx = pd.to_datetime([r[0] for r in recs])
    hi = pd.Series([r[1] for r in recs], index=idx)
    lo = pd.Series([r[2] for r in recs], index=idx)
    cl = pd.Series([r[3] for r in recs], index=idx)
    test_dates = [d for d in idx if START <= d <= END]
    out = {}
    if len(test_dates) < 30:
        return t, out
    for v in VARIANTS:
        a = make_analyzer(v)
        with redirect_stdout(io.StringIO()):
            trades = simulate(a, cl, hi, lo, idx, test_dates, require_macd=True,
                              exit_model='clean')
        out[v] = trades
    return t, out

# ── metriche ──────────────────────────────────────────────────────────────
def metrics(trades, lo_date, hi_date):
    closed = [dict(tr) for tr in trades if tr['status'] == 'closed'
              and tr['entry_date'] and lo_date <= pd.Timestamp(tr['entry_date']) < hi_date]
    for tr in closed:
        apply_costs_and_tax(tr, SIZE)
    n = len(closed)
    if n == 0:
        return {'N': 0}
    nets = np.array([tr['net_gain_eur'] for tr in closed])
    pct = np.array([tr['net_pct_gain'] for tr in closed])
    gains = nets[nets > 0].sum(); losses = -nets[nets < 0].sum()
    pf = gains / losses if losses > 0 else float('inf')
    # max drawdown sulla curva cumulata degli esiti (ordinata per data di uscita)
    ordered = sorted(closed, key=lambda tr: tr['exit_date'])
    cum = np.cumsum([tr['net_gain_eur'] for tr in ordered])
    peak = np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]
    mdd = float(np.max(peak - cum)) if len(cum) else 0.0
    sl_rate = sum(1 for tr in closed if tr['exit_reason'] == 'SL') / n
    return {
        'N': n,
        'WR_%': round(100 * (nets > 0).mean(), 1),
        'PF': round(pf, 2) if pf != float('inf') else 'inf',
        'avg_net_%': round(float(pct.mean()), 2),
        'tot_net_EUR': round(float(nets.sum()), 0),
        'MaxDD_EUR': round(mdd, 0),
        'SL_rate_%': round(100 * sl_rate, 1),
        'open_at_end': sum(1 for tr in trades if tr['status'] == 'open'),
    }

if __name__ == '__main__':
    data = load()
    items = [(t, recs) for t, recs in data.items() if len(recs) > 300]
    print('tickers', len(items), flush=True)
    results = {}
    with Pool(4) as pool:
        for i, (t, out) in enumerate(pool.imap_unordered(run_ticker, items), 1):
            results[t] = out
            print('done', i, t, flush=True)
    # raccolta
    summary = {}
    for v in VARIANTS:
        allt = []
        for t, out in results.items():
            for tr in out.get(v, []):
                tr = dict(tr); tr['ticker'] = t; allt.append(tr)
        summary[v] = {
            'IN': metrics(allt, START, IN_END),
            'OUT': metrics(allt, SPLIT, OUT_END),
        }
    json.dump(summary, open(f'{SP}/bt_summary.json', 'w'), indent=2, default=str)
    for v in VARIANTS:
        for per in ['IN', 'OUT']:
            print(v, per, summary[v][per], flush=True)
    print('WROTE', flush=True)
