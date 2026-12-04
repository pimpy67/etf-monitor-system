"""Estratto da backtest_l1.py (git 6e2e4c9^): solo simulate() e apply_costs_and_tax()."""
import io
from contextlib import redirect_stdout
import pandas as pd
CONDITION_KEYS = ['allineamento_ok', 'persistenza_ok', 'rsi_ok', 'distance_ok',
                  'adx_ok', 'macd_ok', 'space_residuo_ok']
DIRECTA_FEE_BUY = 5.0
DIRECTA_FEE_SELL = 5.0
TAX_RATE = 0.26

def simulate(analyzer, close_full, high_full, low_full, hist_index, test_dates, require_macd=False,
             precomputed_full=None, macd_skip_mask=None, volume_ok_mask=None, exit_model='clean', exit_variant='V0'):
    """Ingresso via suggest_level() (7/7 o 6/7). Uscita: SOLO SL o TP, ricalcolati e
    controllati una volta al giorno sul Close (come il monitor reale). Nessuna regola B/C/E/F.

    require_macd=True (2026-08-05, test "smart 6/7"): oltre a buy_count>=min_buy_count,
    richiede che macd_ok sia SEMPRE tra le condizioni vere — la condizione che puo'
    mancare deve essere un'altra. Test per verificare se rendere il MACD obbligatorio
    anche sotto 7/7 migliora la qualita' dei trade (ipotesi emersa dalla segmentazione
    win-rate per condizione mancante, vedi CLAUDE.md).

    precomputed_full (2026-08-07, per optimize_hyperparameters.py): dict opzionale con le
    serie EMA10/EMA20/SMA50/SMA200/RSI/ADX/MACD/ATR gia' calcolate UNA VOLTA sull'intero
    storico (chiavi: 'ema10','ema20','sma50','sma200','rsi','adx','macd','atr'). Se fornito,
    simulate() taglia la fetta giornaliera da queste serie invece di far ricalcolare tutto
    da zero a suggest_level() a ogni giorno (era il costo O(n^2) dominante per ticker — vedi
    CLAUDE.md). Nessuna logica duplicata: e' lo stesso suggest_level(), solo alimentato con
    indicatori pre-tagliati invece che ricalcolati — i valori risultanti sono identici
    (indicatori causali, stesso valore sia a finestra crescente sia a serie intera tagliata).

    macd_skip_mask (2026-08-07, per optimize_hyperparameters.py): Series booleana allineata
    a hist_index, True dove macd_ok e' vero quel giorno. Usata SOLO se require_macd=True: in
    quel caso macd_ok e' una condizione obbligatoria (vedi sopra), quindi nei giorni in cui e'
    falsa l'ingresso e' impossibile a prescindere dalle altre 6 — si salta la chiamata a
    suggest_level() invece di scartarne il risultato dopo (stesso esito, meno lavoro). E' uno
    skip certo (non un'euristica): se require_macd=False il parametro viene ignorato, perche'
    in quel caso macd_ok puo' essere la condizione mancante e saltare sarebbe scorretto.

    volume_ok_mask (2026-08-24, per il test RVOL dei "4 pilastri"): Series booleana
    allineata a hist_index, True dove il volume del giorno soddisfa una soglia di
    espansione (es. volume/media_20gg >= 1.2) — un gate VERO sull'ingresso (non uno
    skip-di-performance come macd_skip_mask sopra): se presente e False oggi, l'ingresso
    e' bloccato indipendentemente dalle 7 condizioni di suggest_level(), perche' il
    volume non e' una delle condizioni native — e' un filtro aggiuntivo esterno testato
    per vedere se migliora la qualita' dei trade. None (default) = nessun filtro,
    comportamento identico a prima per tutti i chiamanti esistenti."""
    holding = False
    entry_price = None
    entry_date = None
    entry_buy_count = None
    entry_missing = None
    entry_features = None
    prev_sl = None  # stop ratchettato (come monitor.py: previous_sl)
    tp_stop_max = None  # floor ratchet Directa, persistito tra i giorni (solo exit_model='directa')
    trades = []

    quiet = io.StringIO()
    with redirect_stdout(quiet):  # silenzia i print [L1-CHECK] della libreria — una volta sola,
                                   # non a ogni giorno del loop
        for d in test_dates:
            pos = hist_index.get_loc(d)
            close_slice = close_full.iloc[:pos + 1]
            high_slice = high_full.iloc[:pos + 1] if high_full is not None else None
            low_slice = low_full.iloc[:pos + 1] if low_full is not None else None
            close_today = float(close_slice.iloc[-1])

            if not holding:
                if require_macd and macd_skip_mask is not None and not bool(macd_skip_mask.iloc[pos]):
                    continue  # macd_ok obbligatorio e falso oggi: ingresso impossibile, skip certo
                if volume_ok_mask is not None and not bool(volume_ok_mask.iloc[pos]):
                    continue  # filtro RVOL: volume insufficiente oggi, ingresso bloccato
                precomputed_today = None
                if precomputed_full is not None:
                    precomputed_today = {
                        k: v.iloc[:pos + 1] for k, v in precomputed_full.items() if k != 'macd_histogram'
                    }
                    precomputed_today['macd'] = {'histogram': precomputed_full['macd_histogram'].iloc[:pos + 1]}
                result = analyzer.suggest_level(close_slice, current_level=3,
                                                 high=high_slice, low=low_slice,
                                                 precomputed=precomputed_today)
                if result.get('suggested_level') == 1:
                    c = result.get('conditions', {})
                    if require_macd and not c.get('macd_ok', False):
                        continue  # smart 6/7: la condizione mancante non puo' essere il MACD
                    holding = True
                    prev_sl = None
                    entry_price = close_today
                    entry_date = d.date().isoformat()
                    entry_buy_count = result.get('buy_count')
                    entry_missing = [k for k in CONDITION_KEYS if not c.get(k, True)]
                    # Feature extraction (2026-08-05): valori numerici assoluti all'ingresso,
                    # gia' calcolati da suggest_level() e presenti in 'conditions' — nessuna
                    # modifica al motore reale, solo cattura di dati gia' esistenti per poter
                    # confrontare dopo le "impronte digitali" di trade vincenti vs perdenti.
                    sma200_v = c.get('sma200_current')
                    entry_features = {
                        'adx':            c.get('adx'),
                        'rsi':            c.get('rsi'),
                        'ema20_slope':    c.get('ema20_slope'),
                        'dist_ema20':     c.get('dist_ema20'),
                        'dist_sma200':    round(100 * (close_today - sma200_v) / sma200_v, 2)
                                          if sma200_v else None,
                        'atr_normalized': c.get('atr_normalized'),
                    }
                    continue
            else:
                # Stesse funzioni e stessa logica di monitor.py::_update_portfolio_l1_suggerito()
                # dopo il fix 2026-08-05: SL = calculate_sl_suggerito_l1, TP = calculate_stop_gain_dynamic
                # (unica funzione TP usata in produzione — calculate_sg_suggerito_l1 non e' piu'
                # collegata a nessuna decisione reale). Check una volta al giorno sul Close, come
                # fa il monitor (non intraday su High/Low: il sistema valuta una volta al giorno).
                ema20_series = analyzer._ema(close_slice, 20).tail(10)
                ema20_today = float(ema20_series.iloc[-1])

                exit_price = None
                exit_reason = None
                exit_detail = None

                if exit_model == 'directa':
                    # Modello di uscita fedele a Directa (item 15): un solo ordine attivo,
                    # lo Stop effettivo = max(SL ufficiale, ratchet di avvicinamento al TP),
                    # ratchettato tra i giorni. Vedi directa_exit.py.
                    atr_pct = None
                    if high_slice is not None and low_slice is not None and len(close_slice) >= 14:
                        an = analyzer._calculate_atr_normalized(high_slice, low_slice, close_slice)
                        if an is not None:
                            atr_pct = round(an * 100, 2)
                    step = directa_stop_today(
                        analyzer, entry_price, close_today, 'L1',
                        ema20_today=ema20_today, ema20_series=ema20_series,
                        prev_tp_stop_max=tp_stop_max,
                        sl_initial_pct=analyzer.p.get('sl_initial_pct'),
                        atr_pct=atr_pct,
                    )
                    if step['tp_proximity_stop_max'] is not None:
                        tp_stop_max = step['tp_proximity_stop_max']
                    if step['hit']:
                        exit_price = close_today
                        exit_detail = step['exit_reason']
                        # Mantiene exit_reason in {SL,TP} per non rompere aggregate() e le
                        # FASI 2 (analyze_missing_conditions/analyze_entry_features), che
                        # bucketano su 'TP'/'SL'. Il dettaglio reale resta in exit_detail.
                        exit_reason = 'TP' if close_today > entry_price else 'SL'
                else:
                    if exit_variant == 'V0':
                        sl_data = analyzer.calculate_sl_suggerito_l1(entry_price, close_today, ema20_today,
                                                                     previous_sl=prev_sl)
                        sl = sl_data.get('sl_suggerito')
                    else:
                        sl = variant_sl(exit_variant, analyzer, entry_price, close_today, ema20_today,
                                        prev_sl, high_slice, low_slice, close_slice)
                    if sl is not None:
                        prev_sl = sl

                    sg_data = analyzer.calculate_stop_gain_dynamic(entry_price, close_today, ema20_series, analyzer.p)
                    tp = entry_price * (1 + sg_data.get('target_pct', 0.0))

                    sl_hit = sl is not None and close_today <= sl
                    tp_hit = bool(sg_data.get('trigger'))
                    if sl_hit:
                        exit_price = close_today
                        exit_reason = 'SL'
                    elif tp_hit:
                        exit_price = close_today
                        exit_reason = 'TP'

                if exit_reason:
                    gross_pct = round((exit_price / entry_price - 1) * 100, 3)
                    trades.append({
                        'entry_date': entry_date, 'entry_price': entry_price,
                        'exit_date': d.date().isoformat(), 'exit_price': exit_price,
                        'status': 'closed', 'gross_pct_gain': gross_pct,
                        'exit_reason': exit_reason, 'exit_detail': exit_detail,
                        'entry_buy_count': entry_buy_count, 'entry_missing': entry_missing,
                        'entry_features': entry_features,
                    })
                    holding = False
                    entry_price = None
                    entry_date = None
                    tp_stop_max = None
                    prev_sl = None

    if holding:
        last_price = float(close_full.iloc[-1])
        gross_pct = round((last_price / entry_price - 1) * 100, 3)
        trades.append({
            'entry_date': entry_date, 'entry_price': entry_price,
            'exit_date': None, 'exit_price': last_price,
            'status': 'open', 'gross_pct_gain': gross_pct,
            'exit_reason': None, 'exit_detail': None,
            'entry_buy_count': entry_buy_count, 'entry_missing': entry_missing,
            'entry_features': entry_features,
        })

    return trades



