"""
booking_manager.py
Orchestrateur principal : abstrait de toute plateforme spécifique.
Utilise les clients du dossier api/ via un registre de plateformes.
"""

import logging
import os
import sys
import time
from datetime import date, datetime, timedelta

import requests
import yaml

from api.anybuddy_client import AnybuddyClient
from api.email_notifier import send_join_email
from api.playtomic_client import PlaytomicClient
from api.playtomic_join import JoinError, PaymentNotAllowed, PlaytomicJoiner, get_mode
from api.supabase_client import SupabaseClient

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Registre des plateformes
# ---------------------------------------------------------------------------
PLATFORM_CLIENTS = {
    "playtomic": PlaytomicClient(),
    "anybuddy": AnybuddyClient(),
}

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------
CONFIG_FILE = "config.yaml"

FR_DAY_NAMES = {
    "monday": "Lundi", "tuesday": "Mardi", "wednesday": "Mercredi",
    "thursday": "Jeudi", "friday": "Vendredi", "saturday": "Samedi",
    "sunday": "Dimanche",
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config() -> dict:
    with open(CONFIG_FILE, encoding="utf-8") as f:
        config = yaml.safe_load(f)

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        log.error("La variable d'environnement TELEGRAM_BOT_TOKEN doit être définie.")
        sys.exit(1)

    config["telegram_bot_token"] = bot_token
    return config


# ---------------------------------------------------------------------------
# Cache des disponibilités (toutes plateformes)
# ---------------------------------------------------------------------------

def fetch_all_availability(venues: list, days_ahead: int, sport_id: str) -> dict:
    """
    Récupère les dispos pour tous les clubs via le client approprié.
    Retourne un dict : {(venue_id, date_str): [slots enrichis]}
    """
    today = date.today()
    cache = {}

    for venue in venues:
        platform = venue.get("platform", "playtomic")
        client = PLATFORM_CLIENTS.get(platform)
        if not client:
            log.warning("Plateforme inconnue '%s' pour %s, skip.", platform, venue["name"])
            continue

        venue_id = venue["tenant_id"]
        venue_name = venue["name"]
        activity = venue.get("activity", sport_id)
        log.info("--- Récupération dispo : %s (%s) ---", venue_name, platform)

        for offset in range(days_ahead):
            check_date = today + timedelta(days=offset)
            date_str = check_date.isoformat()

            try:
                raw_slots = client.get_availability(venue_id, activity, date_str)
                enriched = []
                for slot in raw_slots:
                    slot_date = slot.get("date", date_str)
                    enriched.append({
                        **slot,
                        "_venue_id": venue_id,
                        "_venue_name": venue_name,
                        "_platform": platform,
                        "_date_str": slot_date,
                        "_day_of_week": datetime.strptime(slot_date, "%Y-%m-%d").strftime("%A").lower(),
                        "_start_time_paris": slot["start_time"],
                        "_booking_url": client.get_booking_url(venue_id, activity),
                    })
                cache[(venue_id, date_str)] = enriched
                log.info("  %s (%s) : %d créneau(x) dispo", date_str, check_date.strftime("%A").lower(), len(enriched))
                for s in enriched:
                    log.info("    → %s (Paris) | %d min", s["_start_time_paris"], s.get("duration", 0))
            except Exception as e:
                log.warning("Erreur API pour %s le %s : %s", venue_name, date_str, e)
                cache[(venue_id, date_str)] = []

    return cache


def fetch_all_open_matches(venues: list, days_ahead: int, sport_id: str) -> list:
    """
    Récupère les matchs ouverts ("chercher un match") pour tous les clubs.
    Retourne une liste de matchs enrichis (tous clubs confondus).
    """
    today = date.today()
    from_date = today.isoformat()
    to_date = (today + timedelta(days=days_ahead - 1)).isoformat()
    all_matches = []

    for venue in venues:
        platform = venue.get("platform", "playtomic")
        client = PLATFORM_CLIENTS.get(platform)
        if not client:
            continue

        venue_id = venue["tenant_id"]
        venue_name = venue["name"]
        activity = venue.get("activity", sport_id)

        try:
            matches = client.get_open_matches(venue_id, activity, from_date, to_date)
        except Exception as e:
            log.warning("Erreur API matchs pour %s : %s", venue_name, e)
            continue

        if matches:
            log.info("--- Matchs ouverts : %s (%s) : %d match(s) ---",
                     venue_name, platform, len(matches))
        for m in matches:
            all_matches.append({
                **m,
                "_venue_id": venue_id,
                "_venue_name": venue_name,
                "_platform": platform,
                "_date_str": m["date"],
                "_day_of_week": datetime.strptime(m["date"], "%Y-%m-%d").strftime("%A").lower(),
                "_start_time_paris": m["start_time"],
            })
            log.info("    → %s %s | niveau %s-%s | %d/%d joueurs",
                     m["date"], m["start_time"],
                     m["min_level"] if m["min_level"] is not None else "?",
                     m["max_level"] if m["max_level"] is not None else "?",
                     m["players_current"], m["players_max"])

    return all_matches


# ---------------------------------------------------------------------------
# Filtrage
# ---------------------------------------------------------------------------

def is_desired(start_time: str, duration: int, day_of_week: str, slots_config: list) -> bool:
    for rule in slots_config:
        if day_of_week.lower() in rule["days"]:
            if start_time in rule.get("start_times", []):
                if duration >= rule.get("duration_min", 0):
                    return True
    return False


def is_joinable_match(match: dict, user_level: float, match_config: list) -> bool:
    """
    Un match est notifiable si :
    - il reste au moins une place ;
    - le niveau du user rentre dans la fourchette du match (un match sans
      fourchette annoncée est considéré ouvert à tous) ;
    - il tombe dans les fenêtres de match_config si le user en a défini
      (sinon tous les jours/horaires passent).
    """
    if match["players_current"] >= match["players_max"]:
        return False

    min_level = match.get("min_level")
    max_level = match.get("max_level")
    if min_level is not None and user_level < min_level:
        return False
    if max_level is not None and user_level > max_level:
        return False

    if not match_config:
        return True

    start_time = match["_start_time_paris"]
    day = match["_day_of_week"]
    for rule in match_config:
        if day in rule.get("days", []):
            if rule.get("time_min", "00:00") <= start_time <= rule.get("time_max", "23:59"):
                if level_average_ok(match, rule):
                    return True
    return False


def level_average_ok(match: dict, rule: dict) -> bool:
    """
    Filtre optionnel sur le niveau moyen du match : (min_level + max_level) / 2
    doit être dans [level_avg_min, level_avg_max] si la règle les définit.
    Un match sans fourchette annoncée est alors refusé.
    """
    lo = rule.get("level_avg_min")
    hi = rule.get("level_avg_max")
    if lo is None and hi is None:
        return True
    min_level = match.get("min_level")
    max_level = match.get("max_level")
    if min_level is None or max_level is None:
        return False
    avg = (min_level + max_level) / 2
    return (lo is None or avg >= lo) and (hi is None or avg <= hi)


def venue_allowed(user: dict, venue_name: str) -> bool:
    """Si le user a une liste `venues` non vide, seuls ces clubs le concernent."""
    allowed = user.get("venues") or []
    return not allowed or venue_name in allowed


def make_key(venue_id: str, date_str: str, start_time: str) -> str:
    return f"{venue_id}|{date_str}|{start_time}"


def purge_old_entries(slots_sent: list, today: date) -> list:
    cutoff = (today - timedelta(days=1)).isoformat()
    return [k for k in slots_sent if k.split("|")[1] >= cutoff]


# ---------------------------------------------------------------------------
# Notification Telegram
# ---------------------------------------------------------------------------

def send_telegram(bot_token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
        resp.raise_for_status()
        log.info("  → Notification Telegram envoyée.")
    except requests.RequestException as e:
        log.error("  → Erreur Telegram : %s", e)


def format_message(venue_name: str, date_str: str, start_time: str,
                   duration: int, price: dict, booking_url: str) -> str:
    date_label = format_date_fr(date_str)

    price_str = ""
    if price and isinstance(price, dict):
        amount = price.get("amount", "")
        currency = price.get("currency", "")
        if amount:
            price_str = f"\n💶 {amount} {currency}"

    return (
        f"🎾 <b>Terrain disponible !</b>\n"
        f"📍 {venue_name}\n"
        f"📅 {date_label} à {start_time} ({duration} min)"
        f"{price_str}\n"
        f"🔗 <a href=\"{booking_url}\">Réserver</a>"
    )


def format_date_fr(date_str: str) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    day_fr = FR_DAY_NAMES.get(dt.strftime("%A").lower(), "")
    month_fr = ["", "janvier", "février", "mars", "avril", "mai", "juin",
                "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
    return f"{day_fr} {dt.day} {month_fr[dt.month]}"


def format_match_message(match: dict) -> str:
    date_label = format_date_fr(match["_date_str"])

    min_level = match.get("min_level")
    max_level = match.get("max_level")
    if min_level is not None or max_level is not None:
        level_str = f"📊 Niveau {min_level if min_level is not None else '?'} – {max_level if max_level is not None else '?'}"
    else:
        level_str = "📊 Niveau non précisé"

    price_str = ""
    price = match.get("price")
    if price and price.get("amount"):
        price_str = f"\n💶 {price['amount']} {price.get('currency', '')}".rstrip()

    places = match["players_max"] - match["players_current"]
    return (
        f"🏟 <b>Match ouvert — {places} place(s) !</b>\n"
        f"📍 {match['_venue_name']}\n"
        f"📅 {date_label} à {match['_start_time_paris']} ({match['duration']} min)\n"
        f"{level_str}\n"
        f"👥 {match['players_current']}/{match['players_max']} joueurs"
        f"{price_str}\n"
        f"🔗 <a href=\"{match['match_url']}\">Rejoindre le match</a>"
    )


# ---------------------------------------------------------------------------
# Check par user
# ---------------------------------------------------------------------------

def check_user(user: dict, availability_cache: dict, bot_token: str) -> list:
    name = user["name"]
    chat_id = user["chat_id"]
    slots_config = user.get("slots_config", [])
    notified_keys = set(user.get("slots_sent", []))

    log.info("=== Check pour %s ===", name)

    if not slots_config:
        log.info("  Aucune config de créneaux pour %s, skip.", name)
        return list(notified_keys)

    new_notifications = 0
    matching_slots = []

    for slots in availability_cache.values():
        for slot in slots:
            if not venue_allowed(user, slot["_venue_name"]):
                continue
            start_time = slot["_start_time_paris"]
            duration = slot.get("duration", 0)
            date_str = slot["_date_str"]
            day_of_week = slot["_day_of_week"]

            if not is_desired(start_time, duration, day_of_week, slots_config):
                continue

            matching_slots.append(f"{slot['_venue_name']} | {date_str} à {start_time} ({duration} min)")
            key = make_key(slot["_venue_id"], date_str, start_time)

            if key in notified_keys:
                continue

            log.info("  ✓ NOUVEAU CRÉNEAU : %s %s à %s (%d min)",
                     slot["_venue_name"], date_str, start_time, duration)
            message = format_message(
                slot["_venue_name"], date_str, start_time,
                duration, slot.get("price", {}), slot["_booking_url"]
            )
            send_telegram(bot_token, chat_id, message)
            notified_keys.add(key)
            new_notifications += 1

    if matching_slots:
        log.info("  Créneaux correspondant à la config de %s (%d) :", name, len(matching_slots))
        for s in matching_slots:
            log.info("    • %s", s)
    else:
        log.info("  Aucun créneau ne correspond à la config de %s.", name)

    log.info("  >>> %d notification(s) envoyée(s) à %s <<<", new_notifications, name)

    return purge_old_entries(sorted(notified_keys), date.today())


def check_user_matches(user: dict, open_matches: list, bot_token: str) -> list:
    """
    Notifie le user des matchs ouverts auxquels il peut participer
    (place libre + niveau compatible). Retourne le matches_sent mis à jour.
    """
    name = user["name"]
    chat_id = user["chat_id"]
    notified_keys = set(user.get("matches_sent", []))

    user_level = user.get("level")
    if user_level is None:
        log.info("=== Matchs pour %s : pas de niveau défini, skip. ===", name)
        return list(notified_keys)

    log.info("=== Matchs ouverts pour %s (niveau %.2f) ===", name, float(user_level))
    match_config = user.get("match_config", [])
    new_notifications = 0

    for match in open_matches:
        if not venue_allowed(user, match["_venue_name"]):
            continue
        if not is_joinable_match(match, float(user_level), match_config):
            continue

        key = make_key(match["match_id"], match["_date_str"], match["_start_time_paris"])
        if key in notified_keys:
            continue

        log.info("  ✓ NOUVEAU MATCH : %s %s à %s (niveau %s-%s, %d/%d joueurs)",
                 match["_venue_name"], match["_date_str"], match["_start_time_paris"],
                 match.get("min_level"), match.get("max_level"),
                 match["players_current"], match["players_max"])
        send_telegram(bot_token, chat_id, format_match_message(match))
        notified_keys.add(key)
        new_notifications += 1

    log.info("  >>> %d notification(s) match envoyée(s) à %s <<<", new_notifications, name)
    return purge_old_entries(sorted(notified_keys), date.today())


# ---------------------------------------------------------------------------
# Inscription automatique aux matchs ouverts
# ---------------------------------------------------------------------------

_SKIP_PREFIX = "skip:"
_PROBED: set = set()


def _iso_week(date_str: str) -> tuple:
    return datetime.strptime(date_str, "%Y-%m-%d").isocalendar()[:2]


def auto_join_for_user(user: dict, open_matches: list, joiner, bot_token: str,
                       max_per_week: int) -> list:
    """
    Rejoint automatiquement les matchs compatibles pour un user avec
    auto_join = true. Au plus un match par jour et `max_per_week` par semaine.
    Retourne matches_joined mis à jour (clés "match_id|date|heure", et
    "skip:..." pour les matchs écartés faute de paiement Gymlib).
    """
    joined = list(user.get("matches_joined") or [])
    if not user.get("auto_join") or joiner is None or not joiner.enabled:
        return joined
    user_level = user.get("level")
    if user_level is None:
        log.info("  Auto-join %s : pas de niveau défini, skip.", user["name"])
        return joined

    name, chat_id = user["name"], user["chat_id"]
    match_config = user.get("match_config", [])
    candidates = sorted(
        (m for m in open_matches
         if venue_allowed(user, m["_venue_name"])
         and is_joinable_match(m, float(user_level), match_config)),
        key=lambda m: (m["_date_str"], m["_start_time_paris"]),
    )
    log.info("=== Auto-join %s (mode %s) : %d match(s) candidat(s) ===",
             name, joiner.mode, len(candidates))

    for match in candidates:
        key = make_key(match["match_id"], match["_date_str"], match["_start_time_paris"])
        real = [k for k in joined if not k.startswith(_SKIP_PREFIX)]
        if key in joined or _SKIP_PREFIX + key in joined:
            continue
        if any(k.split("|")[1] == match["_date_str"] for k in real):
            continue  # déjà un match ce jour-là
        week = _iso_week(match["_date_str"])
        if sum(1 for k in real if _iso_week(k.split("|")[1]) == week) >= max_per_week:
            continue

        label = (f"{match['_venue_name']} {match['_date_str']} {match['_start_time_paris']} "
                 f"(niveau {match.get('min_level')}-{match.get('max_level')})")

        if joiner.mode == "probe":
            if key in _PROBED:
                continue
            _PROBED.add(key)
            try:
                result = joiner.join(match)
                log.info("  [probe] %s → moyens proposés : %s", label, result.get("payment_types"))
                send_telegram(bot_token, chat_id,
                              f"🔎 <b>Test auto-inscription</b> (rien n'a été réservé)\n"
                              f"📍 {label}\n"
                              f"Moyens de paiement proposés : {', '.join(result.get('payment_types') or ['?'])}\n"
                              f"Montant : {result.get('amount')}")
            except JoinError as e:
                log.warning("  [probe] %s → %s", label, e)
            break  # un seul test par passage

        try:
            result = joiner.join(match)
        except PaymentNotAllowed as e:
            log.warning("  ✗ %s : %s", label, e)
            joined.append(_SKIP_PREFIX + key)
            send_telegram(bot_token, chat_id,
                          f"⚠️ <b>Match trouvé mais pas rejoint</b>\n"
                          f"{format_match_message(match)}\n"
                          f"Raison : {e}. Rejoins-le à la main si tu veux.")
            continue
        except JoinError as e:
            log.warning("  ✗ Échec inscription %s : %s", label, e)
            continue

        log.info("  ✅ INSCRIT : %s (%s)", label, result.get("payment_type"))
        joined.append(key)
        send_telegram(bot_token, chat_id,
                      f"✅ <b>Inscrit automatiquement !</b>\n"
                      f"{format_match_message(match).split(chr(10), 1)[1]}\n"
                      f"💳 Paiement : {result.get('payment_type')}")
        send_join_email(user.get("email"), match, format_date_fr(match["_date_str"]),
                        result.get("payment_type"))

    return purge_old_entries(sorted(joined), date.today())


# ---------------------------------------------------------------------------
# Boucle principale
# ---------------------------------------------------------------------------

def run_once(config: dict, users: list, db: SupabaseClient, joiner=None) -> list:
    days_ahead = config.get("days_ahead", 7)
    sport_id = config.get("sport_id", "PADEL")
    venues = config.get("venues", [])
    bot_token = config["telegram_bot_token"]

    log.info("Horizon : %d jours | Clubs : %d | Users : %d",
             days_ahead, len(venues), len(users))

    availability_cache = fetch_all_availability(venues, days_ahead, sport_id)

    open_matches = []
    if config.get("match_search", True) and any(
            u.get("notify_matches") or u.get("auto_join") for u in users):
        open_matches = fetch_all_open_matches(venues, days_ahead, sport_id)

    max_per_week = (config.get("auto_join") or {}).get("max_per_week", 2)

    for user in users:
        user["slots_sent"] = check_user(user, availability_cache, bot_token)
        user["matches_joined"] = auto_join_for_user(
            user, open_matches, joiner, bot_token, max_per_week)
        # Un match rejoint (ou écarté) n'est pas re-notifié comme "match ouvert"
        already = {k.replace(_SKIP_PREFIX, "") for k in user["matches_joined"]}
        user["matches_sent"] = sorted(set(user.get("matches_sent", [])) | already)
        if user.get("notify_matches"):
            user["matches_sent"] = check_user_matches(user, open_matches, bot_token)
        try:
            db.save_user_state(user["id"], user["slots_sent"], user.get("matches_sent", []),
                               user.get("matches_joined"))
        except Exception as e:
            log.error("Erreur sauvegarde Supabase pour %s : %s", user["name"], e)

    return users


def main() -> None:
    config = load_config()
    interval_min = config.get("check_interval_min", 15)
    hour_start = config.get("active_hours_start", 8)
    hour_end = config.get("active_hours_end", 22)

    log.info("=" * 60)
    log.info("Démarrage du Watcher (intervalle : %d min)", interval_min)
    log.info("=" * 60)

    db = SupabaseClient()
    users = db.load_users()

    mode = get_mode()
    joiner = PlaytomicJoiner(
        allowed_payment_types=(config.get("auto_join") or {}).get("allowed_payment_types", []),
        mode=mode,
    )
    if mode != "off" and not joiner.enabled:
        log.warning("AUTO_JOIN_MODE=%s mais PLAYTOMIC_EMAIL / PLAYTOMIC_PASSWORD absents : "
                    "inscription automatique désactivée.", mode)
    log.info("Inscription automatique : mode %s", mode if joiner.enabled else "off")

    while True:
        current_hour = datetime.now().hour
        if hour_start <= current_hour < hour_end:
            log.info("--- Nouvelle vérification ---")
            users = run_once(config, users, db, joiner)
            log.info("Prochain check dans %d minutes...", interval_min)
        else:
            log.info("Hors plage horaire (%dh-%dh), pause.", hour_start, hour_end)
        time.sleep(interval_min * 60)


if __name__ == "__main__":
    main()
