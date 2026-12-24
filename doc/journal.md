# Journal des commandes

Page **Journal** : toutes les actions faites par HostDeck, en lecture et en
export.

## Deux fichiers JSONL

| Fichier | Auteur | Mode | Contenu |
|---|---|---|---|
| `/var/log/hostdeck/commands.jsonl` | assistant (root) | 0640 root | actions privilégiées |
| `~/.local/state/hostdeck/commands.jsonl` | application | utilisateur | lectures locales |

La page lit les deux fichiers, les fusionne et les trie par date.

## Filtres

- **Résultat** : OK ou échec.
- **Portée** : préfixe de l'action (`system`, `systemd`, `webserver`, `sites`,
  `php`, `db`, `ddns`, `cert`, `apps`, `containers`, `ftp`, `mail`…).
- **Recherche texte** sur l'action, la commande et l'erreur.

La taille du journal utilisateur est affichée dans la page.

## Export texte

Bouton **Exporter le journal** :

- fichier `.txt` horodaté dans `~/.local/state/hostdeck/exports/` :
  `journal-AAAAMMJJ-HHMMSS.txt` ;
- en-tête `# HostDeck — journal des commandes`, date d'export, nombre d'entrées ;
- une ligne par entrée : horodatage, `OK`/`ECHEC`, action, portée, utilisateur,
  origine (`root` ou `utilisateur`), code, durée, commande et erreur éventuelle ;
- si un filtre est actif, seules les entrées affichées sont exportées ;
- la taille du fichier exporté est affichée dans la notification.

## Rotation

Avant chaque écriture, si le fichier dépasse **1 Mo** :

1. `commands.jsonl` devient `commands.jsonl.1` ;
2. les anciens glissent jusqu'à `commands.jsonl.5` ;
3. le plus ancien au-delà de 5 fichiers est supprimé.

La rotation s'applique aux deux journaux et reste silencieuse en cas d'erreur de
droits. Elle est aussi disponible comme fonction (`rotate_journal()`).

## Secrets

Aucun mot de passe, jeton ou clé n'est écrit : les champs sensibles sont
remplacés par `***` avant écriture (`sanitize_params`).

## Si le journal système est illisible

`/var/log/hostdeck/commands.jsonl` est en 0640 root : ajoute l'utilisateur au
groupe `hostdeck` (créé par le paquet RPM) ou lis-le en root.

## Journal des modifications de HostDeck

À ne pas confondre avec le **Journal des modifications** du menu principal, qui
affiche `CHANGELOG.md` (versions et étapes du projet).
