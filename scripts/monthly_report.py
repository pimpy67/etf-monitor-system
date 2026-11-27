#!/usr/bin/env python3
"""
monthly_report.py — report di efficacia del sistema (sola lettura sul DB).

Esegue query di SOLA LETTURA e stampa un report Markdown su stdout:
  1. Portafoglio reale L0/L1 (chiuse + aperte) vs VWCE sullo stesso periodo
  2. PAC: rendimento reale dei versamenti vs VWCE-only (stessi importi/date)
  3. Shadow monitor: win rate, media, N chiuse vs soglia N>=30
  4. Salute dati: ticker aggiornati, fermi, mancanti rispetto al giorno prima

Uso (sulla VPS, dentro il container che ha DATABASE_URL):
  docker exec -i etf_monitor_system-app-1 python3 - < scripts/monthly_report.py

Assunzioni (modificabili sotto):
  - commissioni Directa 5 € acquisto + 5 € vendita per trade L0/L1
  - tassa 26% sulla plusvalenza lorda (senza compensazione minus/plus)
  - rendimenti shadow = gross_pct_gain registrato dal monitor (senza costi)
"""
import os
import datetime as dt

import psycopg2

VWCE_ISIN = "IE00BK5BQT80"
FEE_BUY = 5.0
FEE_SELL = 5.0
TAX_RATE = 0.26
N_MIN = 30  # soglia di significatività concordata nel progetto

today = dt.date.today()
first_of_month = today.replace(day=1)

conn = psycopg2.connect(os.environ["DATABASE_URL"])
cur = conn.cursor()


def q(sql, args=()):
    cur.execute(sql, args)
    return cur.fetchall()


def last_close(isin):
    r = q("SELECT close, date FROM etf_price_history WHERE isin=%s "
          "ORDER BY date DESC LIMIT 1", (isin,))
    return (float(r[0][0]), r[0][1]) if r else (None, None)


def close_on(isin, day):
    r = q("SELECT close FROM etf_price_history WHERE isin=%s AND date<=%s "
          "ORDER BY date DESC LIMIT 1", (isin, day))
    return float(r[0][0]) if r else None


def pct(a, b):
    return (a / b - 1.0) * 100.0 if a is not None and b else None


def fmt(x, suffix="%", digits=2):
    return "n/d" if x is None else f"{x:+.{digits}f}{suffix}"


out = []
p = out.append

p(f"# Report di efficacia — {today.isoformat()}")
p("")
p("Sola lettura dal DB. Assunzioni: commissioni 5 € + 5 €, tassa 26% sulla plusvalenza "
  "lorda (senza compensazione), rendimenti shadow senza costi.")
p("")

# ---------------------------------------------------------------- 1. Portafoglio reale
p("## 1. Portafoglio reale L0/L1 vs VWCE")
p("")
rows = q("""
    SELECT isin, fund_name, entry_date, entry_price, exit_date, exit_price, shares,
           COALESCE(portfolio_type, portafoglio) AS sleeve, status, stop_loss_inserted
    FROM etf_portfolio_entries ORDER BY entry_date
""")
closed_rows, active_rows, incomplete, below_stop = [], [], [], []
for r in rows:
    isin, name, ed, ep, xd, xp, sh, sleeve, status, stop = r
    if status == "active":
        px, px_date = last_close(isin)
        if stop is not None and px is not None and px < float(stop):
            below_stop.append(f"{name} — ultimo {px:.2f} < stop registrato {float(stop):.2f} "
                              f"(dato del {px_date})")
    if ep is None or sh is None:
        incomplete.append(f"{name} ({ed}, status={status}, quote={'n/d' if sh is None else sh})")
        continue
    ep, sh = float(ep), float(sh)
    if status == "exited" and xp is not None:
        xp = float(xp)
        gross = sh * (xp - ep)
        fees = FEE_BUY + FEE_SELL
        tax = TAX_RATE * max(0.0, gross - fees)
        net = gross - fees - tax
        invested = sh * ep
        bench = pct(close_on(VWCE_ISIN, xd), close_on(VWCE_ISIN, ed))
        closed_rows.append(dict(name=name, sleeve=sleeve, ed=ed, xd=xd,
                                gross_pct=pct(xp, ep), net_pct=net / invested * 100,
                                net_eur=net, bench_pct=bench))
    elif status == "active":
        px, px_date = last_close(isin)
        active_rows.append(dict(name=name, sleeve=sleeve, ed=ed,
                                unreal_pct=pct(px, ep),
                                unreal_eur=(sh * (px - ep)) if px else None,
                                bench_pct=pct(close_on(VWCE_ISIN, px_date or today),
                                              close_on(VWCE_ISIN, ed))))

