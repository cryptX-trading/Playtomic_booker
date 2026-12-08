"""
Tests de l'inscription automatique — hors-ligne (aucun appel réseau).
"""

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import booking_manager
from api.playtomic_client import PlaytomicClient
from api.email_notifier import build_join_email, send_join_email
from api.playtomic_join import PaymentNotAllowed, choose_payment_method, intent_amount

# Mercredi 7 juillet 2099, 17:00 UTC = 19:00 Paris
RAW = {
    "match_id": "m-1",
    "start_date": "2099-07-08T17:00:00",
    "end_date": "2099-07-08T18:30:00",
    "min_level": 4.0, "max_level": 5.0,
    "teams": [{"players": [{"name": "A"}, {"name": "B"}]}, {"players": [{"name": "C"}]}],
}
RULES = [
    {"days": ["wednesday", "thursday"], "time_min": "19:00", "time_max": "21:30",
     "level_avg_min": 4.0, "level_avg_max": 5.0},
    {"days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
     "time_min": "07:30", "time_max": "07:30", "level_avg_min": 4.0, "level_avg_max": 5.0},
]


def _match(**over):
    raw = {**RAW, **over}
    m = PlaytomicClient.parse_match(raw)
    from datetime import datetime
    return {**m, "_venue_id": "v1", "_venue_name": "Paris Padel", "_platform": "playtomic",
            "_date_str": m["date"],
            "_day_of_week": datetime.strptime(m["date"], "%Y-%m-%d").strftime("%A").lower(),
            "_start_time_paris": m["start_time"]}


class FakeJoiner:
    def __init__(self, mode="on", error=None):
        self.mode, self.error, self.calls = mode, error, []
        self.enabled = True

    def join(self, match):
        self.calls.append(match["match_id"])
        if self.error:
            raise self.error
        if self.mode == "probe":
            return {"status": "probed", "payment_types": ["GYMLIB"], "amount": 0}
        return {"status": "joined", "payment_type": "GYMLIB", "amount": 0}


def _user(**over):
    return {"name": "Pierre", "chat_id": "1", "level": 4.2, "auto_join": True,
            "match_config": RULES, "matches_joined": [], **over}


EMAILS = []


def _run(user, matches, joiner):
    sent = []
    original, original_mail = booking_manager.send_telegram, booking_manager.send_join_email
    booking_manager.send_telegram = lambda t, c, msg: sent.append(msg)
    booking_manager.send_join_email = lambda to, m, label, pay: EMAILS.append((to, m["match_id"]))
    try:
        return booking_manager.auto_join_for_user(user, matches, joiner, "tok", 2), sent
    finally:
        booking_manager.send_telegram = original
        booking_manager.send_join_email = original_mail


def test_level_average():
    assert booking_manager.is_joinable_match(_match(), 4.2, RULES)  # moyenne 4.5
    assert not booking_manager.is_joinable_match(
        _match(min_level=2.5, max_level=4.5), 4.2, RULES), "moyenne 3.5 < 4"
    assert not booking_manager.is_joinable_match(
        _match(min_level=None, max_level=None), 4.2, RULES), "niveau non précisé refusé"


def test_time_windows():
    assert not booking_manager.is_joinable_match(
        _match(start_date="2099-07-08T16:00:00", end_date="2099-07-08T17:30:00"), 4.2, RULES), "18h refusé"
    assert booking_manager.is_joinable_match(
        _match(start_date="2099-07-06T05:30:00", end_date="2099-07-06T07:00:00"), 4.2, RULES), "lundi 7h30 ok"
    assert not booking_manager.is_joinable_match(
        _match(start_date="2099-07-11T17:00:00", end_date="2099-07-11T18:30:00"), 4.2, RULES), "samedi refusé"


def test_joins_and_dedups():
    joiner = FakeJoiner()
    joined, sent = _run(_user(), [_match()], joiner)
    assert joined == ["m-1|2099-07-08|19:00"], joined
    assert "Inscrit" in sent[0]
    joined2, _ = _run(_user(matches_joined=joined), [_match()], joiner)
    assert len(joiner.calls) == 1, "pas de deuxième inscription"


