"""
app.py - Web server dashboard ETF
===================================
Serve la dashboard HTML e le API JSON.
Auto-recovery: lancia il monitoraggio se non ha girato oggi.
"""

from flask import Flask, send_file, send_from_directory, jsonify, request
import os
import json
import threading
from datetime import datetime

from database import PriceDatabase
import monitor_lock
from pdf_generator import generate_parameters_pdf
from pdf_generator_complete import generate_complete_pdf
from technical_analysis import ETFTechnicalAnalyzer
from order_pricing import compute_order_prices

app = Flask(__name__)
db  = PriceDatabase()


@app.route('/')
def index():
    # No-cache: dashboard.html cambia a ogni deploy — senza questo header il
    # browser può tenersi in cache una versione vecchia della pagina/JS anche
    # dopo un deploy riuscito, mostrando dati o logica superati (visto in
    # produzione il 2026-08-10: un utente vedeva ancora il vecchio testo
    # "Bull Market — Prezzo sopra SMA200" ore dopo che il fix era live).
    response = send_file('dashboard.html')
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

@app.route('/portfolio')
def portfolio():
    return send_file('templates/portfolio.html')

@app.route('/pac')
def pac_page():
    return send_file('templates/pac.html')

@app.route('/riconciliazione')
def riconciliazione_page():
    return send_file('templates/riconciliazione.html')

@app.route('/data/<path:filename>')
def serve_data(filename):
    return send_from_directory('data', filename)


def _get_dashboard_data():
    try:
        with open('data/dashboard_data.json', 'r') as f:
            return json.load(f)
    except Exception:
        return None


def _should_run_today():
    now          = datetime.now()
    monitor_hour = int(os.environ.get('MONITOR_HOUR', 18))

    # Controlla se oggi è un giorno previsto da MONITOR_DAYS (default lun-ven)
    monitor_days_str = os.environ.get('MONITOR_DAYS', '1-5')
    today_isoweekday = now.isoweekday()  # 1=lun, 7=dom
    try:
        if '-' in monitor_days_str:
            start, end = monitor_days_str.split('-')
            is_work_day = int(start) <= today_isoweekday <= int(end)
        else:
            is_work_day = today_isoweekday in [int(d) for d in monitor_days_str.split(',')]
    except Exception:
        is_work_day = today_isoweekday <= 5
    if not is_work_day:
        return False

    try:
        data         = _get_dashboard_data()
        if not data:
            return True
        total = data.get('summary', {}).get('total_etfs', 0)
        if total == 0:
            return True
        last_update = data.get('last_update')
        if not last_update:
            return True
        last_dt = datetime.fromisoformat(last_update.replace('Z', '').split('+')[0])
        return last_dt.date() < now.date() and now.hour >= monitor_hour
    except Exception:
        return True


def _trigger_auto_monitor():
    if not monitor_lock.try_acquire():
        return False

    def run():
        try:
            print(f"\nAUTO-RECOVERY: Avvio — {datetime.now()}")
            from monitor import ETFMonitor
            ETFMonitor().run(send_daily_report=True)
            print(f"AUTO-RECOVERY: Completato — {datetime.now()}")
        except Exception as e:
            print(f"AUTO-RECOVERY: Errore — {e}")
        finally:
            monitor_lock.release()

    threading.Thread(target=run, daemon=True).start()
    return True


@app.route('/api/status')
def status():
    data     = _get_dashboard_data()
    db_stats = db.get_stats()

    auto_triggered = False
    if _should_run_today() and not monitor_lock.is_running():
        auto_triggered = _trigger_auto_monitor()

    return jsonify({
        'status':                  'ok',
        'last_update':             data.get('last_update') if data else None,
        'total_etfs':              data.get('summary', {}).get('total_etfs', 0) if data else 0,
        'database':                db_stats,
        'monitor_running':         monitor_lock.is_running(),
        'auto_recovery_triggered': auto_triggered,
    })


@app.route('/api/etfs')
def get_etfs():
    try:
        with open('data/dashboard_data.json', 'r') as f:
            return jsonify(json.load(f))
    except Exception:
        return jsonify({'error': 'Data not available'}), 404


