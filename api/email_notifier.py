"""
api/email_notifier.py
E-mail envoyé quand le bot inscrit un user à un match de padel :
lieu, date et horaire dans le corps du mail.

Envoi par SMTP (Gmail par défaut), via les variables d'environnement :
  SMTP_USER      adresse d'envoi (ex. un compte Gmail)
  SMTP_PASSWORD  mot de passe d'application Gmail (pas le mot de passe du compte)
  SMTP_HOST      optionnel, défaut smtp.gmail.com
  SMTP_PORT      optionnel, défaut 465 (SSL)
Le destinataire est la colonne `email` du user dans Supabase.
"""

from __future__ import annotations

import logging
import os
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

_PARIS_TZ = ZoneInfo("Europe/Paris")


def match_times(match: dict) -> tuple:
    """(début, fin) du match en heure de Paris, timezone-aware."""
    start = datetime.strptime(
        f"{match['_date_str']} {match['_start_time_paris']}", "%Y-%m-%d %H:%M"
    ).replace(tzinfo=_PARIS_TZ)
    duration = int(match.get("duration") or 90)
    return start, start + timedelta(minutes=duration)


def build_join_email(to: str, sender: str, match: dict, date_label: str,
                     payment_type: str | None) -> EmailMessage:
    start, end = match_times(match)
    msg = EmailMessage()
    msg["Subject"] = (f"Match de padel {date_label} {start:%H:%M}-{end:%H:%M} "
                      f"— {match['_venue_name']}")
    msg["From"] = sender
    msg["To"] = to
    msg.set_content(
        "Match de padel\n\n"
        f"Lieu : {match['_venue_name']}\n"
        f"Date : {date_label} ({start:%d/%m/%Y})\n"
        f"Horaire : {start:%H:%M} - {end:%H:%M}\n"
    )
    return msg


def send_join_email(to: str | None, match: dict, date_label: str,
                    payment_type: str | None) -> bool:
    """Envoie l'e-mail d'inscription. Ne lève jamais d'exception."""
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASSWORD", "")
    if not to:
        log.info("  → Pas d'e-mail : colonne `email` vide pour ce user.")
        return False
    if not (user and password):
        log.info("  → Pas d'e-mail : secrets SMTP_USER / SMTP_PASSWORD absents.")
        return False
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or 465)
    try:
        msg = build_join_email(to, user, match, date_label, payment_type)
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
        log.info("  → E-mail d'inscription envoyé.")
        return True
    except Exception as e:  # noqa: BLE001 — un e-mail raté ne doit pas casser la boucle
        log.error("  → Erreur e-mail : %s", e)
        return False
