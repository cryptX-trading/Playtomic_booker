# Playtomic Padel Watcher

Surveille automatiquement :

1. **Les terrains disponibles** sur Playtomic et Anybuddy → notification Telegram dès qu'un créneau correspondant à tes préférences se libère.
2. **Les matchs ouverts** (partie "Chercher un match" de Playtomic) → notification dès qu'un match avec une place libre **et compatible avec ton niveau** apparaît.

**Multi-utilisateurs** : chaque user a ses propres créneaux, son niveau, ses clubs et son chat Telegram, le tout stocké dans Supabase. Tourne sur **GitHub Actions** (gratuit, fonctionne même Mac éteint).

---

## Structure du projet

```
playtomic-watcher/
├── .github/workflows/check_availability.yml  # Scheduler GitHub Actions
├── api/
│   ├── base_client.py        # Interface PlatformClient (slots + matchs)
│   ├── playtomic_client.py   # Client Playtomic (dispo + matchs ouverts)
│   ├── anybuddy_client.py    # Client Anybuddy (dispo)
│   └── supabase_client.py    # Base users (Supabase)
├── booking_manager.py        # Orchestrateur : fetch, filtres, notifications
├── config.yaml               # Clubs surveillés + réglages globaux
├── supabase/schema.sql       # Schéma de la table users
├── ONBOARDING.md             # Procédure à envoyer aux nouveaux users
└── tests/
```

---

## Architecture

```
GitHub Actions (cron)
   └── booking_manager.py
         ├── config.yaml ............ clubs à surveiller (partagés)
         ├── Supabase (table users) . préférences + état par user
         ├── API Playtomic .......... terrains dispo + matchs ouverts
         ├── API Anybuddy ........... terrains dispo
         └── Telegram Bot ........... notifications par chat_id
```

- Les **clubs** sont globaux ([config.yaml](config.yaml)) ; chaque user peut s'y restreindre via sa colonne `venues`.
- Les **préférences** sont par user dans Supabase :
  - `slots_config` : créneaux terrains désirés (jours, heures de début, durée min) ;
  - `level` + `notify_matches` + `match_config` : matchs ouverts (le niveau du user doit rentrer dans la fourchette du match, et il doit rester une place) ;
- L'**anti-doublon** est par user (`slots_sent`, `matches_sent`), purgé automatiquement des dates passées.

---

## Inscription automatique aux matchs ouverts

Pour les users avec `auto_join = true`, le script **rejoint** lui-même les matchs
ouverts compatibles (au lieu de seulement notifier), via le compte Playtomic
défini dans les secrets `PLAYTOMIC_EMAIL` / `PLAYTOMIC_PASSWORD` (un seul compte).

- Filtres : fenêtres `match_config` (jours + heures de début), niveau du user dans
  la fourchette du match, et niveau moyen du match dans
  `[level_avg_min, level_avg_max]` si la règle les définit.
- Limites : 1 match par jour, `auto_join.max_per_week` par semaine (config.yaml).
- **Paiement** : le match n'est confirmé que si un moyen listé dans
  `auto_join.allowed_payment_types` (Gymlib, pass) est proposé, ou si le montant
  est 0. Carte bancaire et porte-monnaie sont toujours refusés : le match est
  alors signalé sur Telegram pour inscription manuelle.