@app.route('/api/etf-detail')
def etf_detail():
    """Dettaglio completo di un ETF (per modal dashboard)."""
    ticker = request.args.get('ticker', '')
    isin   = request.args.get('isin', '')

    try:
        data = _get_dashboard_data()
        if not data:
            return jsonify({'error': 'Dashboard data non disponibile'}), 404

        # Cerca nelle liste di tutti i livelli — il livello è la CHIAVE del dict
        # 'levels', non un campo dentro l'oggetto ETF (vedi CLAUDE.md), quindi va
        # catturato qui: prima andava perso, la modal mostrava "Livello: L—".
        etf_info  = None
        etf_level = None
        for level_key, level_list in data.get('levels', {}).items():
            for etf in level_list:
                if (ticker and etf.get('ticker') == ticker) or \
                   (isin and etf.get('isin') == isin):
                    etf_info  = etf
                    etf_level = level_key
                    break
            if etf_info:
                break

        if not etf_info:
            return jsonify({'error': 'ETF non trovato'}), 404

        # Recupera storico prezzi dal DB con indicatori per il grafico
        import math as _math

        # L'ISIN vale solo se è un vero codice a 12 caratteri — l'Excel usa '—' come
        # placeholder per gli ETF a leva senza ISIN, che altrimenti finirebbe come
        # identificatore e non matcherebbe nessuna riga (grafico vuoto per gli ETF leva).
        _isin = etf_info.get('isin') or isin or ''
        if len(_isin) != 12:
            _isin = ''
        identifier = _isin or ticker
        df = db.get_close_by_isin(identifier, days=2000)

        price_hist = []
        if not df.empty:
            df = df.reset_index()
            df.columns = ['date', 'close']
            df = df.sort_values('date').reset_index(drop=True)
        elif ticker or _isin:
            df_old = db.get_ohlcv(_isin or ticker, days=2000)
            if not df_old.empty:
                df = df_old[['date', 'close']].copy()
                df = df.sort_values('date').reset_index(drop=True)

        if not df.empty and 'close' in df.columns:
            prices = df['close'].astype(float)
            df['ema20']  = prices.ewm(span=20, adjust=False).mean()
            df['sma50']  = prices.rolling(window=50, min_periods=1).mean()
            df['sma200'] = prices.rolling(window=200, min_periods=1).mean()
            df['pct_1d'] = prices.pct_change(periods=1) * 100
            df['pct_1w'] = prices.pct_change(periods=5) * 100
            delta  = prices.diff()
            gains  = delta.where(delta > 0, 0.0)
            losses = (-delta).where(delta < 0, 0.0)
            ag = gains.ewm(com=13, min_periods=14).mean()
            al = losses.ewm(com=13, min_periods=14).mean()
            rs = ag / al.replace(0, float('nan'))
            df['rsi14'] = 100 - (100 / (1 + rs))

            def _fmt(v, d=4):
                try:
                    f = float(v)
                    return None if _math.isnan(f) or _math.isinf(f) else round(f, d)
                except Exception:
                    return None

            # La modal ha i bottoni 30/120gg/1anno/Max che affettano questa serie
            # lato client (history.slice(-days)): va inviata l'intera serie
            # disponibile (con il backfill Golden Dataset ~4,5 anni) per il tasto Max.
            for _, row in df.tail(1600).iterrows():
                price_hist.append({
                    'date':  str(row['date'].date()) if hasattr(row['date'], 'date') else str(row['date'])[:10],
                    'close': _fmt(row['close']),
                    'ema20': _fmt(row['ema20']),
                    'sma50': _fmt(row['sma50']),
                    'sma200': _fmt(row['sma200']),
                    'pct_1d': _fmt(row['pct_1d'], 2),
                    'pct_1w': _fmt(row['pct_1w'], 2),
                    'rsi14': _fmt(row['rsi14'], 1),
                })

        # Price date: data reale dell'ultimo prezzo disponibile
        price_date = price_hist[-1]['date'] if price_hist else None

        # L1 conditions con valori reali e soglie per tipo ETF
        cond     = etf_info.get('conditions', {})
        etf_type = etf_info.get('etf_type', 'equity_developed')
        from technical_analysis import ETFTechnicalAnalyzer
        analyzer = ETFTechnicalAnalyzer(famiglia=etf_type)
        p = analyzer.p

        l1_conditions = {
            'allineamento_ok': bool(cond.get('allineamento_ok', False)),
            'persistenza_ok':  bool(cond.get('persistenza_ok', False)),
            'rsi_ok':          bool(cond.get('rsi_ok', False)),
            'distance_ok':     bool(cond.get('distance_ok', False)),
            'adx_ok':          bool(cond.get('adx_ok', False)),
            'macd_ok':         bool(cond.get('macd_ok', False)),
            'space_residuo_ok': bool(cond.get('space_residuo_ok', False)),
            'values': {
                'price':            etf_info.get('price'),
                'price_date':       price_date,
                'ema20':            cond.get('ema20_current'),
                'sma50':            cond.get('sma50_current'),
                'sma200':           cond.get('sma200_current'),
                'rsi':              cond.get('rsi'),
                'adx':              cond.get('adx'),
                'dist_ema20':       cond.get('dist_ema20'),
                'days_above_ema20': cond.get('days_above_ema20'),
                'ema20_slope':      cond.get('ema20_slope'),
                'regime_ok':        cond.get('regime_ok'),
                'macd_histogram':   cond.get('macd_histogram'),
                'space_residuo_pct':       cond.get('space_residuo_pct'),
                'space_residuo_threshold': cond.get('space_residuo_threshold'),
                'dist_sma200_pct':  cond.get('dist_sma200_pct'),
                'dist_sma200_ok':   cond.get('dist_sma200_ok'),
            },
            'thresholds': {
                'rsi_min':        p['rsi_entry_low'],
                'rsi_max':        p['rsi_entry_high'],
                'max_dist_ema20': p['ema_dist_max'],
                'adx_threshold':  p['adx_entry'],
                'days_above_ema': p['days_above_ema'],
                'max_dist_sma200': cond.get('mm200_distance_max'),
            },
            'buy_count': etf_info.get('buy_count', 0),
        }

        return jsonify({
            **etf_info,
            'suggested_level': int(etf_level) if etf_level is not None else None,
            'ema10':          cond.get('ema10_current'),
            'price_history':  price_hist,
            'price_date':     price_date,
            'l1_conditions':  l1_conditions,
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/prices')
def get_prices():
    """Storico prezzi per ticker o ISIN."""
    ticker = request.args.get('ticker')
    isin   = request.args.get('isin')
    days   = int(request.args.get('days', 30))

    identifier = isin or ticker
    if not identifier:
        return jsonify(db.get_stats())

    df = db.get_close_by_isin(identifier, days)
    if df.empty:
        df_old = db.get_ohlcv(identifier, days)
        if not df_old.empty:
            return jsonify({'identifier': identifier,
                            'prices': [{'date': str(r['date']), 'close': float(r['close'])}
                                       for _, r in df_old.iterrows()],
                            'count': len(df_old)})
        return jsonify({'identifier': identifier, 'prices': [], 'count': 0})

    return jsonify({'identifier': identifier,
                    'prices': [{'date': str(d.date()), 'close': float(r['Close'])}
                               for d, r in df.iterrows()],
                    'count': len(df)})


def _compute_portfolio_sl_positions(isin_filter=None):
    """Calcola SL/TP correnti per le posizioni reali attive — logica estratta da
    /api/portfolio-sl (2026-09-05) per essere riusata anche da /api/action-summary
    senza duplicare query e formule. Ritorna None se il DB non è raggiungibile,
    solleva le eccezioni verso il chiamante (che decide come rispondere)."""
    conn = None
    try:
        conn = db.get_connection()
        if not conn:
            return None

        from psycopg2.extras import RealDictCursor
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if isin_filter:
                cur.execute("""
                    SELECT pe.isin, pe.entry_price, pe.entry_date, pe.fund_name,
                           pe.stop_loss_inserted, pe.stop_loss_suggested, pe.stop_loss_updated_at, pe.shares,
                           pe.sl_suggerito, pe.sg_suggerito, pe.broker, pe.tp_proximity_stop_max, pe.portfolio_type,
                           pe.stop_trigger_inserted, pe.stop_loss_l0_suggested
                    FROM etf_portfolio_entries pe
                    WHERE pe.status = 'active' AND pe.isin = %s
                    ORDER BY pe.entry_date DESC
                """, (isin_filter,))
            else:
                cur.execute("""
                    SELECT pe.isin, pe.entry_price, pe.entry_date, pe.fund_name,
                           pe.stop_loss_inserted, pe.stop_loss_suggested, pe.stop_loss_updated_at, pe.shares,
                           pe.sl_suggerito, pe.sg_suggerito, pe.broker, pe.tp_proximity_stop_max, pe.portfolio_type,
                           pe.stop_trigger_inserted, pe.stop_loss_l0_suggested
                    FROM etf_portfolio_entries pe
                    WHERE pe.status = 'active'
                    ORDER BY pe.entry_date DESC
                """)
            positions = cur.fetchall()

            # Per ogni posizione, leggi prezzo corrente
            result = []
            for pos in positions:
                isin = pos['isin']
                cur.execute("""
                    SELECT close, date, ticker FROM etf_price_history
                    WHERE isin = %s ORDER BY date DESC LIMIT 1
                """, (isin,))
                price_row = cur.fetchone()

                if price_row:
                    current_price = float(price_row['close'])
                    price_date = price_row['date']
                    ticker = price_row.get('ticker', isin)
                    pct_change = ((current_price - float(pos['entry_price'])) /
                                 float(pos['entry_price']) * 100) if pos['entry_price'] > 0 else 0

                    # Usa SL High Watermark L0 (2026-09-15) SOLO per posizioni L0, non per L1
                    entry_price = float(pos['entry_price'])
                    portfolio_type = pos.get('portfolio_type') or 'L1'
                    if portfolio_type == 'L0' and pos.get('stop_loss_l0_suggested'):
                        sl_suggerito = float(pos['stop_loss_l0_suggested'])
                    else:
                        sl_suggerito = float(pos['sl_suggerito']) if pos.get('sl_suggerito') else None
                    sg_suggerito = float(pos['sg_suggerito']) if pos.get('sg_suggerito') else None

                    # Fallback: calcola SL consigliato (logica a 2 fasi) solo se non ho SL suggerito
                    if not sl_suggerito:
                        if pct_change <= 0:
                            sl_suggerito = entry_price * 0.98
                        else:
                            sl_suggerito = max(entry_price * 0.98, current_price * 0.95)

                    broker = pos.get('broker') or 'Directa'
                    famiglia = ETFTechnicalAnalyzer.detect_family(pos['fund_name'] or '')
                    sl_initial_pct = ETFTechnicalAnalyzer(famiglia=famiglia).p.get('sl_initial_pct')
                    tp_proximity_stop_max = pos.get('tp_proximity_stop_max')

                    # NON usare tightened stop se supera il prezzo di carico
                    # Il ratchet non dovrebbe mai stringere lo stop SOPRA il carico iniziale
                    use_tightened = False
                    if tp_proximity_stop_max and sg_suggerito and current_price and entry_price:
                        is_tp_reachable = (sg_suggerito > current_price)
                        is_tightened_valid = (float(tp_proximity_stop_max) < entry_price)
                        use_tightened = is_tp_reachable and is_tightened_valid

                    op = compute_order_prices(
                        current_price, sl_suggerito, sg_suggerito, broker,
                        previous_tightened_stop=float(tp_proximity_stop_max) if (tp_proximity_stop_max and use_tightened) else None,
                        sl_initial_pct=sl_initial_pct,
                    )
                    # Usa il valore base da DB, NON il tightened (che può diventare > carico)
                    sl_suggested_final = round(sl_suggerito, 4) if sl_suggerito else None

                    result.append({
                        'isin': isin,
                        'ticker': ticker,
                        'fund_name': pos['fund_name'],
                        'entry_price': float(entry_price),
                        'entry_date': str(pos['entry_date']),
                        'current_price': current_price,
                        'price_date': str(price_date),
                        'pct_change': round(pct_change, 2),
                        'sl_inserted': float(pos['stop_loss_inserted']) if pos['stop_loss_inserted'] else None,
                        'trigger_inserted': float(pos['stop_trigger_inserted']) if pos.get('stop_trigger_inserted') else None,
                        'sl_suggested': sl_suggested_final,
                        'prezzo_stop': op['prezzo_stop'],  # Usato dal dashboard (Prezzo Stop Trigger)
                        'prezzo_limite_stop': op['prezzo_limite_stop'],  # Margine sotto il trigger
                        'sg_suggested': round(sg_suggerito, 4) if sg_suggerito else None,
                        'stop_tightened': op['tightened'],
                        'sl_updated': str(pos['stop_loss_updated_at']) if pos['stop_loss_updated_at'] else None,
                        'shares': float(pos['shares']) if pos['shares'] else None,
                        'broker': broker,
                        'portfolio_type': portfolio_type,
                        'order_parallel_ok': op['parallel_ok'],
                    })

        return result

    finally:
        # close SEMPRE la connessione: se un'eccezione salta qui senza chiuderla,
        # psycopg2 la lascia "idle in transaction" e nel giro di qualche settimana
        # si esauriscono i 100 slot di Postgres ("sorry, too many clients already").
        if conn is not None:
            conn.close()


@app.route('/api/portfolio-sl')
def portfolio_sl():
    """Restituisce SL attuali per tutte le posizioni L1, opzionalmente filtrate per ISIN."""
    try:
        isin_filter = request.args.get('isin', '').strip()
        result = _compute_portfolio_sl_positions(isin_filter or None)
        if result is None:
            return jsonify({'error': 'Database unavailable'}), 500
        return jsonify({
            'timestamp': datetime.now().isoformat(),
            'positions': result,
            'count': len(result)
        })
    except Exception as e:
        print(f"Errore portfolio-sl: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/accept-sl-suggestion', methods=['POST'])
def accept_sl_suggestion():
    """Salva lo SL/TP personale per un ETF nel portafoglio."""
    try:
        data = request.get_json()
        isin = data.get('isin')
        sl_value = data.get('sl_value')
        tp_value = data.get('tp_value')
        trigger_value = data.get('trigger_value')
        shares = data.get('shares')

        if not isin:
            return jsonify({'error': 'ISIN required'}), 400

        if sl_value is None and tp_value is None and trigger_value is None and shares is None:
            return jsonify({'error': 'Almeno SL, TP, Trigger o Quote richiesto'}), 400

        # Salva SL/TP/Trigger personale nel database
        conn = db.get_connection()
        if not conn:
            return jsonify({'error': 'Database unavailable'}), 500

        try:
            with conn.cursor() as cur:
                # Prepara i parametri di UPDATE dinamicamente
                updates = []
                params = []
                if sl_value is not None:
                    updates.append("stop_loss_inserted = %s")
                    updates.append("stop_loss_updated_at = NOW()")
                    params.append(float(sl_value))
                if tp_value is not None:
                    updates.append("stop_gain_target = %s")
                    params.append(float(tp_value))
                if trigger_value is not None:
                    updates.append("stop_trigger_inserted = %s")
                    params.append(float(trigger_value))
                if shares is not None:
                    updates.append("shares = %s")
                    params.append(float(shares))

                params.append(isin)  # WHERE isin = ?

                query = f"""
                    UPDATE etf_portfolio_entries
                    SET {', '.join(updates)}
                    WHERE isin = %s AND status = 'active'
                """
                cur.execute(query, params)
                conn.commit()

                if cur.rowcount > 0:
                    result = {
                        'status': 'saved',
                        'isin': isin,
                        'timestamp': datetime.now().isoformat()
                    }
                    if sl_value is not None:
                        result['sl_inserted'] = float(sl_value)
                    if tp_value is not None:
                        result['tp_inserted'] = float(tp_value)
                    if trigger_value is not None:
                        result['trigger_inserted'] = float(trigger_value)
                    if shares is not None:
                        result['shares'] = float(shares)
                    return jsonify(result)
                else:
                    return jsonify({'error': 'Portfolio entry not found'}), 404
        finally:
            conn.close()

    except Exception as e:
        print(f"Errore accept_sl_suggestion: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/trigger-update', methods=['GET', 'POST'])
def trigger_update():
    started = _trigger_auto_monitor()
    if started:
        return jsonify({'status': 'started',
                        'message': 'Monitoraggio ETF avviato in background',
                        'timestamp': datetime.now().isoformat()})
    return jsonify({'status': 'already_running',
                    'message': 'Monitoraggio gia in esecuzione',
                    'timestamp': datetime.now().isoformat()})


@app.route('/api/monitor-log')
def get_monitor_log():
    from monitor import monitor_log
    return jsonify({
        'log':             monitor_log,
        'count':           len(monitor_log),
        'monitor_running': monitor_lock.is_running(),
        'timestamp':       datetime.now().isoformat(),
    })



# Cache in memoria del dashboard_data.json (letta da /api/favorites).
# Prima questa cache non era mai definita: _dashboard_cache e _load_dashboard_cache
# mancavano, quindi la route di reload sollevava NameError dopo ogni run del monitor.
_dashboard_cache = {}


def _load_dashboard_cache():
    """Ricarica data/dashboard_data.json nella cache in memoria. Non solleva eccezioni."""
    global _dashboard_cache
    try:
        with open('data/dashboard_data.json', 'r') as f:
            _dashboard_cache = json.load(f)
    except Exception as e:
        print(f"Dashboard cache: lettura fallita: {e}")
        _dashboard_cache = {}


_load_dashboard_cache()


@app.route('/api/reload-dashboard-cache', methods=['POST'])
def reload_dashboard_cache():
    """Ricarica dashboard_data.json in cache (chiamato da monitor.py dopo salvataggio)."""
    _load_dashboard_cache()
    return jsonify({'status': 'ok', 'message': 'Cache ricaricato'})

@app.route('/api/health')
def health_check():
    """Health check completo del sistema."""
    now = datetime.now()
    health = {}
    last_update = None
    try:
        with open('data/dashboard_data.json', 'r') as f:
            data = json.load(f)
        health = data.get('health', {})
        last_update = data.get('last_update')
    except Exception:
        pass

    stale = True
    hours_since_update = None
    if last_update:
        try:
            lu = last_update.replace('Z', '').split('+')[0]
            last_dt = datetime.fromisoformat(lu)
            delta = now - last_dt
            hours_since_update = round(delta.total_seconds() / 3600, 1)
            stale = hours_since_update > 26
        except Exception:
            pass

    db_ok = db.is_available()

    auto_recovery_triggered = False
    if stale and _should_run_today() and not monitor_lock.is_running():
        auto_recovery_triggered = _trigger_auto_monitor()

    etfs_ok    = health.get('etfs_ok', 0)
    etfs_error = health.get('etfs_error', 0)
    total_etfs = health.get('total_etfs', 0)

    if not stale and etfs_error == 0 and db_ok:
        status = 'green'
        message = 'Sistema operativo'
    elif stale:
        status = 'red'
        hrs_str = f'{hours_since_update}h' if hours_since_update is not None else '?h'
        message = f'Dati non aggiornati da {hrs_str}'
    else:
        status = 'yellow'
        message = f'{etfs_error} ETF con errore' if etfs_error else 'Stato parziale'

    return jsonify({
        'status': status,
        'message': message,
        'last_update': last_update,
        'hours_since_update': hours_since_update,
        'stale': stale,
        'monitor_running': monitor_lock.is_running(),
        'database': {'connected': db_ok},
        'etfs': {
            'total': total_etfs,
            'analyzed_ok': etfs_ok,
            'errors': etfs_error,
            'error_details': health.get('errors', []),
        },
        'auto_recovery_triggered': auto_recovery_triggered,
        'checked_at': now.isoformat(),
    })


@app.route('/api/l1-tracking')
def l1_tracking_api():
    """ETF attualmente in L1 con dati di ingresso e performance."""
    import numpy as np
    from datetime import date as date_type

    today = date_type.today()

    fund_names = {}
    try:
        with open('data/dashboard_data.json', 'r') as f:
            dash = json.load(f)
        for lv_funds in dash.get('levels', {}).values():
            for etf in lv_funds:
                isin = etf.get('isin') or ''
                if isin:
                    fund_names[isin] = etf.get('nome', isin)
    except Exception:
        pass

    # Query batch: ottiene tracking + ultimo prezzo in un colpo solo
    result = []
    conn = db._get_connection()
    if not conn:
        return jsonify({'tracking': []})
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT t.isin, t.entry_date, t.entry_price,
                       p.close AS current_price, p.date AS price_date
                FROM etf_l1_tracking t
                LEFT JOIN LATERAL (
                    SELECT close, date FROM etf_price_history
                    WHERE isin = t.isin
                    ORDER BY date DESC LIMIT 1
                ) p ON true
            """)
            rows = cur.fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()

    for isin, entry_date, entry_price, current_price, price_date in rows:
        ed = entry_date if isinstance(entry_date, date_type) else date_type.fromisoformat(str(entry_date))
        last_price_date = price_date if price_date else today

        try:
            days_in_l1 = max(1, int(np.busday_count(ed, last_price_date)) + 1)
        except Exception:
            days_in_l1 = 1

        pct_gain = None
        if current_price and entry_price:
            pct_gain = round((float(current_price) - float(entry_price)) / float(entry_price) * 100, 2)

        result.append({
            'isin':          isin,
            'fund_name':     fund_names.get(isin, isin),
            'entry_date':    ed.isoformat(),
            'entry_price':   float(entry_price),
            'current_price': float(current_price) if current_price else None,
            'pct_gain':      pct_gain,
            'days_in_l1':    days_in_l1,
            'is_new':        days_in_l1 == 1,
        })

    return jsonify({'tracking': result})


@app.route('/api/l1-exits')
def l1_exits_api():
    """Uscite da L1 degli ultimi 30 giorni."""
    days  = int(request.args.get('days', 30))
    exits = db.get_l1_exits(days=days)
    result = []
    for e in exits:
        result.append({
            'isin':         e['isin'],
            'fund_name':    e['fund_name'] or e['isin'],
            'exit_date':    str(e['exit_date']),
            'exit_price':   float(e['exit_price']) if e['exit_price'] else None,
            'exit_rule':    e['exit_rule'],
            'exit_trigger': e['exit_trigger'] or '',
            'entry_date':   str(e['entry_date']) if e['entry_date'] else None,
            'entry_price':  float(e['entry_price']) if e['entry_price'] else None,
            'days_in_l1':   e['days_in_l1'],
            'pct_gain':     float(e['pct_gain']) if e['pct_gain'] is not None else None,
        })
    return jsonify({'exits': result, 'count': len(result)})


@app.route('/api/action-summary')
def action_summary():
    """Banner 'Cosa devo fare oggi' (2026-09-05, richiesta utente): aggrega
    segnali già calcolati altrove (SL/TP reali via _compute_portfolio_sl_positions,
    nuovi ingressi L1/L0) — nessuna nuova logica di trading, solo segnalazione.
    Filosofia 'nessun automatismo' invariata: un'uscita L1 solo-dashboard (regole
    B/C/E/F di suggest_level()) NON genera un'azione qui, perché non è una vendita
    reale — vedi etf_no_auto_exit_real_positions. L'unica azione reale segnalata
    sulle posizioni tenute è il tocco di SL/TP, coerente con check_l1_exit/L0.
    """
    from datetime import date as date_type
    items = []
    held_isins = set()

    try:
        positions = _compute_portfolio_sl_positions() or []
    except Exception as e:
        positions = []
        print(f"action-summary: portfolio-sl fallita: {e}")

    for p in positions:
        held_isins.add(p['isin'])
        # Nome per esteso + ISIN davanti (richiesta utente 2026-09-05) invece
        # del solo ticker, cosi' l'ETF e' identificabile senza dover aprire
        # la scheda dettaglio.
        ticker = f"{p['isin']} {p.get('fund_name') or p['ticker'] or ''}".strip()
        price = p['current_price']
        sl = p['sl_suggested']
        sg = p['sg_suggested']

        if sl is not None and price is not None and price <= sl:
            items.append({'level': 'action', 'icon': '🔴', 'isin': p['isin'],
                          'text': f"{ticker}: prezzo {price:.2f} ha toccato/superato lo Stop suggerito ({sl:.2f}) — controlla l'ordine su Directa"})
            continue
        if sg is not None and price is not None and price >= sg:
            items.append({'level': 'action', 'icon': '🟢', 'isin': p['isin'],
                          'text': f"{ticker}: prezzo {price:.2f} ha raggiunto/superato il Target ({sg:.2f}) — valuta la vendita"})
            continue
        if p.get('stop_tightened'):
            items.append({'level': 'action', 'icon': '🎯', 'isin': p['isin'],
                          'text': f"{ticker}: vicino al Target — lo Stop si è stretto a {sl:.2f}, aggiornalo su Directa" if sl else
                                  f"{ticker}: vicino al Target — aggiorna lo Stop su Directa"})
            continue
        if sl is not None:
            # Fix 2026-09-05: confrontava sl_suggested (il Trigger suggerito)
            # contro sl_inserted (stop_loss_inserted = "Prezzo Limite
            # Personale", ~1% SOTTO il Trigger per design — vedi
            # order_pricing.compute_order_prices) — due valori diversi per
            # definizione, risultava "diverso" anche quando l'utente aveva
            # inserito correttamente entrambi. Il confronto corretto è
            # trigger_inserted ("Prezzo Stop Personale (Trigger)") contro sl
            # (anch'esso un Trigger) — stessa coppia di grandezze.
            trigger_inserted = p.get('trigger_inserted')
            if trigger_inserted is None:
                items.append({'level': 'warn', 'icon': '⚠️', 'isin': p['isin'],
                              'text': f"{ticker}: nessuno Stop registrato in dashboard — imposta {sl:.2f} su Directa e registralo qui"})
            elif sl > 0 and abs(trigger_inserted - sl) / sl > 0.003:
                items.append({'level': 'warn', 'icon': '🔧', 'isin': p['isin'],
                              'text': f"{ticker}: Stop da aggiornare — attuale {trigger_inserted:.2f}, nuovo suggerito {sl:.2f}"})

    # Nomi ETF per i nuovi ingressi (stessa fonte già usata da l1/l0-tracking)
    fund_names = {}
    try:
        with open('data/dashboard_data.json', 'r') as f:
            dash = json.load(f)
        for lv_funds in dash.get('levels', {}).values():
            for etf in lv_funds:
                if etf.get('isin'):
                    fund_names[etf['isin']] = etf.get('nome', etf['isin'])
        for etf in dash.get('l0_funds', []):
            if etf.get('isin'):
                fund_names[etf['isin']] = etf.get('nome', etf['isin'])
    except Exception:
        pass

    today = date_type.today()

    # Nuovi ingressi L1 (candidati del sistema, non ancora posizioni reali)
    try:
        conn = db.get_connection()
        if conn:
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT isin, entry_date FROM etf_l1_tracking")
                    l1_rows = cur.fetchall()
            finally:
                conn.close()
            for isin, entry_date in l1_rows:
                if isin in held_isins:
                    continue
                ed = entry_date if isinstance(entry_date, date_type) else date_type.fromisoformat(str(entry_date))
                if ed == today:
                    items.append({'level': 'info', 'icon': '🆕', 'isin': isin,
                                  'text': f"Nuovo ingresso L1: {isin} {fund_names.get(isin, '')} — valuta apertura posizione".strip()})
    except Exception as e:
        print(f"action-summary: nuovi ingressi L1 falliti: {e}")

    order = {'action': 0, 'warn': 1, 'info': 2}
    items.sort(key=lambda x: order.get(x['level'], 9))

    return jsonify({'items': items, 'count': len(items), 'timestamp': datetime.now().isoformat()})


@app.route('/api/portfolio', methods=['GET'])
def get_portfolio():
    """Portafoglio personale ETF arricchito con dati attuali."""
    entries = db.get_portfolio_entries()

    etf_analysis = {}
    try:
        with open('data/dashboard_data.json', 'r') as f:
            dash = json.load(f)
        for level_key, level_etfs in dash.get('levels', {}).items():
            for etf in level_etfs:
                isin = etf.get('isin') or ''
                if isin:
                    etf_analysis[isin] = {**etf, 'level': int(level_key)}
        for etf in dash.get('l0_funds', []):
            isin = etf.get('isin') or ''
            if isin:
                etf_analysis[isin] = {**etf, 'level': 0}
    except Exception:
        pass

    result = []
    for entry in entries:
        isin     = entry['isin']
        analysis = etf_analysis.get(isin, {})

        df_p = db.get_close_by_isin(isin, days=5)
        current_price = None
        if not df_p.empty:
            current_price = float(df_p.iloc[-1]['Close'])

        status    = entry.get('status', 'active')
        exit_price = entry.get('exit_price')
        ref_price = exit_price if (status == 'exited' and exit_price) else current_price
        perf_pct = None
        if ref_price and entry['entry_price'] and float(entry['entry_price']) > 0:
            perf_pct = round((float(ref_price) - float(entry['entry_price'])) / float(entry['entry_price']) * 100, 2)

        sl_suggerito = entry.get('sl_suggerito')
        sg_suggerito = entry.get('sg_suggerito')
        broker = entry.get('broker') or 'Directa'
        tp_proximity_stop_max = entry.get('tp_proximity_stop_max')
        famiglia = ETFTechnicalAnalyzer.detect_family(analysis.get('categoria') or entry.get('fund_name') or '')
        sl_initial_pct = ETFTechnicalAnalyzer(famiglia=famiglia).p.get('sl_initial_pct')
        order_prices = compute_order_prices(
            current_price,
            float(sl_suggerito) if sl_suggerito else None,
            float(sg_suggerito) if sg_suggerito else None,
            broker,
            previous_tightened_stop=float(tp_proximity_stop_max) if tp_proximity_stop_max else None,
            sl_initial_pct=sl_initial_pct,
        )
        entry_confidence = entry.get('entry_confidence', 1.0)
        accumulated_pcts_str = entry.get('accumulated_pcts', '[]')
        accumulated_dates_str = entry.get('accumulated_dates', '[]')

        # Parse JSON
        try:
            accumulated_pcts = json.loads(accumulated_pcts_str) if accumulated_pcts_str else []
            accumulated_dates = json.loads(accumulated_dates_str) if accumulated_dates_str else []
        except:
            accumulated_pcts = []
            accumulated_dates = []

        result.append({
            'isin':                isin,
            'fund_name':           entry['fund_name'],
            'entry_date':          str(entry['entry_date']) if entry['entry_date'] else None,
            'entry_price':         float(entry['entry_price']) if entry['entry_price'] else None,
            'current_price':       current_price,
            'perf_pct':            perf_pct,
            'exit_date':           str(entry['exit_date']) if entry.get('exit_date') else None,
            'exit_price':          float(exit_price) if exit_price else None,
            'status':              status,
            'is_partial':          bool(entry.get('is_partial', False)),
            'partial_exit_date':   str(entry['partial_exit_date']) if entry.get('partial_exit_date') else None,
            'partial_exit_price':  float(entry['partial_exit_price']) if entry.get('partial_exit_price') else None,
            'level':               analysis.get('level') or analysis.get('suggested_level'),
            'rsi':                 analysis.get('rsi'),
            'adx':                 analysis.get('adx'),
            'ema20':               analysis.get('ema20'),
            'dist_ema20':          analysis.get('dist_ema20'),
            'etf_type':            analysis.get('etf_type', ''),
            'sl_suggerito':        float(sl_suggerito) if sl_suggerito else None,
            'sg_suggerito':        float(sg_suggerito) if sg_suggerito else None,
            'broker':              broker,
            'prezzo_stop':         order_prices['prezzo_stop'],
            'prezzo_limite_stop':  order_prices['prezzo_limite_stop'],
            'prezzo_limite_tp':    order_prices['prezzo_limite_tp'],
            'stop_tightened':      order_prices['tightened'],
            'order_parallel_ok':   order_prices['parallel_ok'],
            'entry_confidence':    float(entry_confidence) if entry_confidence else None,
            'entry_mode':          entry.get('entry_mode', 'STANDARD'),
            'portfolio_type':      entry.get('portfolio_type', 'L1'),
            'stop_loss_l0_suggested': float(entry.get('stop_loss_l0_suggested')) if entry.get('stop_loss_l0_suggested') else None,
            'sl_inserted':         float(entry.get('stop_loss_inserted')) if entry.get('stop_loss_inserted') else None,
            'trigger_inserted':    float(entry.get('stop_trigger_inserted')) if entry.get('stop_trigger_inserted') else None,
            'tp_inserted':         float(entry.get('stop_gain_target')) if entry.get('stop_gain_target') else None,
            'accumulated_pcts':    accumulated_pcts,
            'accumulated_dates':   accumulated_dates,
        })

    return jsonify({'portfolio': result, 'count': len(result)})


@app.route('/api/portfolio', methods=['POST'])
def add_to_portfolio():
    data = request.get_json()
    if not data:
        return jsonify({'error': 'Dati mancanti'}), 400
    isin        = data.get('isin', '').strip().upper()
    entry_date  = data.get('entry_date', '')
    entry_price = data.get('entry_price')
    fund_name   = data.get('fund_name', '').strip()
    if not isin or not entry_date or entry_price is None:
        return jsonify({'error': 'isin, entry_date e entry_price obbligatori'}), 400
    try:
        entry_price = float(entry_price)
    except (ValueError, TypeError):
        return jsonify({'error': 'entry_price deve essere un numero'}), 400
    
    # Determina se L1 o L0: controlla se esiste in etf_l1_tracking
    is_l1 = db.is_etf_in_l1_tracking(isin)
    portfolio_type = 'L1' if is_l1 else 'L0'
    stop_loss_l0_suggested = None
    
    # Se L0, calcola stop loss dinamico dalla famiglia
    if portfolio_type == 'L0':
        categoria = data.get('categoria', '')
        famiglia = ETFTechnicalAnalyzer.detect_family(categoria)
        analyzer = ETFTechnicalAnalyzer(famiglia=famiglia)
        profilo = analyzer.p
        # Stop loss L0 suggerito: entry_price * (1 - sl_buffer_wide)
        sl_buffer = profilo.get('sl_buffer_wide', 0.02)
        stop_loss_l0_suggested = entry_price * (1 - sl_buffer)
    
    broker = (data.get('broker') or 'Directa').strip() or 'Directa'
    ok = db.add_portfolio_entry(isin, entry_date, entry_price, fund_name,
                                portfolio_type=portfolio_type,
                                stop_loss_l0_suggested=stop_loss_l0_suggested,
                                broker=broker)
    if ok:
        return jsonify({'status': 'ok', 'isin': isin, 'portfolio_type': portfolio_type, 'broker': broker})
    return jsonify({'error': 'Errore salvataggio'}), 503


@app.route('/api/portfolio/<isin>', methods=['DELETE'])
def remove_from_portfolio(isin):
    isin = isin.strip().upper()
    ok = db.remove_portfolio_entry(isin)
    if ok:
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore rimozione'}), 503


@app.route('/api/portfolio/<isin>', methods=['PUT'])
def update_portfolio_entry_route(isin):
    isin = isin.strip().upper()
    data = request.get_json() or {}
    entry_date  = data.get('entry_date', '')
    entry_price = data.get('entry_price')
    fund_name   = data.get('fund_name')
    if not entry_date or entry_price is None:
        return jsonify({'error': 'entry_date e entry_price obbligatori'}), 400
    try:
        entry_price = float(entry_price)
    except (ValueError, TypeError):
        return jsonify({'error': 'entry_price deve essere un numero'}), 400
    ok = db.update_portfolio_entry(isin, entry_date, entry_price, fund_name)
    broker = data.get('broker')
    if ok and broker:
        db.update_portfolio_broker(isin, broker.strip())
    if ok:
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore aggiornamento'}), 503


@app.route('/api/portfolio/<isin>/exit', methods=['POST'])
def exit_portfolio_route(isin):
    isin = isin.strip().upper()
    data = request.get_json() or {}
    exit_date  = data.get('exit_date', '')
    exit_price = data.get('exit_price')
    if not exit_date or exit_price is None:
        return jsonify({'error': 'exit_date e exit_price obbligatori'}), 400
    try:
        exit_price = float(exit_price)
    except (ValueError, TypeError):
        return jsonify({'error': 'exit_price deve essere un numero'}), 400
    ok = db.exit_portfolio_entry(isin, exit_date, exit_price)
    if ok:
        db.add_portfolio_event(isin, 'exit', exit_date, exit_price)
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore salvataggio'}), 503


@app.route('/api/reconcile', methods=['POST'])
def reconcile_directa_route():
    """Riconciliazione: estratto Directa P_TOTALE_*.xlsx vs posizioni attive del monitor.
    Non modifica nulla — solo un report di differenze. La verità è Directa."""
    from reconcile_directa import parse_directa_export, reconcile

    f = request.files.get('file')
    if not f or not f.filename:
        return jsonify({'error': 'Nessun file caricato (campo "file")'}), 400
    if not f.filename.lower().endswith(('.xlsx', '.xls')):
        return jsonify({'error': 'Serve un file Excel (.xlsx) — l\'estratto P_TOTALE di Directa'}), 400

    try:
        parsed = parse_directa_export(f.read())
    except Exception as e:
        return jsonify({'error': f'Impossibile leggere il file: {e}'}), 400

    # ISIN dell'universo monitorato — per marcare "posseduto ma non monitorato".
    monitored = set()
    try:
        with open('data/dashboard_data.json', 'r') as fh:
            for lst in json.load(fh).get('levels', {}).values():
                for e in lst:
                    if e.get('isin'):
                        monitored.add(str(e['isin']).strip().upper())
    except Exception:
        monitored = None

    try:
        pac_isins = {p['isin'] for p in db.get_pac_plans() if p.get('isin')}
    except Exception:
        pac_isins = set()

    result = reconcile(parsed['positions'], db.get_portfolio_entries(), monitored, pac_isins)
    result['directa_meta'] = parsed['meta']
    result['warnings'] = parsed['warnings']
    return jsonify(result)


@app.route('/api/reconcile/apply', methods=['POST'])
def reconcile_apply_route():
    """Applica al portafoglio le modifiche scelte nella pagina di riconciliazione.
    Directa fa da verità su quantità e costo. Vedi reconcile_directa.apply_alignment."""
    from reconcile_directa import apply_alignment
    plan = request.get_json(silent=True) or {}
    if not isinstance(plan, dict):
        return jsonify({'error': 'body JSON non valido'}), 400
    result = apply_alignment(db, plan)
    status = 200 if not result['errors'] else 207
    return jsonify(result), status


@app.route('/api/portfolio/<isin>/partial-exit', methods=['POST'])
def partial_exit_portfolio_route(isin):
    """Registra vendita parziale 90% — Piede Dentro. L'ETF rimane active in portafoglio."""
    isin = isin.strip().upper()
    data = request.get_json() or {}
    exit_date  = data.get('exit_date', '')
    exit_price = data.get('exit_price')
    if not exit_date or exit_price is None:
        return jsonify({'error': 'exit_date e exit_price obbligatori'}), 400
    try:
        exit_price = float(exit_price)
    except (ValueError, TypeError):
        return jsonify({'error': 'exit_price deve essere un numero'}), 400
    ok = db.partial_exit_portfolio_entry(isin, exit_date, exit_price)
    if ok:
        db.add_portfolio_event(isin, 'partial_exit', exit_date, exit_price, notes='Piede Dentro 90%')
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore salvataggio'}), 503


@app.route('/api/portfolio/<isin>/reactivate', methods=['POST'])
def reactivate_portfolio_route(isin):
    isin = isin.strip().upper()
    ok = db.reactivate_portfolio_entry(isin)
    if ok:
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore'}), 503


@app.route('/api/portfolio/events/<isin>', methods=['GET'])
def get_portfolio_events_route(isin):
    isin   = isin.strip().upper()
    events = db.get_portfolio_events(isin)
    return jsonify({'isin': isin, 'events': events})


@app.route('/api/portfolio/events/<int:event_id>', methods=['PUT'])
def update_portfolio_event_route(event_id):
    data       = request.get_json() or {}
    event_date = data.get('event_date', '')
    event_price = data.get('event_price')
    notes      = data.get('notes')
    if not event_date:
        return jsonify({'error': 'event_date obbligatorio'}), 400
    try:
        event_price = float(event_price) if event_price is not None else None
    except (ValueError, TypeError):
        return jsonify({'error': 'event_price deve essere un numero'}), 400
    ok = db.update_portfolio_event(event_id, event_date, event_price, notes)
    if ok:
        return jsonify({'status': 'ok', 'id': event_id})
    return jsonify({'error': 'Errore aggiornamento'}), 503


@app.route('/api/portfolio/events/<int:event_id>', methods=['DELETE'])
def delete_portfolio_event_route(event_id):
    ok = db.delete_portfolio_event(event_id)
    if ok:
        return jsonify({'status': 'ok', 'id': event_id})
    return jsonify({'error': 'Errore eliminazione'}), 503


@app.route('/api/pac', methods=['GET'])
def get_pac():
    """PAC (Piano di Accumulo Capitale) — versamenti reali registrati a mano dall'utente
    dopo ogni acquisto su Directa, più il confronto con il portafoglio attivo del sistema
    (stesso capitale versato nel tempo, valore finale affiancato — vedi CLAUDE.md sezione
    PAC). Nessun automatismo: qui si legge solo quanto già registrato manualmente."""
    contributions = db.get_pac_contributions()

    by_isin = {}
    for c in contributions:
        by_isin.setdefault(c['isin'], []).append(c)

    positions = []
    total_invested_pac = 0.0
    total_value_pac = 0.0
    for isin, contribs in by_isin.items():
        total_shares = sum(float(c['shares']) for c in contribs)
        # Capitale investito reale = controvalore quote + commissioni pagate (2026-08-24:
        # senza le commissioni il confronto PAC vs L1/L0 era otticamente migliore di
        # quanto sia davvero — prima esecuzione reale, VWCE.DE su Xetra, 9,50EUR contro i
        # 5EUR assunti in tutti i backtest).
        total_amount = sum(float(c['amount_eur']) + float(c.get('fee_eur') or 0) for c in contribs)
        df_p = db.get_close_by_isin(isin, days=5)
        current_price = float(df_p.iloc[-1]['Close']) if not df_p.empty else None
        current_value = total_shares * current_price if current_price else None
        gain_eur = (current_value - total_amount) if current_value is not None else None
        gain_pct = (100 * gain_eur / total_amount) if (gain_eur is not None and total_amount) else None
        positions.append({
            'isin': isin,
            'ticker': contribs[-1]['ticker'],
            'fund_name': contribs[-1]['fund_name'],
            'n_contributions': len(contribs),
            'total_shares': round(total_shares, 6),
            'total_invested': round(total_amount, 2),
            'total_fees': round(sum(float(c.get('fee_eur') or 0) for c in contribs), 2),
            'avg_cost': round(total_amount / total_shares, 4) if total_shares else None,
            'current_price': current_price,
            'current_value': round(current_value, 2) if current_value is not None else None,
            'gain_eur': round(gain_eur, 2) if gain_eur is not None else None,
            'gain_pct': round(gain_pct, 2) if gain_pct is not None else None,
        })
        total_invested_pac += total_amount
        if current_value is not None:
            total_value_pac += current_value

    # Confronto separato PAC vs L1 vs L0 (etf_portfolio_entries, divise per portfolio_type
    # — prima erano unite in un unico blocco "attivo", su richiesta esplicita ora servono
    # tre sleeve distinte con ranking visivo).
    active_entries = db.get_portfolio_entries()
    exited_entries = db.get_exited_portfolio_entries()
    sleeves = {
        'pac': {'invested': total_invested_pac, 'value': total_value_pac, 'n': len(contributions)},
        'l1': {'invested': 0.0, 'value': 0.0, 'n': 0},
        'l0': {'invested': 0.0, 'value': 0.0, 'n': 0},
    }
    for e in active_entries:
        if e.get('status') != 'active':
            continue
        shares = float(e.get('shares') or 0)
        entry_price = float(e.get('entry_price') or 0)
        if not shares or not entry_price:
            continue
        ptype = (e.get('portfolio_type') or 'L1').lower()
        if ptype not in ('l1', 'l0'):
            continue
        df_p = db.get_close_by_isin(e['isin'], days=5)
        current_price = float(df_p.iloc[-1]['Close']) if not df_p.empty else entry_price
        sleeves[ptype]['invested'] += shares * entry_price
        sleeves[ptype]['value'] += shares * current_price
        sleeves[ptype]['n'] += 1

    # Posizioni chiuse: il guadagno/perdita realizzato va sommato con lo stesso peso
    # (quote × prezzo), altrimenti il confronto perde la storia dei trade già venduti
    # ogni volta che una posizione L1/L0 esce (vedi nota in get_exited_portfolio_entries).
    for e in exited_entries:
        shares = float(e.get('shares') or 0)
        entry_price = float(e.get('entry_price') or 0)
        exit_price = float(e.get('exit_price') or 0)
        if not shares or not entry_price or not exit_price:
            continue
        ptype = (e.get('portfolio_type') or 'L1').lower()
        if ptype not in ('l1', 'l0'):
            continue
        sleeves[ptype]['invested'] += shares * entry_price
        sleeves[ptype]['value'] += shares * exit_price
        sleeves[ptype]['n'] += 1

    comparison = {}
    for key, s in sleeves.items():
        gain_pct = (round(100 * (s['value'] - s['invested']) / s['invested'], 2)
                    if s['invested'] else None)
        comparison[key] = {
            'total_invested': round(s['invested'], 2),
            'total_value': round(s['value'], 2),
            'gain_pct': gain_pct,
            'n_positions': s['n'],
        }

    # Ranking + frecce: solo tra le sleeve che hanno almeno un versamento/posizione E un
    # gain_pct calcolabile. Differenza minima (<3 punti tra migliore e peggiore) o campione
    # troppo piccolo (n<3) -> nessuna freccia netta, per non spingere a reagire su rumore
    # (stessa cautela già discussa: 6 mesi/pochi trade non bastano per un'inversione).
    ranked = [(k, v['gain_pct']) for k, v in comparison.items() if v['gain_pct'] is not None]
    ranked.sort(key=lambda x: x[1], reverse=True)
    for k in comparison:
        comparison[k]['signal'] = 'n/a'
    if len(ranked) >= 2:
        spread = ranked[0][1] - ranked[-1][1]
        min_n_ok = all(comparison[k]['n_positions'] >= 3 for k, _ in ranked)
        if spread < 3 or not min_n_ok:
            for k, _ in ranked:
                comparison[k]['signal'] = 'neutral'
        else:
            comparison[ranked[0][0]]['signal'] = 'up'
            comparison[ranked[-1][0]]['signal'] = 'down'
            for k, _ in ranked[1:-1]:
                comparison[k]['signal'] = 'neutral'

    plans = db.get_pac_plans()

    return jsonify({
        'positions': positions,
        'contributions': [{
            'id': c['id'], 'isin': c['isin'], 'ticker': c['ticker'],
            'contribution_date': str(c['contribution_date']), 'amount_eur': float(c['amount_eur']),
            'price': float(c['price']), 'shares': float(c['shares']), 'broker': c['broker'],
            'fee_eur': float(c.get('fee_eur') or 0),
            'source': c.get('source') or 'manual',
        } for c in contributions],
        'comparison': comparison,
        'plans': [{
            'id': p['id'], 'isin': p['isin'], 'ticker': p['ticker'],
            'fund_name': p.get('fund_name') or '',
            'shares_per_exec': float(p['shares_per_exec']),
            'amount_eur_per_exec': (float(p['amount_eur_per_exec'])
                                    if p.get('amount_eur_per_exec') is not None else None),
            'exec_days': list(p['exec_days'] or []),
            'fee_eur': float(p.get('fee_eur') or 0),
            'broker': p.get('broker') or 'Directa',
            'start_date': str(p['start_date']),
            'active': bool(p['active']),
        } for p in plans],
    })


@app.route('/api/pac-plan', methods=['POST'])
def upsert_pac_plan_route():
    """Crea/aggiorna un piano PAC. Il monitor lo usa per generare i versamenti in
    automatico (giorni fissi del mese + quote fisse), senza inserimento manuale."""
    data = request.get_json() or {}
    isin = (data.get('isin') or '').strip().upper()
    ticker = (data.get('ticker') or '').strip().upper()
    start_date = (data.get('start_date') or '').strip()
    fund_name = (data.get('fund_name') or '').strip()
    broker = (data.get('broker') or 'Directa').strip() or 'Directa'
    active = bool(data.get('active', True))
    try:
        shares_per_exec = float(data.get('shares_per_exec'))
        exec_days = sorted({int(d) for d in (data.get('exec_days') or [])})
        fee_eur = float(data.get('fee_eur') or 0)
        amt = data.get('amount_eur_per_exec')
        amount_eur_per_exec = float(amt) if amt not in (None, '') else None
        if (not isin or not ticker or not start_date or shares_per_exec <= 0
                or not exec_days or any(d < 1 or d > 28 for d in exec_days) or fee_eur < 0
                or (amount_eur_per_exec is not None and amount_eur_per_exec <= 0)):
            raise ValueError
    except (ValueError, TypeError):
        return jsonify({'error': 'isin, ticker, start_date, shares_per_exec>0, '
                                 'exec_days (1-28) obbligatori'}), 400
    ok = db.upsert_pac_plan(isin, ticker, shares_per_exec, exec_days, start_date,
                            fund_name=fund_name, fee_eur=fee_eur, broker=broker, active=active,
                            amount_eur_per_exec=amount_eur_per_exec)
    return (jsonify({'status': 'ok', 'isin': isin}) if ok
            else (jsonify({'error': 'Errore salvataggio piano'}), 503))


@app.route('/api/pac-plan/<isin>', methods=['DELETE'])
def delete_pac_plan_route(isin):
    ok = db.delete_pac_plan(isin.strip().upper())
    return (jsonify({'status': 'ok', 'isin': isin}) if ok
            else (jsonify({'error': 'Errore rimozione piano'}), 503))


@app.route('/api/pac', methods=['POST'])
def add_pac():
    data = request.get_json()
    if not data:
        return jsonify({'error': 'Dati mancanti'}), 400
    isin = (data.get('isin') or '').strip().upper()
    ticker = (data.get('ticker') or '').strip().upper()
    contribution_date = data.get('contribution_date', '')
    amount_eur = data.get('amount_eur')
    price = data.get('price')
    fund_name = (data.get('fund_name') or '').strip()
    broker = (data.get('broker') or 'Directa').strip() or 'Directa'
    fee_eur = data.get('fee_eur', 0)
    if not isin or not ticker or not contribution_date or amount_eur is None or price is None:
        return jsonify({'error': 'isin, ticker, contribution_date, amount_eur e price obbligatori'}), 400
    try:
        amount_eur = float(amount_eur)
        price = float(price)
        fee_eur = float(fee_eur or 0)
        if price <= 0 or amount_eur <= 0 or fee_eur < 0:
            raise ValueError
    except (ValueError, TypeError):
        return jsonify({'error': 'amount_eur, price e fee_eur devono essere numeri validi'}), 400
    ok = db.add_pac_contribution(isin, ticker, contribution_date, amount_eur, price,
                                  fund_name=fund_name, broker=broker, fee_eur=fee_eur)
    if ok:
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore salvataggio'}), 503


@app.route('/api/pac/import', methods=['POST'])
def import_directa():
    """Import degli estratti Directa: 'ordini' (storico ordini) e 'patrimonio'
    (patrimonio giornaliero + movimenti). Gli acquisti PAC del piano diventano
    versamenti (source='directa_import'), il resto è solo informativo. Idempotente."""
    import pac_directa_import as pdi
    result = {'ordini': None, 'patrimonio': None}
    try:
        f_ord = request.files.get('ordini')
        if f_ord:
            orders = pdi.parse_orders(f_ord.read())
            pac = [o for o in orders if o['is_pac']]
            grouped = {}
            for o in pac:
                key = (o['isin'], o['placed_at'].date())
                g = grouped.setdefault(key, {'ticker': o['ticker'], 'name': o['name'],
                                             'qty': 0.0, 'amount': 0.0})
                g['qty'] += o['qty_executed']
                g['amount'] += o['amount_eur']
            saved = 0
            conflicts = []
            existing = db.get_pac_sources()
            for (isin, day), g in grouped.items():
                if g['qty'] <= 0 or g['amount'] <= 0:
                    continue
                prev = existing.get((isin, day))
                if prev is not None and prev != 'directa_import':
                    # Riga inserita a mano o da altro processo: non si sovrascrive mai.
                    conflicts.append({'isin': isin, 'data': day.isoformat(), 'sorgente_esistente': prev})
                    continue
                price = g['amount'] / g['qty']
                if db.add_pac_contribution(isin, g['ticker'], day.isoformat(), round(g['amount'], 2),
                                           round(price, 4), fund_name=g['name'], broker='Directa',
                                           fee_eur=0.0, source='directa_import'):
                    saved += 1
            result['ordini'] = {'totali': len(orders), 'pac_raggruppati': len(grouped),
                                'pac_salvati': saved, 'pac_importo': round(sum(o['amount_eur'] for o in pac), 2)}
            result['ordini']['conflitti'] = conflicts
            if conflicts:
                result['ordini']['attenzione'] = f'{len(conflicts)} acquisti PAC non importati perché esistono già righe di altra sorgente (non sovrascritte)'
            elif saved < len(grouped):
                result['ordini']['attenzione'] = f'{len(grouped) - saved} acquisti PAC NON salvati: controlla il log del server'

        f_pat = request.files.get('patrimonio')
        if f_pat:
            snaps, flows = pdi.parse_account(f_pat.read())
            n_snap = db.upsert_account_daily([s for s in snaps])
            n_flow = db.upsert_account_flows([f for f in flows if f['kind'] != 'ALTRO'])
            result['patrimonio'] = {'giorni': n_snap, 'movimenti': n_flow,
                                    'ultimo_patrimonio': snaps[-1]['patrimonio'] if snaps else None}
        if not f_ord and not f_pat:
            return jsonify({'error': 'Nessun file ricevuto (campi: ordini, patrimonio)'}), 400
        return jsonify({'status': 'ok', **result})
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'Import fallito: {e}'}), 500


@app.route('/api/pac/account', methods=['GET'])
def pac_account():
    """Dati per i grafici: andamento del conto Directa contro VWCE con gli stessi versamenti,
    e piano mensile previsto contro eseguito. Il piano si passa con ?plan=4716 (€/mese)."""
    import bisect
    daily = db.get_account_daily()
    flows = db.get_account_flows()
    if not daily:
        return jsonify({'daily': [], 'flows': [], 'summary': None, 'monthly': []})

    deposits = [f for f in flows if f['kind'] == 'VERSAMENTO']
    closes = db.get_close_since('VWCE.MI', daily[0]['date'])
    c_dates = [d for d, _ in closes]
    c_vals = [v for _, v in closes]

    def close_on(d):
        i = bisect.bisect_right(c_dates, d) - 1
        return c_vals[i] if i >= 0 else None

    # Benchmark: ogni versamento compra VWCE al prezzo del giorno (o il precedente)
    dep_sorted = sorted(deposits, key=lambda f: f['date'])
    shares_by_day = {}
    for f in dep_sorted:
        p = close_on(f['date'])
        if p:
            shares_by_day.setdefault(f['date'], 0.0)
            shares_by_day[f['date']] += f['amount'] / p
    series = []
    shares = 0.0
    versato = 0.0
    dep_dates = sorted(shares_by_day)
    for row in daily:
        d = row['date']
        for dd in dep_dates:
            if dd == d:
                shares += shares_by_day[dd]
        for f in deposits:
            if f['date'] == d:
                versato += f['amount']
        pv = close_on(d)
        series.append({
            'date': d.isoformat(),
            'patrimonio': row['patrimonio'],
            'liquidita': row['liquidita'],
            'portafoglio': row['portafoglio'],
            'versato': round(versato, 2),
            'vwce': round(shares * pv, 2) if pv else None,
        })

    last = series[-1]
    gain = last['patrimonio'] - last['versato']
    summary = {
        'versato': last['versato'],
        'patrimonio': last['patrimonio'],
        'guadagno': round(gain, 2),
        'rendimento_pct': round(gain / last['versato'] * 100, 2) if last['versato'] else None,
        'vwce_valore': last['vwce'],
        'distacco_vwce': round(last['patrimonio'] - last['vwce'], 2) if last['vwce'] else None,
        'liquidita_pct': round(last['liquidita'] / last['patrimonio'] * 100, 1) if last['patrimonio'] else None,
        'data': last['date'],
    }

    # Piano mensile: previsto (parametro) contro eseguito (versamenti PAC importati)
    try:
        plan = float(request.args.get('plan', 4716))
    except ValueError:
        plan = 4716.0
    executed = {}
    for c in db.get_pac_contributions():
        key = str(c['contribution_date'])[:7]
        executed[key] = executed.get(key, 0.0) + float(c['amount_eur'])
    monthly = [{'mese': k, 'previsto': plan, 'eseguito': round(v, 2),
                'percentuale': round(v / plan * 100, 1) if plan else None}
               for k, v in sorted(executed.items())]

    return jsonify({'series': series, 'flows': [{**f, 'date': f['date'].isoformat()} for f in flows],
                    'summary': summary, 'monthly': monthly})


@app.route('/api/pac/<int:contribution_id>', methods=['DELETE'])
def delete_pac(contribution_id):
    ok = db.remove_pac_contribution(contribution_id)
    if ok:
        return jsonify({'status': 'ok', 'id': contribution_id})
    return jsonify({'error': 'Errore rimozione'}), 503


@app.route('/api/favorites', methods=['GET'])
def get_favorites_route():
    """Preferiti personali arricchiti con dati attuali (buy_count, livello, regime)."""
    entries = db.get_favorites()

    etf_analysis = {}
    try:
        dash = _dashboard_cache  # ✅ Usa cache invece di ricaricare file
        for level_key, level_etfs in dash.get('levels', {}).items():
            for etf in level_etfs:
                key = etf.get('isin') or etf.get('ticker') or ''
                if key:
                    etf_analysis[key] = {**etf, 'level': int(level_key)}
    except Exception:
        pass

    result = []
    for entry in entries:
        isin = entry['isin']
        analysis = etf_analysis.get(isin, {})

        buy_count = analysis.get('buy_count')
        level     = analysis.get('level')

        result.append({
            'isin':            isin,
            # Ticker attuale dal dashboard_data (segue i cambi listino, es.
            # WATC.SW -> WATC.PA); quello salvato in etf_favorites è congelato
            # alla data di aggiunta e può essere obsoleto.
            'ticker':          analysis.get('ticker') or entry.get('ticker'),
            'nome':            entry.get('nome') or analysis.get('nome'),
            'note':            entry.get('note'),
            'added_date':      str(entry['added_date']) if entry.get('added_date') else None,
            'buy_count':       buy_count,
            'level':           level,
            'regime':          analysis.get('regime'),
            'price':           analysis.get('price'),
            'pct_1d':          analysis.get('pct_1d'),
            'delta_buy_count': (buy_count - entry['last_buy_count'])
                                if buy_count is not None and entry.get('last_buy_count') is not None else None,
            'delta_level':     (level - entry['last_level'])
                                if level is not None and entry.get('last_level') is not None else None,
        })

    return jsonify({'favorites': result, 'count': len(result)})


@app.route('/api/favorites', methods=['POST'])
def add_favorite_route():
    data   = request.get_json(silent=True) or {}
    isin   = (data.get('isin') or '').strip()
    ticker = (data.get('ticker') or '').strip()
    nome   = (data.get('nome') or '').strip()
    note   = (data.get('note') or '').strip()
    key = isin or ticker
    if not key:
        return jsonify({'error': 'isin o ticker richiesto'}), 400
    ok = db.add_favorite(key, ticker, nome, note)
    if ok:
        return jsonify({'status': 'ok', 'isin': key})
    return jsonify({'error': 'Errore salvataggio'}), 503


@app.route('/api/favorites/<isin>', methods=['DELETE'])
def remove_favorite_route(isin):
    ok = db.remove_favorite(isin)
    if ok:
        return jsonify({'status': 'ok', 'isin': isin})
    return jsonify({'error': 'Errore eliminazione'}), 503


@app.route('/api/portfolio-history/<isin>')
def portfolio_history_route(isin):
    """Storico 30gg con indicatori ETF per un ETF del portafoglio."""
    import pandas as pd
    import math

    isin         = isin.strip().upper()
    days_history = int(request.args.get('days', 30))

    df = db.get_close_by_isin(isin, days=days_history + 60)
    if df.empty or len(df) < 2:
        return jsonify({'isin': isin, 'history': [], 'error': 'Dati storici insufficienti'})

    df = df.reset_index()
    df.columns = ['date', 'close']
    df = df.sort_values('date').reset_index(drop=True)
    prices = df['close'].astype(float)

    df['ema20'] = prices.ewm(span=20, adjust=False).mean()
    df['sma50'] = prices.rolling(window=50, min_periods=1).mean()
    df['dist_ema20'] = (prices - df['ema20']) / df['ema20'] * 100

    delta    = prices.diff()
    avg_gain = delta.clip(lower=0).ewm(com=13, min_periods=14).mean()
    avg_loss = (-delta).clip(lower=0).ewm(com=13, min_periods=14).mean()
    df['rsi14'] = 100 - (100 / (1 + avg_gain / avg_loss.replace(0, float('nan'))))

    df['pct_1g'] = prices.pct_change() * 100
    df['pct_1w'] = prices.pct_change(periods=5) * 100

    def fmt(v, d=2):
        try:
            f = float(v)
            return None if math.isnan(f) or math.isinf(f) else round(f, d)
        except Exception:
            return None

    history = []
    for _, row in df.tail(days_history).iterrows():
        history.append({
            'date':      str(row['date'].date()) if hasattr(row['date'], 'date') else str(row['date'])[:10],
            'price':     fmt(row['close'], 4),
            'pct_1g':    fmt(row['pct_1g']),
            'pct_1w':    fmt(row['pct_1w']),
            'ema20':     fmt(row['ema20'], 4),
            'sma50':     fmt(row['sma50'], 4),
            'dist_ema20': fmt(row['dist_ema20']),
            'rsi14':     fmt(row['rsi14'], 1),
        })

    return jsonify({'isin': isin, 'history': history, 'count': len(history)})


@app.route('/api/db-status')
def db_status_endpoint():
    raw_url  = os.environ.get('DATABASE_URL', '')
    import re
    safe_url = re.sub(r'://([^:]+):([^@]+)@', r'://\1:***@', raw_url) if raw_url else 'NOT SET'
    result   = {'database_url_safe': safe_url, 'timestamp': datetime.now().isoformat()}
    try:
        import psycopg2
        conn = psycopg2.connect(raw_url, sslmode='require', connect_timeout=5)
        conn.close()
        result['connection'] = 'OK'
    except Exception as e:
        result['connection'] = 'ERRORE'
        result['error']      = str(e)
    return jsonify(result)


@app.route('/api/market-regime')
def market_regime_api():
    """Market Regime Dashboard — Risk Score, correlazione, suggested allocation."""
    try:
        from risk import MarketRegimeAnalyzer
        from datetime import datetime

        # Leggi ultimo aggiornamento dashboard
        with open('data/dashboard_data.json', 'r') as f:
            dash = json.load(f)

        # Estrai dati equity e bond dal dashboard_data
        equity_etfs = dash.get('levels', {}).get('1', []) + \
                      dash.get('levels', {}).get('2', []) + \
                      dash.get('levels', {}).get('3', [])

        # Cerca i principali benchmark (equity globale e bond)
        equity_regime = 'LATERALE'
        equity_adx = 15
        equity_rsi = 55
        equity_score = 3

        bond_regime = 'LATERALE'
        bond_adx = 10

        # Ricerca semplice: identifica best proxy di equity e bond
        for etf in equity_etfs:
            nome = etf.get('nome', '').lower()
            if 'vwce' in nome or 'all-world' in nome or 'msci world' in nome:
                equity_regime = etf.get('regime', 'LATERALE')
                equity_adx = etf.get('adx') or 15
                equity_rsi = etf.get('rsi') or 55
                equity_score = etf.get('buy_count', 3)
                break

        for etf in equity_etfs:
            nome = etf.get('nome', '').lower()
            if 'gov' in nome or 'egov' in nome or 'btp' in nome or ('bond' in nome and 'high' not in nome):
                bond_regime = etf.get('regime', 'LATERALE')
                bond_adx = etf.get('adx') or 10
                break

        # TODO: Calcola correlazione rolling da price_history
        # Per ora, correlazione neutrale
        correlation_90 = 0.0

        # Analizza regime
        analyzer = MarketRegimeAnalyzer(
            equity_regime=equity_regime,
            equity_adx=equity_adx,
            equity_rsi=equity_rsi,
            equity_score=equity_score,
            bond_regime=bond_regime,
            bond_adx=bond_adx,
            corr_90=correlation_90
        )

        report = analyzer.generate_regime_report()

        return jsonify({
            'market_regime': report,
            'data_timestamp': dash.get('last_update'),
            'analyzed_at': datetime.now().isoformat()
        })

    except Exception as e:
        import traceback
        return jsonify({
            'error': str(e),
            'traceback': traceback.format_exc()
        }), 500


@app.route('/api/parameters')
def get_parameters():
    """Serve i parametri ETF dal YAML — sempre sincronizzati con il codice."""
    try:
        import yaml
        with open('config/etf_families.yaml', 'r') as f:
            config = yaml.safe_load(f)

        families = config.get('families', {})
        result = {}

        for family_name, params in families.items():
            result[family_name] = {
                'description': params.get('description', ''),
                'rsi_entry_low': params.get('rsi_entry_low'),
                'rsi_entry_high': params.get('rsi_entry_high'),
                'rsi_exit_min': params.get('rsi_exit_min'),
                'rsi_overbought': params.get('rsi_overbought'),
                'adx_entry': params.get('adx_entry'),
                'ema_dist_max': params.get('ema_dist_max'),
                'lateral_band': params.get('lateral_band'),
                'atr_max': params.get('atr_max'),
                'aum_min': params.get('aum_min'),
                'days_above_ema': params.get('days_above_ema'),
                'mm200_filter': params.get('mm200_filter'),
                'l0_drawdown': params.get('l0_drawdown'),
                'l0_rsi_max': params.get('l0_rsi_max'),
                'min_buy_count': params.get('min_buy_count'),
                'ema20_slope_min': params.get('ema20_slope_min'),
                'hold_days_max': params.get('hold_days_max'),
                'sl_initial_pct': params.get('sl_initial_pct'),
                'sl_atr_multiplier': params.get('sl_atr_multiplier'),
                'sl_trailing_trigger': params.get('sl_trailing_trigger'),
                'sl_profit_trigger_pct': params.get('sl_profit_trigger_pct'),
                'sl_trailing_tight_pct': params.get('sl_trailing_tight_pct'),
                'sl_initial_pct_fallback': params.get('sl_initial_pct_fallback'),
                'trailing_gain_threshold': params.get('trailing_gain_threshold'),
                'trailing_base_pct': params.get('trailing_base_pct'),
                'trailing_sensitivity': params.get('trailing_sensitivity'),
                'trailing_min_pct': params.get('trailing_min_pct'),
                # STEP 2 — L1 Hybrid SL + Dynamic SG
                'sl_buffer_wide': params.get('sl_buffer_wide'),
                'sg_target_pct': params.get('sg_target_pct'),
                'sg_floor_pct': params.get('sg_floor_pct'),
                'sg_decay_day': params.get('sg_decay_day'),
                'sg_rsi_exit': params.get('sg_rsi_exit'),
                # L0 Deep Recovery
                'l0_entry': params.get('l0_entry', {}),
            }

        return jsonify({
            'families': result,
            'timestamp': datetime.now().isoformat(),
            'total_families': len(result)
        })

    except Exception as e:
        import traceback
        return jsonify({
            'error': str(e),
            'traceback': traceback.format_exc()
        }), 500


@app.route('/api/download-parameters-pdf')
def download_parameters_pdf():
    """Scarica il PDF dei parametri — sempre sincronizzato con YAML."""
    try:
        pdf_path = 'data/ETF_Monitor_Parametri_Riferimento.pdf'
        if not os.path.exists(pdf_path):
            generate_parameters_pdf(pdf_path)
        return send_file(pdf_path, as_attachment=True, download_name='ETF_Monitor_Parametri_Riferimento.pdf')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/download-complete-documentation')
def download_complete_documentation():
    """Scarica il PDF COMPLETO con documentazione + parametri."""
    try:
        pdf_path = 'data/ETF_Monitor_Documentazione_Completa.pdf'
        if not os.path.exists(pdf_path):
            generate_complete_pdf(pdf_path)
        return send_file(pdf_path, as_attachment=True, download_name='ETF_Monitor_Documentazione_Completa.pdf')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/get-claude-doc')
def get_claude_doc():
    """Carica il CLAUDE.md intero come HTML — visualizzabile nel browser."""
    try:
        # Leggi il CLAUDE.md completo
        with open('CLAUDE.md', 'r', encoding='utf-8') as f:
            content = f.read()

        # Converti Markdown → HTML (usando markdown library)
        try:
            import markdown
            html = markdown.markdown(content, extensions=['tables', 'fenced_code', 'codehilite'])
        except ImportError:
            # Fallback: markdown grezzo convertito a HTML
            import re
            html = content
            html = re.sub(r'^# (.*?)$', r'<h1>\1</h1>', html, flags=re.MULTILINE)
            html = re.sub(r'^## (.*?)$', r'<h2>\1</h2>', html, flags=re.MULTILINE)
            html = re.sub(r'^### (.*?)$', r'<h3>\1</h3>', html, flags=re.MULTILINE)
            html = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', html)
            html = re.sub(r'\*(.*?)\*(?!\*)', r'<i>\1</i>', html)
            html = '<pre>' + html + '</pre>'

        # Restituisci HTML con CSS minimo per la leggibilità
        html_page = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>CLAUDE.md — Documentazione Completa</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #333; background: #f5f5f5; }}
        .container {{ max-width: 900px; margin: 0 auto; padding: 20px; background: white; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
        h1, h2, h3 {{ color: #1a5490; border-bottom: 1px solid #e0e0e0; padding-bottom: 10px; }}
        h1 {{ font-size: 2em; margin-top: 40px; }}
        h2 {{ font-size: 1.5em; margin-top: 30px; }}
        h3 {{ font-size: 1.2em; margin-top: 20px; }}
        pre {{ background: #f0f4f8; padding: 15px; border-radius: 5px; overflow-x: auto; font-size: 0.9em; }}
        code {{ background: #f0f4f8; padding: 2px 6px; border-radius: 3px; font-family: 'Courier New', monospace; }}
        table {{ border-collapse: collapse; width: 100%; margin: 20px 0; }}
        table th, table td {{ border: 1px solid #ddd; padding: 12px; text-align: left; }}
        table th {{ background: #e8eef7; color: #1a5490; font-weight: bold; }}
        table tr:nth-child(even) {{ background: #f9f9f9; }}
        blockquote {{ border-left: 4px solid #1a5490; padding-left: 20px; margin-left: 0; color: #666; }}
        .toc {{ background: #f0f4f8; padding: 20px; border-radius: 5px; margin: 20px 0; }}
        .toc a {{ color: #1a5490; text-decoration: none; }}
        .toc a:hover {{ text-decoration: underline; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>📖 CLAUDE.md — Documentazione Completa del Sistema</h1>
        <p><i>Generato il {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}</i></p>
        <div class="toc">
            <p><b>Naviga il documento:</b></p>
            <ul>
                <li><a href="#regola">Regola Permanente di Sincronizzazione</a></li>
                <li><a href="#concetti">Concetti Fondamentali</a></li>
                <li><a href="#parametri">Parametri Spiegati</a></li>
                <li><a href="#livelli">Schema Livelli</a></li>
                <li><a href="#flusso">Flusso End-to-End</a></li>
                <li><a href="#interazione">Interazione Parametri</a></li>
                <li><a href="#esempio">Esempio SWDA.L</a></li>
                <li><a href="#infrastruttura">Infrastruttura Tecnica</a></li>
            </ul>
        </div>
        {html}
    </div>
</body>
</html>
        """
        return html_page, 200, {'Content-Type': 'text/html; charset=utf-8'}

    except Exception as e:
        return jsonify({'error': f'Errore caricamento CLAUDE.md: {str(e)}'}), 500


def _render_param_table(families, fam_list, rows, extra_width=None):
    """Costruisce una tabella HTML parametri per un gruppo di famiglie, letta
    live da config/etf_families.yaml — non hardcodata, non va mai fuori sync."""
    n = len(fam_list)
    name_w = extra_width or 16
    col_w = (100 - name_w) / max(n, 1)
    html = f'<table class="param-table" style="font-size:0.75em;"><thead><tr><th style="width:{name_w}%">Parametro</th>'
    for fam in fam_list:
        if fam in families:
            label = families[fam].get('description', fam).split(' — ')[0]
            html += f'<th style="width:{col_w:.0f}%">{label}</th>'
    html += '</tr></thead><tbody>'

    for param_name, param_key in rows:
        html += f'<tr><td class="param-name">{param_name}</td>'
        for fam in fam_list:
            if fam not in families:
                continue
            p = families[fam]
            if param_key == 'rsi_entry_low':
                lo, hi = p.get('rsi_entry_low'), p.get('rsi_entry_high')
                val = f"{lo}–{hi}" if lo is not None and hi is not None else '—'
            elif param_key == 'adx_entry':
                val = f"&gt;{p.get('adx_entry')}" if p.get('adx_entry') is not None else '—'
            elif param_key == 'ema_dist_max':
                v = p.get('ema_dist_max')
                val = f"{v:.1f}%" if v is not None else '—'  # già in %, non moltiplicare
            elif param_key == 'ema20_slope_min':
                v = p.get('ema20_slope_min')
                val = f"{v:.1f}%" if v is not None else '—'  # già in %, non moltiplicare
            elif param_key == 'min_buy_count':
                v = p.get('min_buy_count')
                val = f"{v}/7" if v is not None else '—'  # 7 condizioni totali per tutte le famiglie
            elif param_key == 'mm200_filter':
                val = '✓ Sì' if p.get('mm200_filter') else '✗ No'
            elif param_key == 'l0_drawdown':
                v = p.get('l0_drawdown')
                val = f"{v}%" if v is not None else '—'
            elif param_key == 'l0_rsi_max':
                v = p.get('l0_rsi_max')
                val = str(v) if v is not None else '—'
            elif param_key == 'hold_days_max':
                v = p.get('hold_days_max')
                val = f"<strong style=\"color:#ff8c00;\">{v}gg</strong>" if v else '—'
            else:
                v = p.get(param_key)
                val = str(v) if v is not None else '—'
            html += f'<td>{val}</td>'
        html += '</tr>'
    html += '</tbody></table>'
    return html


@app.route('/api/parameters-tables-html')
def get_parameters_tables_html():
    """Genera le tabelle HTML parametri dinamicamente da YAML — 100% sincronizzate.

    Sostituisce le tabelle statiche che c'erano prima in dashboard.html (rimaste
    indietro rispetto al codice reale: min_buy_count mostrava ancora 5/6-6/6
    invece di 7/7, dist/slope erano moltiplicati per 100 nonostante il YAML li
    memorizzi già in %). Qui i valori si leggono live dal file, quindi non
    possono più andare fuori sincrono — coerente con la regola di
    sincronizzazione del progetto (vedi CLAUDE.md).
    """
    try:
        import yaml
        with open('config/etf_families.yaml', 'r') as f:
            config = yaml.safe_load(f)

        families = config.get('families', {})

        equity_commodity = ['equity_sviluppati', 'mercati_emergenti', 'settoriali_growth',
                            'settoriali_difensivi', 'commodities', 'metalli_industriali']
        bond_other = ['bond_governativi', 'bond_corp_hy_em', 'oro_metalli_preziosi',
                      'real_estate_reit', 'inflation_linked', 'monetario_liquidita']
        crypto_leva = ['crypto_digital_assets', 'leva_single_stock', 'private_equity_buffer']

        base_rows = [
            ('RSI Entry Range', 'rsi_entry_low'), ('ADX Min', 'adx_entry'),
            ('Dist. EMA20 Max', 'ema_dist_max'), ('Giorni Sopra EMA20', 'days_above_ema'),
            ('EMA20 Slope Min', 'ema20_slope_min'), ('Min Buy Count', 'min_buy_count'),
            ('SMA200 Filter', 'mm200_filter'), ('L0 Drawdown', 'l0_drawdown'), ('L0 RSI Max', 'l0_rsi_max'),
        ]

        html_part1 = _render_param_table(families, equity_commodity, base_rows)
        html_part2 = _render_param_table(families, bond_other, base_rows)
        html_part3 = _render_param_table(families, crypto_leva, base_rows + [('Hold Max Days', 'hold_days_max')], extra_width=20)

        return jsonify({
            'tables_html': html_part1,
            'tables_html_part2': html_part2,
            'tables_html_part3': html_part3,
            'note': 'Tabelle generate dinamicamente da config/etf_families.yaml',
            'timestamp': datetime.now().isoformat()
        })

    except Exception as e:
        import traceback
        return jsonify({'error': str(e), 'traceback': traceback.format_exc()}), 500


if __name__ == '__main__':
    os.makedirs('data', exist_ok=True)

    # Genera PDF all'avvio (sincronizzati con YAML)
    try:
        generate_parameters_pdf('data/ETF_Monitor_Parametri_Riferimento.pdf')
        generate_complete_pdf('data/ETF_Monitor_Documentazione_Completa.pdf')
        print("✅ PDF generati all'avvio (parametri + documentazione completa)")
    except Exception as e:
        print(f"⚠️ Errore generazione PDF: {e}")

    if not os.path.exists('data/dashboard_data.json'):
        with open('data/dashboard_data.json', 'w') as f:
            json.dump({
                'last_update': datetime.now().isoformat(),
                'summary': {'total_etfs': 0, 'l0_count': 0, 'l1_count': 0,
                            'l2_count': 0, 'l3_count': 0},
                'levels': {'0': [], '1': [], '2': [], '3': []},
                'categories': {}
            }, f)
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
