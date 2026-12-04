# Backtest dicembre 2026 — riepilogo esperimenti

Risultati di tre batch di backtest sull'ingresso/uscita L1 (famiglia `equity_sviluppati`),
eseguiti sul dataset congelato (batch 2026-08-07), più un test multi-finestra per anno
su quattro famiglie.

File di origine: `bt_summary.json`, `exit_summary.json`, `ma_summary.json` (+ log `bt.log`,
`exit.log`, `ma.log`). Script in `scripts/`: `bt_variants.py`, `bt_engine.py`, `bt_engine2.py`,
`bt_exit.py`, `bt_ma.py`, `run_multiwindow.py`. Dati in `data/`: `frozen_all.csv` (export di
`etf_price_history_frozen`, 219.268 righe) e `ticker_family.csv` (mappa ticker→famiglia).
I file `multiwindow_results.json` e `multiwindow_run.log` contengono l'output del test
multi-finestra.

> Nota: `bt_variants.py` e `bt_engine*.py` hanno ancora alcuni percorsi assoluti verso la
> scratchpad (`/private/tmp/...`) per i file di output dei batch originali. Il test
> multi-finestra non li usa.

## Contesto di produzione

- Sia la baseline di produzione M0 sia la variante M2 includono già `use_smart_6_7_macd: true`
  per `equity_sviluppati` (`config/etf_families.yaml`, riga 32). Quindi la regola 6/7 con MACD
  obbligatorio è parte della baseline, non una modifica introdotta da M2.
- Le simulazioni in `bt_engine2.py` usano `require_macd=True`, cioè lo stesso vincolo sul MACD.
- Verifica in sola lettura sulla VPS (2026-12-04): GLUX.PA e CACC.PA risultano in L1 con
  buy_count 7, promossi da 6/7 dalla regola smart, con "Spazio residuo" mancante.

## Periodi

- **IN (in-sample):** 2023-08-05 → 2025-08-05
- **OUT (out-of-sample):** 2025-08-05 → 2026-08-07
- Costi e tasse: `apply_costs_and_tax` in `bt_engine2.py` (costi Directa fissi, 26% sulle plusvalenze).
- I batch dei summary usano un unico taglio IN/OUT. Il test per anno è descritto nella sezione dedicata più sotto.

## Definizioni varianti (verificate nel codice)

**Ingresso (gruppo `bt`)** — tutte partono dalla baseline di produzione (`make_analyzer('V0_baseline')`):

| Variante | Modifica |
|---|---|
| V0 | Baseline: parametri di produzione |
| V1 `sma200_12` | `mm200_distance_max = 12.0` (il nome dice "sma200", ma il parametro è la distanza massima da SMA200, non un periodo) |
| V3 `res_breakout` | Spazio residuo: bypass se Close > massimo High degli ultimi 30 giorni (escluso oggi) e ADX > 20 |
| V4 `space_1_5` | `min_reward_pct = 0.015` (1,5%) per lo spazio residuo |

**Uscita (gruppo `exit`)** — ingresso di baseline, cambia solo lo stop (`variant_sl` in `bt_engine2.py`):

| Variante | Regola |
|---|---|
| V0 | Baseline: `calculate_sl_suggerito_l1` (produzione) |
| U1 | Sotto +2% di profitto come V0; da +2% trailing = close − 2,2 × ATR14, mai sotto lo stop precedente |
| U2 | Sotto +6% stop = EMA20 − buffer (con la regola V0 sotto +2%); da +6% torna alla regola V0 |

**Medie mobili (gruppo `ma`)** — stesso modello della baseline, cambia solo i periodi:

| Variante | Modifica |
|---|---|
| M0 | Baseline: EMA20 / SMA50 / SMA200 (produzione) |
| M1 | `ema20_period = 10`, `sma200_period = 100` (SMA50 invariata) |
| M2 | `ema20_period = 30`, `sma50_period = 100` (SMA200 invariata) |

> Nota: il testo incollato descriveva M2 come "EMA30 / SMA100 / SMA200" e M1 come "10/50/100".
> Il codice dice invece: M2 = EMA30 / SMA50→100 / SMA200 invariata; M1 = EMA10 / SMA50 invariata / SMA200→100.

## Tabella riepilogativa

