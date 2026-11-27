"""
alerts.py - Notifiche email ETF Monitor
=========================================
Solo 2 email, per scelta esplicita dell'utente (2026-09-05 — sostituisce le
~10 email precedenti: digest giornaliero portafoglio, avvicinamento TP,
ingressi ombra individuali per modello, digest mensile Shadow, segnali
operativi L1):

  1. send_new_entries          → nuovi ingressi REALI in L1 (+ L0) — l'unica
                                  email "serve un'azione adesso". Tutto il
                                  resto (SL/TP aggiornati, avvicinamento TP)
                                  si legge dal banner "Cosa devo fare oggi"
                                  della dashboard, non più via email.
  2. send_weekly_shadow_digest → ogni sabato (run principale): quanti/quali
                                  ETF sono entrati nei vari Shadow Monitor
                                  quella settimana + tabella di TUTTE le
                                  posizioni ombra aperte con performance dalla
                                  data di ingresso (+ totali) + archivio di
                                  tutte le uscite con giorni di permanenza e
                                  performance (+ totali).

send_health_report resta come funzione dormiente (già scritta, mai chiamata
dal ciclo principale prima d'ora) — non toccata, fuori dallo scopo di questa
richiesta.
"""
from datetime import datetime, timedelta
import os

try:
    import resend as _resend
    RESEND_AVAILABLE = True
except ImportError:
    RESEND_AVAILABLE = False

_BODY_STYLE = 'font-family:Arial,sans-serif;max-width:680px;margin:0 auto;background:#f0f2f5;'
_FOOTER = '<div style="padding:12px;background:#333;color:#999;text-align:center;font-size:12px">ETF Monitor · {ts}</div>'


