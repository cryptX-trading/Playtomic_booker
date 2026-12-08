"""
Tests des matchs ouverts — hors-ligne (fixtures, aucun appel réseau).
Couvre le parsing PlaytomicClient.parse_match et le filtrage booking_manager.
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import booking_manager
from api.playtomic_client import PlaytomicClient

# Match brut représentatif de l'API Playtomic (heure UTC)
RAW_MATCH = {
    "match_id": "abc-123",
    "sport_id": "PADEL",
    "start_date": "2026-07-20T17:00:00",   # 19:00 heure Paris en été
    "end_date": "2026-07-20T18:30:00",
    "min_level": 3.8,
    "max_level": 4.5,
    "gender": "MIXED",
    "competition_mode": "FRIENDLY",
    "teams": [
        {"players": [{"name": "A", "level_value": 4.0}, {"name": "B", "level_value": 4.1}]},
        {"players": [{"name": "C", "level_value": 3.9}]},
    ],
    "price": {"amount": "8.00", "currency": "EUR"},
}


def _enrich(match: dict) -> dict:
    """Reproduit l'enrichissement fait par fetch_all_open_matches."""
    from datetime import datetime
    return {
        **match,
        "_venue_id": "v1",
        "_venue_name": "Paris Padel",
        "_platform": "playtomic",
        "_date_str": match["date"],
        "_day_of_week": datetime.strptime(match["date"], "%Y-%m-%d").strftime("%A").lower(),
        "_start_time_paris": match["start_time"],
    }


def test_parse_match_basic():
    m = PlaytomicClient.parse_match(RAW_MATCH)
    assert m is not None
    assert m["match_id"] == "abc-123"
    assert m["date"] == "2026-07-20"
    assert m["start_time"] == "19:00", f"Conversion UTC→Paris incorrecte : {m['start_time']}"
    assert m["duration"] == 90
    assert m["min_level"] == 3.8 and m["max_level"] == 4.5
    assert m["players_current"] == 3 and m["players_max"] == 4
    assert m["price"] == {"amount": "8.00", "currency": "EUR"}
    assert "abc-123" in m["match_url"]
    print(f"  {m['date']} {m['start_time']} | niveau {m['min_level']}-{m['max_level']} | {m['players_current']}/{m['players_max']}")


def test_parse_match_level_range_fallback():
    raw = {**RAW_MATCH}
    del raw["min_level"], raw["max_level"]
    raw["level_range"] = [3.5, 4.2]
    m = PlaytomicClient.parse_match(raw)
    assert m["min_level"] == 3.5 and m["max_level"] == 4.2


def test_parse_match_available_places_override():
    raw = {**RAW_MATCH, "registration_info": {"available_places": 2}}
    m = PlaytomicClient.parse_match(raw)
    assert m["players_current"] == 2


def test_parse_match_invalid_returns_none():
    assert PlaytomicClient.parse_match({}) is None
    assert PlaytomicClient.parse_match({"match_id": "x"}) is None


def test_level_filter():
    m = _enrich(PlaytomicClient.parse_match(RAW_MATCH))
    assert booking_manager.is_joinable_match(m, 4.2, []), "4.2 est dans [3.8, 4.5]"
    assert not booking_manager.is_joinable_match(m, 3.5, []), "3.5 est sous le min"
    assert not booking_manager.is_joinable_match(m, 4.8, []), "4.8 dépasse le max"


def test_level_filter_no_range():
    raw = {k: v for k, v in RAW_MATCH.items() if k not in ("min_level", "max_level")}
    m = _enrich(PlaytomicClient.parse_match(raw))
    assert booking_manager.is_joinable_match(m, 4.2, []), "Sans fourchette, ouvert à tous"


def test_full_match_excluded():
    raw = {**RAW_MATCH, "registration_info": {"available_places": 0}}
    m = _enrich(PlaytomicClient.parse_match(raw))
    assert not booking_manager.is_joinable_match(m, 4.2, []), "Match complet exclu"


def test_match_config_window():
    m = _enrich(PlaytomicClient.parse_match(RAW_MATCH))  # lundi 19:00
    config_ok = [{"days": ["monday"], "time_min": "18:00", "time_max": "21:00"}]
    config_bad_day = [{"days": ["tuesday"], "time_min": "18:00", "time_max": "21:00"}]
    config_bad_hour = [{"days": ["monday"], "time_min": "08:00", "time_max": "12:00"}]
    assert booking_manager.is_joinable_match(m, 4.2, config_ok)
    assert not booking_manager.is_joinable_match(m, 4.2, config_bad_day)
    assert not booking_manager.is_joinable_match(m, 4.2, config_bad_hour)


def test_venue_allowed():
    assert booking_manager.venue_allowed({}, "Paris Padel"), "Sans liste : tous les clubs"
    assert booking_manager.venue_allowed({"venues": ["Paris Padel"]}, "Paris Padel")
    assert not booking_manager.venue_allowed({"venues": ["Casa Padel St Denis"]}, "Paris Padel")


def test_check_user_matches_dedup():
    # Date future : purge_old_entries supprime les clés des dates passées
    raw = {**RAW_MATCH, "start_date": "2099-07-20T17:00:00", "end_date": "2099-07-20T18:30:00"}
    m = _enrich(PlaytomicClient.parse_match(raw))
    sent_messages = []
    original = booking_manager.send_telegram
    booking_manager.send_telegram = lambda token, chat, msg: sent_messages.append(msg)
    try:
        user = {"name": "Pierre", "chat_id": "1", "level": 4.2,
                "match_config": [], "matches_sent": []}
        matches_sent = booking_manager.check_user_matches(user, [m], "token")
        assert len(sent_messages) == 1, "Une notification attendue"
        assert "Match ouvert" in sent_messages[0]
        assert "3/4 joueurs" in sent_messages[0]

        # Deuxième passage : déjà notifié, pas de doublon
        user["matches_sent"] = matches_sent
        booking_manager.check_user_matches(user, [m], "token")
        assert len(sent_messages) == 1, "Pas de doublon attendu"
    finally:
        booking_manager.send_telegram = original
    print(f"  Message :\n{sent_messages[0]}")


if __name__ == "__main__":
    tests = [
        test_parse_match_basic,
        test_parse_match_level_range_fallback,
        test_parse_match_available_places_override,
        test_parse_match_invalid_returns_none,
        test_level_filter,
        test_level_filter_no_range,
        test_full_match_excluded,
        test_match_config_window,
        test_venue_allowed,
        test_check_user_matches_dedup,
    ]
    failed = 0
    for t in tests:
        try:
            print(f"▶ {t.__name__}")
            t()
            print("  ✅ OK")
        except Exception as e:
            print(f"  ❌ FAIL : {e}")
            failed += 1
    print(f"\n{len(tests) - failed}/{len(tests)} tests passés.")
