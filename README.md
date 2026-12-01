# Calendrier ICS Opéra Orchestre Montpellier 2026-2027

Un calendrier auquel on s'abonne par URL, mis à jour automatiquement chaque jour
à partir du site de l'Opéra (dates, horaires, lieu, durée, tarifs, statut Complet/Annulé).

## Installation (une seule fois)

1. Crée un compte sur github.com, puis un dépôt **public** nommé `opera-agenda`.
2. Envoie-y `scrape.py`, `requirements.txt` et `README.md` (**Add file → Upload files**).
3. Crée le fichier `.github/workflows/update.yml` : **Add file → Create new file**, tape ce chemin
   exactement dans le champ du nom, colle le contenu du fichier `update.yml` du zip, puis **Commit changes**.
4. **Settings → Pages → Source : GitHub Actions**.
5. Onglet **Actions → Mise à jour quotidienne de l'agenda → Run workflow** (3 à 5 minutes).

Ton calendrier est alors à l'adresse :
`https://TON-PSEUDO.github.io/opera-agenda/agenda.ics`

Il se met à jour tout seul chaque matin.

## S'abonner

- **Google Agenda** (sur ordinateur) : Autres agendas (+) → À partir de l'URL.
- **Apple Calendrier** : Fichier → Nouvel abonnement à un calendrier.
- **Outlook** : Ajouter un calendrier → S'abonner à partir du Web.

Le logiciel de calendrier décide lui-même de son rythme de rafraîchissement
(souvent 12 à 24 h pour Google).

## Notes

- Les spectacles annulés restent dans le flux avec `[ANNULÉ]` ; les dates passées sont conservées.
- Si le site change de structure, le scraper s'arrête sans rien publier : l'ancien calendrier reste en ligne.
- Si l'étape 5 affiche une croix rouge, ouvre l'exécution et copie les dernières lignes du message d'erreur.
- Chaque saison : changer `LIST_URL` et `SEASON_START_YEAR` en haut de `scrape.py`.
- Les anomalies (pas d'horaire, lieu absent…) sont listées à la fin du log de l'Action.
