"""
api/playtomic_join.py
Inscription automatique à des matchs ouverts Playtomic (compte personnel).

⚠️ API non officielle, reconstituée à partir d'articles publics : les noms de
champs peuvent changer. Le module est volontairement prudent :

- Mode "off"   : ne fait rien (comportement historique, notifications seules).
- Mode "probe" : se connecte, crée l'intention de paiement d'UN match, journalise
                 les moyens de paiement proposés (pour repérer Gymlib), puis
                 s'arrête SANS confirmer. Sert à remplir `allowed_payment_types`.
- Mode "on"    : rejoint le match, mais ne confirme QUE si un moyen de paiement
                 autorisé (Gymlib / pass) est proposé, ou si le montant est 0.
                 Jamais de carte bancaire ni de porte-monnaie : dans ce cas on
                 abandonne et on prévient sur Telegram.

Identifiants : variables d'environnement PLAYTOMIC_EMAIL / PLAYTOMIC_PASSWORD
(secrets GitHub). Ils ne sont jamais journalisés.
"""

from __future__ import annotations

import json
import logging
import os

import requests

log = logging.getLogger(__name__)

_API = "https://api.playtomic.io"
_LOGIN_URL = f"{_API}/v3/auth/login"
_TIMEOUT = 15

# Moyens de paiement qui débitent de l'argent : jamais utilisés, quelle que soit
# la configuration.
FORBIDDEN_PAYMENT_TYPES = {
    "CREDIT_CARD", "CARD", "QUICK_PAY", "APPLE_PAY", "GOOGLE_PAY", "PAYPAL",
    "IDEAL", "BANCONTACT", "SWISH", "PAYTRAIL", "MERCHANT_WALLET", "WALLET",
    "DIRECT", "SEPA", "KLARNA",
}

MODES = {"off", "probe", "on"}


class JoinError(Exception):
    """Échec de l'inscription (le match n'a pas été rejoint)."""


class PaymentNotAllowed(JoinError):
    """Seuls des moyens de paiement payants sont proposés : on n'y touche pas."""


def get_mode() -> str:
    mode = os.environ.get("AUTO_JOIN_MODE", "off").strip().lower()
    return mode if mode in MODES else "off"


# ---------------------------------------------------------------------------
# Choix du moyen de paiement (fonctions pures, testées hors-ligne)
# ---------------------------------------------------------------------------

def _method_type(method: dict) -> str:
    for key in ("payment_method_type", "type", "method_type", "payment_method_id", "name"):
        value = method.get(key)
        if value:
            return str(value).upper()
    return ""


def list_payment_methods(intent: dict) -> list:
    for key in ("available_payment_methods", "payment_methods", "allowed_payment_methods"):
        methods = intent.get(key)
        if isinstance(methods, list):
            return [m if isinstance(m, dict) else {"payment_method_type": str(m)} for m in methods]
    return []


def intent_amount(intent: dict) -> float | None:
    """Montant à payer par l'utilisateur, si l'API l'indique."""
    for key in ("amount", "price", "total", "amount_to_pay", "user_amount"):
        value = intent.get(key)
        if isinstance(value, dict):
            value = value.get("amount")
        if value is None or value == "":
            continue
        try:
            return float(str(value).split()[0])
        except ValueError:
            continue
    return None


def choose_payment_method(intent: dict, allowed_types: list) -> dict | None:
    """
    Retourne le moyen de paiement autorisé (Gymlib / pass) à utiliser, ou None.
    Un type interdit n'est jamais retenu, même s'il figure dans allowed_types.
    """
    allowed = {t.upper() for t in allowed_types} - FORBIDDEN_PAYMENT_TYPES
    for method in list_payment_methods(intent):
        mtype = _method_type(method)
        if mtype in FORBIDDEN_PAYMENT_TYPES:
            continue
        if mtype in allowed or any(a in mtype for a in allowed):
            return method
    return None


# ---------------------------------------------------------------------------
# Client authentifié
# ---------------------------------------------------------------------------