p(f"**Posizioni chiuse: {len(closed_rows)}** | **Aperte: {len(active_rows)}**")
if below_stop:
    p("")
    p("> 🚨 **Posizioni attive sotto lo stop registrato** (verificare subito su Directa; "
      "il DB non registra un'uscita): " + " | ".join(below_stop))
if incomplete:
    p("")
    p("> ⚠️ Posizioni attive escluse dai calcoli per prezzo o quote mancanti: " + "; ".join(incomplete))
p("")
if closed_rows:
    p("| Sleeve | Nome | Entrata | Uscita | Netto % | Netto € | VWCE stesso periodo | Extra vs VWCE |")
    p("|---|---|---|---|---:|---:|---:|---:|")
    for c in closed_rows:
        extra = (c["net_pct"] - c["bench_pct"]) if c["bench_pct"] is not None else None
        p(f"| {c['sleeve']} | {c['name'][:40]} | {c['ed']} | {c['xd']} | "
          f"{fmt(c['net_pct'])} | {c['net_eur']:+.2f} € | {fmt(c['bench_pct'])} | {fmt(extra)} |")
    n_win = sum(1 for c in closed_rows if c["net_pct"] > 0)
    total_net = sum(c["net_eur"] for c in closed_rows)
    p("")
    p(f"Vincenti netto: {n_win}/{len(closed_rows)} | Totale netto realizzato: {total_net:+.2f} €")
    p("")
    p(f"> Campione: {len(closed_rows)} chiuse, soglia N≥{N_MIN}: "
      f"{'raggiunta' if len(closed_rows) >= N_MIN else 'NON raggiunta — risultato non conclusivo'}.")
else:
    p("Nessuna posizione chiusa.")
p("")
if active_rows:
    p("**Aperte (mark-to-market, ultimo prezzo disponibile):**")
    p("")
    p("| Sleeve | Nome | Entrata | Non realizzato % | Non realizzato € | VWCE stesso periodo |")
    p("|---|---|---|---:|---:|---:|")
    for a in active_rows:
        eur = "n/d" if a["unreal_eur"] is None else f"{a['unreal_eur']:+.2f} €"
        p(f"| {a['sleeve']} | {a['name'][:40]} | {a['ed']} | {fmt(a['unreal_pct'])} | "
          f"{eur} | {fmt(a['bench_pct'])} |")
p("")

# ---------------------------------------------------------------- 2. PAC
p("## 2. PAC: versamenti reali vs VWCE-only")
p("")
pac = q("""
    SELECT isin, ticker, contribution_date, amount_eur, fee_eur, shares, source
    FROM etf_pac_contributions ORDER BY contribution_date
""")
if pac:
    invested = sum(float(r[3]) + float(r[4]) for r in pac)
    by_src = {}
    for r in pac:
        by_src[r[6]] = by_src.get(r[6], 0) + 1
    month_rows = [r for r in pac if r[2] >= first_of_month]
    month_amt = sum(float(r[3]) + float(r[4]) for r in month_rows)

    # valore attuale per ISIN
    shares_by_isin = {}
    for r in pac:
        shares_by_isin[r[0]] = shares_by_isin.get(r[0], 0.0) + float(r[5])
    value = 0.0
    for isin, sh in shares_by_isin.items():
        px, _ = last_close(isin)
        if px is None:
            p(f"> ⚠️ Nessun prezzo recente per {isin}: valore sottostimato.")
        else:
            value += sh * px

    # benchmark: stessi importi, tutti in VWCE alla data del versamento
    vwce_last, _ = last_close(VWCE_ISIN)
    bench_shares = 0.0
    for r in pac:
        px = close_on(VWCE_ISIN, r[2])
        if px:
            bench_shares += (float(r[3]) + float(r[4])) / px
    bench_value = bench_shares * vwce_last if vwce_last else None

    p(f"- Versamenti registrati: **{len(pac)}** (per fonte: "
      + ", ".join(f"{k}={v}" for k, v in by_src.items()) + ")")
    p(f"- Investito totale (incl. commissioni): **{invested:,.2f} €**")
    p(f"- Valore attuale PAC: **{value:,.2f} €** → rendimento **{fmt(pct(value, invested))}**")
    p(f"- Benchmark VWCE-only (stessi importi/date): **{'n/d' if bench_value is None else f'{bench_value:,.2f} €'}** "
      f"→ rendimento **{fmt(pct(bench_value, invested))}**")
    p(f"- Versamenti questo mese: {len(month_rows)} per {month_amt:,.2f} €")
    p("")
    p("> ⚠️ Le righe con `source='auto'` sono generate dal monitor dai piani in `etf_pac_plan`, "
      "non da esecuzioni confermate. Il piano attivo include più ETF di quelli confermati il 02/09 "
      "(VWCE + GAGG). Il confronto è valido solo se i versamenti sono stati eseguiti davvero.")
