# Rejoindre le Padel Watcher 🎾

Tu veux recevoir une notification Telegram dès qu'un terrain de padel se libère,
ou qu'un match ouvert à ton niveau cherche des joueurs ? Voici la marche à suivre
(2 minutes).

## 1. Démarre le bot Telegram

1. Ouvre Telegram et cherche le bot : **`<nom_du_bot>`** *(demande le nom exact à Pierre)*
2. Appuie sur **Démarrer** (ou envoie `/start`)

⚠️ Cette étape est **obligatoire** : un bot Telegram ne peut pas t'écrire tant que
tu ne lui as pas envoyé un premier message.

## 2. Récupère ton Chat ID

Envoie un message au bot **@userinfobot** sur Telegram : il te répond ton `Id`
(un nombre, ex: `123456789`). C'est ton **Chat ID**.

## 3. Envoie tes infos à Pierre

Envoie-lui :

| Info | Exemple |
|------|---------|
| Ton prénom | Alice |
| Ton Chat ID | 123456789 |
| Ton niveau Playtomic | 3.5 *(visible sur ton profil dans l'app)* |
| Tes créneaux souhaités (jours + heures de début) | mardi/jeudi à 19:00 ou 20:00 |
| Matchs ouverts : oui/non, et sur quelles plages | oui, mar/jeu/sam entre 18h et 21h30 |
| Clubs (optionnel, sinon tous) | Paris Padel, Casa Padel St Denis |

## 4. C'est tout !

Pierre t'ajoute à la base, et tu recevras :

- 🎾 **Terrain disponible** : un créneau correspondant à tes horaires vient de se libérer, avec le lien de réservation.
- 🏟 **Match ouvert** *(si activé)* : un match "Chercher un match" avec une place libre **et compatible avec ton niveau**, avec le lien pour le rejoindre.

Chaque créneau/match n'est notifié qu'une seule fois — pas de spam.

---

## Pour l'admin : ajouter le user

Dans Supabase → SQL Editor :

```sql
insert into users (name, chat_id, level, notify_matches, slots_config, match_config, venues)
values (
  'Alice',
  '123456789',
  3.5,
  true,
  '[{"days": ["mardi", "jeudi"], "start_times": ["19:00", "20:00"], "duration_min": 90}]',
  '[{"days": ["mardi", "jeudi", "samedi"], "time_min": "18:00", "time_max": "21:30"}]',
  null  -- null = tous les clubs, sinon '["Paris Padel"]'
);
```

Aucun redéploiement nécessaire : le prochain run GitHub Actions prend le user en compte.
