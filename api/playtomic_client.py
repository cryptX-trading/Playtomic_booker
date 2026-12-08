"""
api/playtomic_client.py
Client Playtomic — implémente PlatformClient.
Les heures retournées par l'API sont en UTC, converties en heure Paris.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from api.base_client import PlatformClient

_API_URL = "https://api.playtomic.io/v1/availability"
_MATCHES_URL = "https://api.playtomic.io/v1/matches"
_PARIS_TZ = ZoneInfo("Europe/Paris")
_TIMEOUT = 10
_PADEL_PLAYERS_MAX = 4


class PlaytomicClient(PlatformClient):

    def get_availability(self, venue_id: str, activity: str, date_str: str) -> list:
        params = {
            "sport_id": activity,
            "tenant_id": venue_id,
            "start_min": f"{date_str}T00:00:00",
            "start_max": f"{date_str}T23:59:59",
        }
        resp = requests.get(_API_URL, params=params, timeout=_TIMEOUT)
        resp.raise_for_status()

        slots = []
        for resource in resp.json():
            for slot in resource.get("slots", []):
                raw_time = slot.get("start_time", "")
                utc_dt = datetime.strptime(
                    f"{date_str}T{raw_time}", "%Y-%m-%dT%H:%M:%S"
                ).replace(tzinfo=ZoneInfo("UTC"))
                paris_dt = utc_dt.astimezone(_PARIS_TZ)

                price = {}
                raw_price = slot.get("price", {})
                if isinstance(raw_price, dict):
                    amount = raw_price.get("amount", "")
                    currency = raw_price.get("currency", "")
                    if amount:
                        price = {"amount": str(amount), "currency": currency}

                slots.append({
                    "start_time": paris_dt.strftime("%H:%M"),
                    "date": paris_dt.strftime("%Y-%m-%d"),
                    "duration": slot.get("duration", 0),
                    "price": price,
                })
        return slots

    def get_booking_url(self, venue_id: str, activity: str) -> str:
        return f"https://app.playtomic.io/tenant/{venue_id}"

    # ------------------------------------------------------------------
    # Matchs ouverts ("Chercher un match" dans l'app)
    # ------------------------------------------------------------------

    def get_open_matches(self, venue_id: str, activity: str,
                         from_date: str, to_date: str) -> list:
        params = {
            "sport_id": activity,
            "tenant_id": venue_id,
            "sort": "start_date,ASC",
            "has_players": "true",
            "from_start_date": f"{from_date}T00:00:00",
            "to_start_date": f"{to_date}T23:59:59",
            "size": 50,
        }
        resp = requests.get(_MATCHES_URL, params=params, timeout=_TIMEOUT)
        resp.raise_for_status()

        raw_matches = resp.json()
        if isinstance(raw_matches, dict):  # certaines versions paginent
            raw_matches = raw_matches.get("matches") or raw_matches.get("content") or []

        matches = []
        for raw in raw_matches:
            parsed = self.parse_match(raw)
            if parsed:
                matches.append(parsed)
        return matches

    @staticmethod
    def parse_match(raw: dict) -> dict | None:
        """
        Normalise un match brut de l'API. Retourne None si inexploitable.
        Parsing tolérant : les champs de niveau et de places varient selon
        les versions de l'API.
        """
        match_id = raw.get("match_id") or raw.get("id")
        start_raw = raw.get("start_date") or raw.get("start")
        if not match_id or not start_raw:
            return None

        # start_date UTC "2026-07-18T17:00:00" → heure Paris
        utc_dt = datetime.strptime(start_raw[:19], "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=ZoneInfo("UTC")
        )
        paris_dt = utc_dt.astimezone(_PARIS_TZ)

        duration = raw.get("duration", 0)
        end_raw = raw.get("end_date")
        if not duration and end_raw:
            end_dt = datetime.strptime(end_raw[:19], "%Y-%m-%dT%H:%M:%S")
            duration = int((end_dt - utc_dt.replace(tzinfo=None)).total_seconds() // 60)

        min_level = _as_float(raw.get("min_level"))
        max_level = _as_float(raw.get("max_level"))
        level_range = raw.get("level_range")
        if min_level is None and isinstance(level_range, (list, tuple)) and len(level_range) == 2:
            min_level = _as_float(level_range[0])
            max_level = _as_float(level_range[1])

        teams = raw.get("teams", [])
        players_current = sum(len(t.get("players", [])) for t in teams)
        players_max = raw.get("max_players") or _PADEL_PLAYERS_MAX

        registration = raw.get("registration_info", {})
        available = registration.get("available_places")
        if isinstance(available, int):
            players_current = players_max - available

        price = {}
        raw_price = raw.get("price")
        if isinstance(raw_price, dict):
            amount = raw_price.get("amount", "")
            if amount:
                price = {"amount": str(amount), "currency": raw_price.get("currency", "EUR")}
        elif isinstance(raw_price, str) and raw_price:
            price = {"amount": raw_price, "currency": ""}

        return {
            "match_id": str(match_id),
            "date": paris_dt.strftime("%Y-%m-%d"),
            "start_time": paris_dt.strftime("%H:%M"),
            "duration": duration,
            "min_level": min_level,
            "max_level": max_level,
            "players_current": players_current,
            "players_max": players_max,
            "gender": raw.get("gender"),
            "competition_mode": raw.get("competition_mode"),
            "price": price,
            "match_url": f"https://app.playtomic.io/matches/{match_id}",
        }


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
