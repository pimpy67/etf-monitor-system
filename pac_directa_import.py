"""Import degli estratti Directa per il monitoraggio PAC.

Due file, esportati dal conto (Directa > Ordini e Patrimonio):
- Ordini_<conto>_<data>.csv : storico ordini (eseguiti, in corso, annullati)
- PatrimonioTotale_<conto>_<data>.csv : patrimonio giornaliero + movimenti (versamenti, bolli)

Regola PAC: ordine di acquisto eseguito, a limite, su uno degli ETF del piano,
inserito in prossimità dei giorni di piano (1, 8, 15, 23). Tutto il resto è "extra".
"""
import csv
import datetime as dt
import io
import re

PAC_TICKERS = {"GOAI", "DAPP", "GBSE", "XMAE", "VWCE", "GAGG", "HLT"}
# Ticker dei prezzi nel database (etf_price_history) per ciascun ticker del PAC
PAC_PRICE_TICKER = {"LU1861132840": "GOAI.PA", "IE00BMDKNW35": "DAPP.MI", "JE00B8DFY052": "GBSE.MI",
                    "IE000VXC51U5": "XMAE.MI", "IE00BK5BQT80": "VWCE.MI", "LU1437024729": "GAGG.MI",
                    "LU1834986900": "HLT.PA"}  # chiave: ISIN (il ticker salvato può avere suffisso vecchio)
PAC_DAYS = (1, 8, 15, 23)
PAC_DAY_TOLERANCE = 2


def _num(s):
    s = (s or "").strip().replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _read(content):
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig", errors="replace")
    return list(csv.reader(io.StringIO(content), delimiter=";"))


def parse_orders(content):
    """Restituisce la lista degli ordini con flag pac. Chiave: numero ordine."""
    rows = _read(content)
    header_idx = next((i for i, r in enumerate(rows) if r and r[0].strip() == "Strumento"), None)
    if header_idx is None:
        raise ValueError("File ordini non riconosciuto: intestazione 'Strumento' assente")
    orders = []
    for r in rows[header_idx + 1:]:
        if len(r) < 14 or not r[12].strip() or not r[13].strip():
            continue
        ticker = r[1].strip()
        placed = dt.datetime.strptime(r[12].strip(), "%d/%m/%Y %H:%M:%S")
        side = "BUY" if r[4].strip().lower() == "buy" else "SELL"
        status = r[5].strip()
        order_type = r[9].strip()
        qty_exec = _num(r[6])
        avg = _num(r[8])
        is_pac = (
            side == "BUY" and status == "Eseguito" and order_type == "Limite"
            and ticker in PAC_TICKERS
            and any(abs(placed.day - d) <= PAC_DAY_TOLERANCE for d in PAC_DAYS)
        )
        orders.append({
            "order_id": r[13].strip(),
            "placed_at": placed,
            "name": r[0].strip(),
            "ticker": ticker,
            "isin": r[2].strip(),
            "side": side,
            "qty_ordered": _num(r[3]),
            "qty_executed": qty_exec,
            "limit_price": _num(r[7]),
            "avg_price": avg,
            "order_type": order_type,
            "status": status,
            "is_pac": is_pac,
            "amount_eur": round(qty_exec * avg, 2),
        })
    return orders


def parse_account(content):
    """Restituisce (snapshot giornalieri, movimenti). Esclude l'ultima riga provvisoria se duplicata."""
    rows = _read(content)
    daily = {}
    flows = []
    for r in rows:
        if len(r) >= 6 and r[0].count("/") == 2 and r[0] != "Data":
            try:
                d = dt.datetime.strptime(r[0].strip(), "%m/%d/%y").date()
            except ValueError:
                d = None
            if d is not None:
                daily[d] = {"liquidita": _num(r[1]), "portafoglio": _num(r[4]), "patrimonio": _num(r[5])}
        if len(r) >= 10 and r[8].count("/") == 2:
            try:
                d = dt.datetime.strptime(r[8].strip(), "%m/%d/%y").date()
            except ValueError:
                continue
            desc = r[9].strip()
            amount = _num(r[10]) if len(r) > 10 else 0.0
            kind = None
            low = desc.lower()
            if "conf" in low or "bonifico" in low:
                kind = "VERSAMENTO"
            elif "prelievo" in low:
                kind = "PRELIEVO"
            elif "bollo" in low or "commissione" in low:
                kind = "COSTO"
            flows.append({"date": d, "description": desc, "amount": amount, "kind": kind or "ALTRO"})
    snapshots = [{"date": d, **v} for d, v in sorted(daily.items())]
    return snapshots, flows


def summarize_orders(orders):
    pac = [o for o in orders if o["is_pac"]]
    extra = [o for o in orders if o["status"] == "Eseguito" and not o["is_pac"]]
    return {
        "pac_orders": len(pac),
        "pac_cost": round(sum(o["amount_eur"] for o in pac), 2),
        "extra_buy": round(sum(o["amount_eur"] for o in extra if o["side"] == "BUY"), 2),
        "extra_sell": round(sum(o["amount_eur"] for o in extra if o["side"] == "SELL"), 2),
    }


if __name__ == "__main__":
    import sys
    orders = parse_orders(open(sys.argv[1], "rb").read())
    snaps, flows = parse_account(open(sys.argv[2], "rb").read())
    print("ordini:", len(orders), "| PAC:", summarize_orders(orders))
    print("giorni patrimonio:", len(snaps), "| ultimo:", snaps[-1])
    print("movimenti:", [(f["date"].isoformat(), f["kind"], f["amount"]) for f in flows])