class AlertSystem:

    def __init__(self, sender_email=None, sender_password=None, recipient_email=None):
        self.sender_email    = sender_email    or os.getenv('EMAIL_SENDER', 'onboarding@resend.dev')
        self.recipient_email = recipient_email or os.getenv('EMAIL_RECIPIENT', 'andreapavan67@gmail.com')
        self.resend_api_key  = os.getenv('RESEND_API_KEY', '')
        if RESEND_AVAILABLE and self.resend_api_key:
            _resend.api_key = self.resend_api_key

    def _send_email(self, subject: str, body_html: str) -> bool:
        if not RESEND_AVAILABLE:
            print(f'⚠️  Resend non disponibile — {subject}'); return False
        if not self.resend_api_key:
            print(f'⚠️  RESEND_API_KEY mancante — {subject}'); return False
        try:
            _resend.Emails.send({
                'from': f'ETF Monitor <{self.sender_email}>',
                'to':   [self.recipient_email],
                'subject': subject,
                'html': body_html,
            })
            print(f'✅ Email inviata: {subject}')
            return True
        except Exception as e:
            print(f'❌ Errore email: {e}'); return False

    # ── 1. Nuovi ingressi REALI ───────────────────────────────────────────
    def send_new_entries(self, new_l1: list, new_l0: list = None) -> bool:
        """Una email con tutti i nuovi ingressi in L1 (e opzionalmente L0)."""
        today = datetime.now().strftime('%d/%m/%Y')
        n1, n0 = len(new_l1), len(new_l0 or [])
        parts = []
        if n1: parts.append(f'{n1} nuovo{"i" if n1 > 1 else ""} in L1')
        if n0: parts.append(f'{n0} in L0')
        subject = f'🟢 {" · ".join(parts)} — {today}'

        # ── Sezione L1 ────────────────────────────────────────────────────
        l1_rows = ''
        for i, f in enumerate(new_l1):
            rsi   = f.get('rsi')
            adx   = f.get('adx')
            bc    = f.get('buy_count', 6)
            price = f.get('price')
            sma200 = f.get('sma200')
            regime = '🟢 Rialzista' if (price and sma200 and price > sma200) else ('🔴 Ribassista' if sma200 else '—')
            bg    = '#f9f9f9' if i % 2 else 'white'
            _link = f'https://etf.andreapavan.tech/?isin={f.get("isin","")}&ticker={f.get("ticker","")}'
            l1_rows += (
                f'<tr style="background:{bg}">'
                f'<td style="padding:8px;border:1px solid #ddd">'
                f'<a href="{_link}" style="color:#00B050;text-decoration:none"><strong>{f["nome"][:45]}</strong></a><br>'
                f'<small style="color:#888">{f.get("ticker","")} · {f.get("isin","")}</small></td>'
                f'<td style="padding:8px;border:1px solid #ddd;font-size:11px;color:#666">{f.get("categoria","")[:28]}</td>'
                f'<td style="padding:8px;border:1px solid #ddd;text-align:right;font-weight:bold">'
                f'{"€{:.4f}".format(price) if price else "—"}</td>'
                f'<td style="padding:8px;border:1px solid #ddd;text-align:center">'
                f'{"{:.0f}".format(rsi) if rsi else "—"}</td>'
                f'<td style="padding:8px;border:1px solid #ddd;text-align:center">'
                f'{"{:.0f}".format(adx) if adx else "—"}</td>'
                f'<td style="padding:8px;border:1px solid #ddd;text-align:center;font-size:11px">{regime}</td>'
                f'<td style="padding:8px;border:1px solid #ddd;text-align:center;font-weight:bold;color:#00B050">'
                f'{bc}/6</td></tr>'
            )

        l1_section = (
            f'<h2 style="color:#00B050;margin:0 0 12px">🟢 Nuovi in L1 — {n1} ETF</h2>'
            f'<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:24px">'
            f'<thead><tr style="background:#00B050;color:white">'
            f'<th style="padding:8px;border:1px solid #ddd;text-align:left">ETF</th>'
            f'<th style="padding:8px;border:1px solid #ddd">Categoria</th>'
            f'<th style="padding:8px;border:1px solid #ddd">Prezzo</th>'
            f'<th style="padding:8px;border:1px solid #ddd">RSI</th>'
            f'<th style="padding:8px;border:1px solid #ddd">ADX</th>'
            f'<th style="padding:8px;border:1px solid #ddd">Regime</th>'
            f'<th style="padding:8px;border:1px solid #ddd">Cond.</th>'
            f'</tr></thead><tbody>{l1_rows}</tbody></table>'
        ) if n1 else ''

        # ── Sezione L0 ────────────────────────────────────────────────────
        l0_section = ''
        if new_l0:
            l0_rows = ''
            for i, f in enumerate(new_l0):
                bg    = '#f9f9f9' if i % 2 else 'white'
                dist  = f.get('distance_from_peak')
                rsi   = f.get('rsi')
                price = f.get('price')
                pl    = f.get('panic_low')
                _link = f'https://etf.andreapavan.tech/?isin={f.get("isin","")}&ticker={f.get("ticker","")}'
                l0_rows += (
                    f'<tr style="background:{bg}">'
                    f'<td style="padding:8px;border:1px solid #ddd">'
                    f'<a href="{_link}" style="color:#E65100;text-decoration:none"><strong>{f["nome"][:45]}</strong></a><br>'
                    f'<small style="color:#888">{f.get("ticker","")} · {f.get("isin","")}</small></td>'
                    f'<td style="padding:8px;border:1px solid #ddd;text-align:right">'
                    f'{"€{:.4f}".format(price) if price else "—"}</td>'
                    f'<td style="padding:8px;border:1px solid #ddd;text-align:center;color:#DC3545;font-weight:bold">'
                    f'{"{:.1f}%".format(dist) if dist is not None else "—"}</td>'
                    f'<td style="padding:8px;border:1px solid #ddd;text-align:right;color:#DC3545">'
                    f'{"€{:.4f}".format(pl) if pl else "—"}</td>'
                    f'<td style="padding:8px;border:1px solid #ddd;text-align:center">'
                    f'{"{:.0f}".format(rsi) if rsi else "—"}</td>'
                    f'</tr>'
                )
            l0_section = (
                f'<h2 style="color:#E65100;margin:0 0 8px">🟠 Nuovi in L0 — Deep Recovery</h2>'
                f'<p style="color:#666;font-size:12px;margin:0 0 10px">ETF in forte calo con segnali di recupero. Stop loss = Panic Low.</p>'
                f'<table style="width:100%;border-collapse:collapse;font-size:13px">'
                f'<thead><tr style="background:#E65100;color:white">'
                f'<th style="padding:8px;border:1px solid #ddd;text-align:left">ETF</th>'
                f'<th style="padding:8px;border:1px solid #ddd">Prezzo</th>'
                f'<th style="padding:8px;border:1px solid #ddd">Dist. Picco</th>'
                f'<th style="padding:8px;border:1px solid #ddd">Panic Low</th>'
                f'<th style="padding:8px;border:1px solid #ddd">RSI</th>'
                f'</tr></thead><tbody>{l0_rows}</tbody></table>'
            )

        ts = datetime.now().strftime('%d/%m/%Y %H:%M')
        body_html = (
            f'<html><body style="{_BODY_STYLE}">'
            f'<div style="background:linear-gradient(135deg,#00B050,#007A36);color:white;padding:24px;text-align:center">'
            f'<h1 style="margin:0;font-size:20px">🟢 NUOVI INGRESSI ETF</h1>'
            f'<p style="margin:6px 0 0;opacity:.9;font-size:14px">{datetime.now().strftime("%A %d %B %Y")}</p>'
            f'</div>'
            f'<div style="padding:20px;background:white">{l1_section}{l0_section}</div>'
            f'{_FOOTER.format(ts=ts)}</body></html>'
        )
        return self._send_email(subject, body_html)

    # ── 2. Digest settimanale Shadow Monitor (ogni sabato) ────────────────
    def send_health_report(self, health: dict) -> bool:
        errors_count = health.get('etfs_error', health.get('funds_error', 0))
        no_price     = health.get('etfs_no_price', health.get('funds_no_price', 0))
        db_ok        = health.get('db_available', True)
        if errors_count == 0 and no_price == 0 and db_ok:
            print('✅ Health OK — email non necessaria'); return True

        errors = health.get('errors', [])
        today  = datetime.now().strftime('%d/%m/%Y %H:%M')
        subject = f'🔴 Errori monitor ETF — {today}'

        rows = ''.join(
            f'<tr><td style="padding:7px;border:1px solid #ddd;font-family:monospace">{e.get("ticker",e.get("isin","?"))}</td>'
            f'<td style="padding:7px;border:1px solid #ddd;color:#DC3545">{str(e.get("error",""))[:80]}</td></tr>'
            for e in errors
        )
        table = (
            f'<table style="width:100%;border-collapse:collapse;font-size:13px">'
            f'<tr style="background:#DC3545;color:white">'
            f'<th style="padding:7px;border:1px solid #ddd">Ticker</th>'
            f'<th style="padding:7px;border:1px solid #ddd">Errore</th></tr>'
            f'{rows}</table>'
        ) if errors else ''

        ts = datetime.now().strftime('%d/%m/%Y %H:%M')
        body_html = (
            f'<html><body style="{_BODY_STYLE}">'
            f'<div style="background:#DC3545;color:white;padding:20px;text-align:center">'
            f'<h1 style="margin:0;font-size:18px">🔴 ERRORI MONITOR ETF</h1>'
            f'<p style="margin:4px 0 0;font-size:13px">{today}</p></div>'
            f'<div style="padding:20px;background:white">'
            f'<p>ETF con errore: <strong>{errors_count}</strong> · '
            f'Senza prezzo: <strong>{no_price}</strong> · '
            f'DB: <strong>{"OK" if db_ok else "NON DISPONIBILE"}</strong></p>'
            f'{table}</div>'
            f'{_FOOTER.format(ts=ts)}</body></html>'
        )
        return self._send_email(subject, body_html)