def _atr14(high, low, close):
    pc = close.shift(1)
    tr = pd.concat([high - low, (high - pc).abs(), (low - pc).abs()], axis=1).max(axis=1)
    return float(tr.rolling(14).mean().iloc[-1])


def variant_sl(name, analyzer, entry, close_today, ema20_today, prev_sl, high, low, close):
    """Varianti di uscita (solo lo stop). V0 e' gestita fuori (calculate_sl_suggerito_l1).
    U1: sotto +2% come baseline; da +2% trailing = close - 2.2*ATR14, mai sotto prev_sl.
    U2: sotto +6% lo stop resta EMA20 - buffer (il trailing stretto parte solo da +6%);
        da +6% come baseline (EMA20 - 1%), mai sotto prev_sl."""
    profit = (close_today - entry) / entry
    buffer = analyzer.p.get('sl_buffer_wide', 0.020)
    def ratchet(x):
        return x if prev_sl is None else max(prev_sl, x)
    if name == 'U1':
        if profit < 0.02:
            return analyzer.calculate_sl_suggerito_l1(entry, close_today, ema20_today, previous_sl=prev_sl)['sl_suggerito']
        atr = _atr14(high, low, close)
        return ratchet(close_today - 2.2 * atr)
    if name == 'U2':
        if profit < 0.06:
            if profit < 0.02:
                return analyzer.calculate_sl_suggerito_l1(entry, close_today, ema20_today, previous_sl=prev_sl)['sl_suggerito']
            return ratchet(ema20_today * (1 - buffer))
        return analyzer.calculate_sl_suggerito_l1(entry, close_today, ema20_today, previous_sl=prev_sl)['sl_suggerito']
    raise ValueError(name)


def apply_costs_and_tax(trade, position_size):
    """Calcola rendimento netto: costi Directa fissi + tassazione 26% sulle plusvalenze."""
    entry_price = trade['entry_price']
    exit_price = trade['exit_price']
    gross_gain_eur = position_size * (exit_price / entry_price - 1)
    fees = DIRECTA_FEE_BUY + (DIRECTA_FEE_SELL if trade['status'] == 'closed' else 0)
    gain_after_fees = gross_gain_eur - fees
    tax = TAX_RATE * gain_after_fees if gain_after_fees > 0 else 0.0
    net_gain_eur = gain_after_fees - tax
    trade['net_gain_eur'] = round(net_gain_eur, 2)
    trade['net_pct_gain'] = round(100 * net_gain_eur / position_size, 3)
    trade['fees_eur'] = round(fees, 2)
    trade['tax_eur'] = round(tax, 2)
    return trade