**E-mail** : après chaque inscription réelle, un e-mail « Match de padel » (lieu,
date, horaire) part vers la colonne `email` du user. Envoi via Gmail SMTP avec
les secrets `SMTP_USER` (adresse Gmail d'envoi) et `SMTP_PASSWORD` (mot de passe
d'application Gmail). Sans ces secrets ou sans `email`, rien n'est envoyé.

Mode réglé par la **variable** GitHub `AUTO_JOIN_MODE` (Settings → Secrets and
variables → Actions → Variables) :

| Mode | Effet |
|------|-------|
| `off` (défaut) | Notifications seules, comme avant |
| `probe` | Prépare l'inscription à un match, **sans confirmer**, et envoie sur Telegram les moyens de paiement proposés. Sert à trouver le nom de Gymlib |
| `on` | Inscription réelle |

Mise en route : migration SQL dans [supabase/schema.sql](supabase/schema.sql) →
secrets Playtomic → `AUTO_JOIN_MODE=probe` → lire le message Telegram → ajouter
le type Gymlib dans `allowed_payment_types` → `AUTO_JOIN_MODE=on`.

⚠️ API Playtomic non officielle : elle peut changer sans préavis, et son usage
automatisé n'est pas prévu par les conditions d'utilisation de Playtomic.

---

## Ajouter un utilisateur

Envoie-lui [ONBOARDING.md](ONBOARDING.md). En résumé :

1. Il envoie `/start` au bot Telegram (obligatoire, sinon le bot ne peut pas lui écrire) ;
2. Il récupère son Chat ID via **@userinfobot** ;
3. Il te transmet : prénom, chat ID, niveau Playtomic, créneaux souhaités, matchs ouverts oui/non, clubs ;
4. Tu l'insères dans Supabase (requête toute prête dans [supabase/schema.sql](supabase/schema.sql) et [ONBOARDING.md](ONBOARDING.md)).

Aucun redéploiement : le prochain run le prend en compte.

---

## Configuration d'un user (table `users` Supabase)

| Colonne | Exemple | Rôle |
|---------|---------|------|
| `name` | `Pierre` | Affichage dans les logs |
| `chat_id` | `123456789` | Destination Telegram |
| `level` | `4.2` | Niveau Playtomic — requis pour les matchs ouverts |
| `notify_matches` | `true` | Active les notifications de matchs ouverts |
| `venues` | `["Paris Padel"]` ou `null` | Restreint aux clubs listés (`null` = tous) |
| `slots_config` | `[{"days": ["mardi"], "start_times": ["19:00"], "duration_min": 90}]` | Créneaux terrains désirés |
| `match_config` | `[{"days": ["mardi"], "time_min": "18:00", "time_max": "21:30"}]` | Fenêtres pour les matchs (`[]` = tout accepter) |
| `slots_sent` / `matches_sent` | géré par le script | Anti-doublons |

Les jours s'écrivent en français ou en anglais.

### Filtre de niveau des matchs

Un match ouvert est notifié si `min_level ≤ ton niveau ≤ max_level`. Un match
sans fourchette annoncée est considéré ouvert à tous (mention "Niveau non
précisé" dans la notification). Un match complet n'est jamais notifié.

---

## Setup initial (une seule fois)

### 1. Bot Telegram

1. Sur Telegram, cherche **@BotFather** → `/newbot` → note le **token**.

### 2. Base Supabase

1. Crée un projet sur [supabase.com](https://supabase.com) (plan gratuit).
2. SQL Editor → colle et exécute [supabase/schema.sql](supabase/schema.sql).
3. Note l'**URL du projet** et la **clé service_role** (Settings → API).

### 3. Trouver le `tenant_id` d'un club Playtomic

1. [playtomic.io](https://playtomic.io) → cherche le club → DevTools (F12) → onglet **Network**.
2. Recharge la page → cherche une requête vers `api.playtomic.io/v1/availability` → copie `tenant_id`.

### 4. Secrets GitHub

Dans le repo : **Settings → Secrets and variables → Actions** :

- `TELEGRAM_BOT_TOKEN`
- `SUPABASE_URL`
- `SUPABASE_KEY`

### 5. Activer GitHub Actions

Onglet **Actions** → workflow **Check Playtomic Availability** → **Run workflow** pour tester.

---

## Tester manuellement

```bash
pip install -r requirements.txt

export TELEGRAM_BOT_TOKEN="ton_token"
export SUPABASE_URL="https://xxx.supabase.co"
export SUPABASE_KEY="ta_cle"

python booking_manager.py

# Tests hors-ligne (parsing + filtres matchs)
python tests/test_open_matches.py
```

### Exemples de notifications

```
🎾 Terrain disponible !            🏟 Match ouvert — 1 place(s) !
📍 Paris Padel                     📍 Paris Padel
📅 Jeudi 19 mars à 19:00 (90 min)  📅 Lundi 20 juillet à 19:00 (90 min)
💶 24.0 EUR                        📊 Niveau 3.8 – 4.5
🔗 Réserver                        👥 3/4 joueurs
                                   🔗 Rejoindre le match
```

---

## Dépannage

| Problème | Solution |
|----------|----------|
| Pas de notification reçue | Vérifie les logs dans l'onglet Actions |
| Un user ne reçoit rien | A-t-il bien envoyé `/start` au bot ? Son `chat_id` est-il correct ? |
| Pas de notifications de matchs | `notify_matches = true` et `level` renseigné dans Supabase ? `match_search: true` dans config.yaml ? |
| Erreur secrets manquants | Vérifie `TELEGRAM_BOT_TOKEN`, `SUPABASE_URL`, `SUPABASE_KEY` dans Settings |
| Aucun créneau détecté | Vérifie le `tenant_id` et le `slots_config` du user |
| Le workflow ne se lance pas | GitHub désactive les crons des repos inactifs — relance-le manuellement |
| Doublons de notifications | Vide `slots_sent` / `matches_sent` du user dans Supabase |
