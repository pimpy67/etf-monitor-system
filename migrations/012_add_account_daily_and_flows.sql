-- 012 — Import estratti Directa: snapshot giornaliero del conto e movimenti di cassa.
-- Alimentato da POST /api/pac/import (file "PatrimonioTotale_*.csv").
-- Gli ordini PAC finiscono in etf_pac_contributions (source='directa_import').

CREATE TABLE IF NOT EXISTS etf_account_daily (
    date          DATE PRIMARY KEY,
    liquidita     NUMERIC(14,2) NOT NULL DEFAULT 0,
    portafoglio   NUMERIC(14,2) NOT NULL DEFAULT 0,
    patrimonio    NUMERIC(14,2) NOT NULL DEFAULT 0,
    imported_at   TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS etf_account_flows (
    id           SERIAL PRIMARY KEY,
    flow_date    DATE NOT NULL,
    description  TEXT NOT NULL,
    amount       NUMERIC(14,2) NOT NULL,
    kind         TEXT NOT NULL,
    UNIQUE (flow_date, description, amount)
);