| Gruppo | Variante | IN: N / WR / PF / P&L € | OUT: N / WR / PF / P&L € |
|---|---|---|---|
| bt | V0 | 115 / 60,0% / 2,43 / +25.404 | 66 / 47,0% / 1,33 / +4.252 |
| bt | V1 | 169 / 58,6% / 2,23 / +30.858 | 108 / 47,2% / 1,18 / +3.572 |
| bt | V3 | 223 / 62,3% / 2,67 / +51.011 | 93 / 48,4% / 1,16 / +2.884 |
| bt | V4 | 229 / 54,1% / 1,85 / +33.438 | 103 / 44,7% / 1,02 / +454 |
| exit | V0 | 124 / 59,7% / 1,85 / +13.490 | 74 / 44,6% / 1,20 / +2.663 |
| exit | U1 | 129 / 58,1% / 1,20 / +3.235 | 93 / 55,9% / 1,07 / +938 |
| exit | U2 | 121 / 55,4% / 2,27 / +22.465 | 70 / 40,0% / 1,08 / +1.215 |
| ma | M0 | 124 / 59,7% / 1,85 / +13.490 | 74 / 44,6% / 1,20 / +2.663 |
| ma | M1 | 245 / 58,0% / 1,78 / +24.169 | 155 / 47,7% / 1,33 / +8.202 |
| ma | M2 | 171 / 53,8% / 1,66 / +14.854 | 84 / 60,7% / 2,02 / +10.338 |

Nota: M0 e exit-V0 hanno numeri identici (stessa baseline eseguita due volte).

## Trade a fine periodo

- **M2:** 275 trade totali (255 chiusi, 20 aperti). Dei 20 aperti, 19 in guadagno, 1 in perdita,
  rendimento medio non realizzato +4,25%.
- **M0:** 212 trade totali (198 chiusi, 14 aperti).
- **M1:** 435 trade totali (400 chiusi, 35 aperti).

## Test multi-finestra per anno (M0 vs M2)

Script: `scripts/run_multiwindow.py`. Una simulazione per ticker e variante sull'intero periodo
(da 2022-03-01 a 2026-08-07), con i trade assegnati all'anno della data d'ingresso.
Parametri: M0 = baseline di produzione; M2 = EMA30, SMA50→100, SMA200 invariata.
Costi e tasse come sopra (`metrics()` in `bt_variants.py`).

### equity_sviluppati

| Anno | Var | N | WR % | PF | Max DD € | P&L € |
|---|---|---|---|---|---|---|
| 2022 | M0 | 57 | 22,8 | 0,23 | 16.258 | −13.816 |
| 2022 | M2 | 7 | 28,6 | 1,11 | 2.051 | +215 |
| 2023 | M0 | 53 | 41,5 | 1,10 | 7.631 | +1.036 |
| 2023 | M2 | 100 | 50,0 | 1,27 | 5.165 | +3.644 |
| 2024 | M0 | 62 | 56,5 | 1,20 | 3.291 | +1.552 |
| 2024 | M2 | 82 | 54,9 | 1,23 | 6.852 | +2.602 |
| 2025–26 | M0 | 125 | 52,0 | 1,60 | 3.868 | +12.517 |
| 2025–26 | M2 | 155 | 61,3 | 2,60 | 3.427 | +26.098 |

Il 2022 ha dati utili solo da fine novembre (la SMA200 richiede lo storico), quindi M0 e M2
hanno pochissimi trade in quell'anno.

### Altre famiglie

- `settoriali_growth`: 9 ticker, 0 trade in tutte le finestre (M0 e M2).
- `settoriali_difensivi`: 4 ticker, 0 trade.
- `mercati_emergenti`: 22 ticker, 0 trade per M0; per M2 3 trade nel 2022, tutti in perdita.

Con così pochi ticker e trade non si può valutare il comportamento di queste famiglie.

### Lettura e criterio

- Per profit factor, M2 supera M0 in 4 anni su 4. Il margine nel 2024 è minimo (1,23 contro 1,20),
  con drawdown doppio (6.852 € contro 3.291 €).
- Il 2022 si basa su 7 trade di M2. Il dato dice poco sul bear market in sé.
- Il 2025–26 vale più della metà del P&L totale di M2.

**Limiti metodologici da tenere presenti:**
- **Selection bias:** M2 è stata scelta confrontando varianti sugli stessi dati 2023–2026. Il test
  multi-finestra non è indipendente da quella scelta.
- **Campione ridotto delle altre famiglie:** nessuna conclusione possibile su `settoriali_growth`,
  `settoriali_difensivi`, `mercati_emergenti`.
- **Drawdown in €** non normalizzati: non confrontabili tra varianti con numero di trade diverso.
- **M0 non coincide con la baseline dei summary precedenti** perché il periodo di simulazione è diverso.
  I due set di numeri non sono confrontabili direttamente.

## Decisione

**Produzione invariata: si mantiene la baseline 20/50/200 (M0).** M2 non viene promossa su
`equity_sviluppati`. Il risultato va considerato un'indicazione da verificare su dati non ancora
usati per la scelta (forward o un periodo storico diverso), non una conferma.

## Limiti

- Tutti i risultati usano lo stesso dataset congelato (batch 2026-08-07) e lo stesso periodo.
- Il numero di trade per anno su `equity_sviluppati` è sufficiente per una lettura, ma le altre
  famiglie non sono valutabili.
- Campione OUT piccolo per M2 nei batch precedenti (84 trade) e per U1/U2 (70–93).
- Nessuna variante è stata promossa in produzione.
