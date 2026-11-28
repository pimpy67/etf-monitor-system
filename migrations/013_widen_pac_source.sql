-- 013 — La colonna source dei versamenti PAC era VARCHAR(10): troppo corta per 'directa_import'.
ALTER TABLE etf_pac_contributions ALTER COLUMN source TYPE VARCHAR(30);