else:
    p("Nessun versamento PAC registrato.")
p("")

# ---------------------------------------------------------------- 3. Shadow
p("## 3. Shadow monitor (solo posizioni chiuse)")
p("")
sh_rows = q("""
    SELECT model_name,
           COUNT(*) FILTER (WHERE status='open') AS open_n,
           COUNT(*) FILTER (WHERE status<>'open' AND exit_reason IS DISTINCT FROM 'PROMOTED') AS closed_n,
           COUNT(*) FILTER (WHERE status<>'open' AND exit_reason IS DISTINCT FROM 'PROMOTED'
                            AND gross_pct_gain>0) AS wins,
           AVG(gross_pct_gain) FILTER (WHERE status<>'open' AND exit_reason IS DISTINCT FROM 'PROMOTED') AS avg_gain,
           SUM(gross_pct_gain) FILTER (WHERE status<>'open' AND exit_reason IS DISTINCT FROM 'PROMOTED') AS sum_gain
    FROM etf_shadow_positions GROUP BY model_name ORDER BY model_name
""")
p("| Modello | Aperte | Chiuse | Vincite | Win % | Media % | Somma % | N≥30? |")
p("|---|---:|---:|---:|---:|---:|---:|:---:|")
for m, o, c, w, avg, s in sh_rows:
    win_pct = (w / c * 100) if c else None
    p(f"| {m} | {o} | {c} | {w} | {'n/d' if win_pct is None else f'{win_pct:.1f}%'} | "
      f"{fmt(float(avg) if avg is not None else None)} | "
      f"{fmt(float(s) if s is not None else None)} | {'sì' if c >= N_MIN else 'no'} |")
p("")
p("> Esclude le chiusure amministrative `PROMOTED` (non sono uscite di mercato). "
  "Somma % = somma semplice dei rendimenti lordi, non composta. Nessun modello deve essere "
  "letto come risultato finché non supera N≥30 chiuse.")
p("")

# ---------------------------------------------------------------- 4. Salute dati
p("## 4. Salute dati")
p("")
daily = q("""
    SELECT date, COUNT(DISTINCT ticker) FROM etf_price_history
    WHERE date >= %s GROUP BY date ORDER BY date DESC LIMIT 2
""", (today - dt.timedelta(days=14),))
total = q("SELECT COUNT(DISTINCT ticker) FROM etf_price_history")[0][0]
stale = q("""
    SELECT COUNT(*) FROM (SELECT ticker, MAX(date) d FROM etf_price_history
                          GROUP BY ticker) x WHERE d < %s
""", (today - dt.timedelta(days=3),))[0][0]
if len(daily) >= 1:
    last_d, last_n = daily[0]
    p(f"- Ultimo giorno con dati: **{last_d}** → {last_n} ticker su {total} totali")
if len(daily) >= 2:
    p(f"- Giorno precedente: {daily[1][0]} → {daily[1][1]} ticker")
p(f"- Ticker fermi da oltre 3 giorni: **{stale}**")
p("")
p("> Il report non sostituisce il controllo di salute del monitor: un calo di ticker "
  "giornalieri va verificato nei log.")

cur.close()
conn.close()
print("\n".join(out))