class PlaytomicJoiner:

    def __init__(self, allowed_payment_types: list, mode: str = "off") -> None:
        self.mode = mode
        self.allowed_payment_types = allowed_payment_types or []
        self._email = os.environ.get("PLAYTOMIC_EMAIL", "")
        self._password = os.environ.get("PLAYTOMIC_PASSWORD", "")
        self._token = None
        self.user_id = None
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "User-Agent": "Android 4.0",
            "X-Requested-With": "com.playtomic.app",
        })

    @property
    def enabled(self) -> bool:
        return self.mode in ("probe", "on") and bool(self._email and self._password)

    def login(self) -> None:
        resp = self._session.post(
            _LOGIN_URL,
            json={"email": self._email, "password": self._password},
            timeout=_TIMEOUT,
        )
        if resp.status_code >= 400:
            raise JoinError(f"Connexion Playtomic refusée (HTTP {resp.status_code})")
        data = resp.json()
        self._token = data.get("access_token")
        self.user_id = data.get("user_id") or (data.get("user") or {}).get("user_id")
        if not self._token:
            raise JoinError("Connexion Playtomic : pas de jeton dans la réponse")
        self._session.headers["Authorization"] = f"Bearer {self._token}"
        log.info("Connecté à Playtomic (user_id %s).", self.user_id)

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self._token:
            self.login()
        resp = self._session.request(method, f"{_API}{path}", json=body, timeout=_TIMEOUT)
        if resp.status_code >= 400:
            raise JoinError(f"{method} {path} → HTTP {resp.status_code} : {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError:
            return {}

    def join(self, match: dict) -> dict:
        """
        Rejoint un match ouvert. Retourne un dict de résultat :
        {"status": "joined" | "probed", "payment_type": ..., "amount": ...}
        Lève PaymentNotAllowed si seul un paiement payant est possible.
        """
        match_id = match["match_id"]
        amount_cents = 0
        price = match.get("price") or {}
        try:
            amount_cents = int(round(float(price.get("amount", 0)) * 100))
        except (TypeError, ValueError):
            pass

        intent = self._call("POST", "/v1/payment_intents",
                            {"match_id": match_id, "amount": amount_cents,
                             "user_id": self.user_id})
        intent_id = intent.get("payment_intent_id") or intent.get("id")
        methods = [_method_type(m) for m in list_payment_methods(intent)]
        amount = intent_amount(intent)
        log.info("  Intention de paiement %s : montant %s, moyens proposés %s",
                 intent_id, amount, methods or "(aucun listé)")

        if self.mode == "probe":
            # Réponse brute (sans données sensibles) pour identifier Gymlib.
            safe = {k: v for k, v in intent.items()
                    if k not in ("client_secret", "user", "customer")}
            log.info("  [probe] Réponse brute : %s", json.dumps(safe, ensure_ascii=False)[:3000])
            return {"status": "probed", "payment_types": methods, "amount": amount}

        if not intent_id:
            raise JoinError("Pas d'identifiant d'intention de paiement")

        chosen = choose_payment_method(intent, self.allowed_payment_types)
        if chosen is None and amount != 0:
            raise PaymentNotAllowed(
                f"aucun moyen Gymlib/pass proposé (proposés : {methods or '?'}, montant : {amount})"
            )

        if chosen is not None:
            body = {"payment_method_type": _method_type(chosen)}
            if chosen.get("payment_method_id"):
                body["payment_method_id"] = chosen["payment_method_id"]
            self._call("POST", f"/v1/payment_intents/{intent_id}/payment_method", body)

        if self.user_id:
            self._call("PATCH", f"/v1/matches/{match_id}/registrations",
                       {"registrations": [{"user_id": self.user_id, "pay_now": True}]})

        confirmed = self._call("POST", f"/v1/payment_intents/{intent_id}/confirm", {})
        status = str(confirmed.get("status", "")).upper()
        if status and status not in ("SUCCEEDED", "CONFIRMED", "PAID", "COMPLETED"):
            raise JoinError(f"Confirmation non aboutie (statut {status})")
        return {"status": "joined",
                "payment_type": _method_type(chosen) if chosen else "GRATUIT",
                "amount": amount}