def test_one_per_day_and_week_limit():
    joiner = FakeJoiner()
    same_day = _match(match_id="m-2", start_date="2099-07-08T18:00:00", end_date="2099-07-08T19:30:00")
    thursday = _match(match_id="m-3", start_date="2099-07-09T17:00:00", end_date="2099-07-09T18:30:00")
    friday_am = _match(match_id="m-4", start_date="2099-07-10T05:30:00", end_date="2099-07-10T07:00:00")
    joined, _ = _run(_user(), [_match(), same_day, thursday, friday_am], joiner)
    assert joiner.calls == ["m-1", "m-3"], joiner.calls  # 1/jour, 2/semaine


def test_payment_refused_is_skipped_and_reported():
    joiner = FakeJoiner(error=PaymentNotAllowed("carte seulement"))
    joined, sent = _run(_user(), [_match()], joiner)
    assert joined == ["skip:m-1|2099-07-08|19:00"], joined
    assert "pas rejoint" in sent[0]
    _run(_user(matches_joined=joined), [_match()], joiner)
    assert len(joiner.calls) == 1, "pas de nouvelle tentative"


def test_probe_never_records_join():
    joiner = FakeJoiner(mode="probe")
    joined, sent = _run(_user(), [_match()], joiner)
    assert joined == [] and "rien n'a été réservé" in sent[0]


def test_auto_join_disabled():
    joiner = FakeJoiner()
    _run(_user(auto_join=False), [_match()], joiner)
    assert joiner.calls == []


def test_choose_payment_method_never_card():
    intent = {"available_payment_methods": [
        {"payment_method_type": "CREDIT_CARD"},
        {"payment_method_type": "MERCHANT_WALLET"},
    ]}
    assert choose_payment_method(intent, ["CREDIT_CARD", "MERCHANT_WALLET"]) is None
    intent["available_payment_methods"].append({"payment_method_type": "GYMLIB_PASS"})
    assert choose_payment_method(intent, ["GYMLIB"])["payment_method_type"] == "GYMLIB_PASS"
    assert choose_payment_method(intent, []) is None


def test_intent_amount():
    assert intent_amount({"price": {"amount": "0.00"}}) == 0.0
    assert intent_amount({"amount": "8 EUR"}) == 8.0
    assert intent_amount({}) is None


def test_email_only_on_real_join():
    EMAILS.clear()
    _run(_user(email="moi@example.com"), [_match()], FakeJoiner(mode="probe"))
    assert EMAILS == [], "pas d'e-mail en probe"
    _run(_user(email="moi@example.com"), [_match()], FakeJoiner())
    assert EMAILS == [("moi@example.com", "m-1")], EMAILS


def test_join_email_body():
    msg = build_join_email("moi@example.com", "bot@example.com", _match(), "Mercredi 8 juillet", "GYMLIB")
    assert msg["Subject"] == "Match de padel Mercredi 8 juillet 19:00-20:30 — Paris Padel", msg["Subject"]
    body = msg.get_content()
    assert "Match de padel" in body and "Lieu : Paris Padel" in body
    assert "Date : Mercredi 8 juillet (08/07/2099)" in body and "Horaire : 19:00 - 20:30" in body, body
    assert not list(msg.iter_attachments())


def test_send_join_email_skips_without_config():
    os.environ.pop("SMTP_USER", None)
    assert send_join_email("moi@example.com", _match(), "x", None) is False
    assert send_join_email(None, _match(), "x", None) is False


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            print(f"▶ {t.__name__}")
            t()
            print("  ✅ OK")
        except Exception as e:
            print(f"  ❌ FAIL : {type(e).__name__} {e}")
            failed += 1
    print(f"\n{len(tests) - failed}/{len(tests)} tests passés.")
    sys.exit(1 if failed else 0)
