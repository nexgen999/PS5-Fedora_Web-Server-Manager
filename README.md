# HostDeck

**Installe et gère ton serveur web Fedora sans taper de commande.**

HostDeck est une application de bureau GTK4 + libadwaita (Python / PyGObject) pour Fedora.
Elle se veut simple d'usage, comme l'interface DSM d'un NAS Synology : tu coches, tu cliques, l'app installe et configure.
L'interface est disponible en français et en anglais.

Le projet est autonome. Le dépôt GitHub est `nexgen999/PS5-Fedora_Web-Server-Manager`.

## État actuel : étapes 0, 1 et 2 livrées

- **Étape 0 — squelette** : fenêtre libadwaita avec barre latérale et 12 pages, traductions FR/EN, préférences utilisateur, page À propos, icône, fichier `.desktop`, build Meson, captures de test.
- **Étape 1 — moteur** : couche moteur sans GTK, assistant privilégié lancé par polkit (`pkexec`), journal des commandes (JSONL), tableau de bord **en lecture seule**, page Journal avec filtre et export, page Réglages avec changement de langue immédiat.
- **Étape 2 — serveur web** : page **Serveur web** :
  - installer Apache (`httpd` + `mod_ssl`) ou nginx (`nginx`) avec un aperçu de la commande avant confirmation ; si aucun autre serveur n'est actif, il est activé et démarré ; sinon il reste seulement installé ;
  - démarrer, arrêter, redémarrer (confirmation avant chaque action) ;
  - tester la configuration (`httpd -t` ou `nginx -t`) et afficher la sortie complète ;
  - basculer proprement d'un serveur à l'autre : test de la configuration cible, sauvegarde dans `/etc/hostdeck/backups/webserver-…`, arrêt/désactivation de l'ancien, activation/démarrage du nouveau, et **retour automatique** à l'ancien serveur si le démarrage échoue ;
  - ouvrir les ports 80 et 443 dans firewalld (`--permanent --add-service=http/https`, `--reload`) avec état actuel des ports ;
  - lister les dernières sauvegardes de configuration (10 conservées par type).
  Les sites et leurs fichiers ne sont pas convertis lors de la bascule : c'est prévu à l'étape 3.

Les autres pages affichent « Page en préparation » avec l'étape prévue :

| Étape | Contenu |
|---|---|
| 3 | Sites : hôtes virtuels, dossiers `/srv/www/hostdeck/<nom>`, PHP 8.5, HTTPS |
| 4 | PHP 8.3 / 8.4 / 8.5 / 8.6 en parallèle (Remi), extensions, pools, réglages |
| 5 | MariaDB : bases, utilisateurs, mots de passe générés |
| 6 | Accès et domaines : DDNS changeip, Let's Encrypt, reverse proxy HTTPS |
| 7 | Applications web : WordPress, h5ai |
| 8 | Conteneurs : Podman ou Docker, formulaire et compose |
| 9 | FTP : vsftpd |
| 10 | Mail : Postfix, Dovecot, OpenDKIM |

### Actions de l'assistant (`hostdeck/helper/actions.py`)

| Action | Root | Effet |
|---|---|---|
| `system.info`, `systemd.status`, `firewall.web_status`, `backup.list` | non | lecture seule |
| `systemd.control` | oui | `systemctl start/stop/restart/reload` sur une unité de la liste blanche |
| `webserver.test` | oui | `httpd -t` ou `nginx -t` |
| `webserver.install` | oui | `dnf install -y` des paquets du serveur, test de conf, activation si aucun autre serveur n'est actif |
| `webserver.switch` | oui | sauvegarde, test, arrêt de la source, démarrage de la cible, annulation si échec |
| `firewall.open_web` | oui | ouverture de `http` et `https` dans firewalld |
| `backup.create` | oui | copie de `/etc/httpd/conf/httpd.conf`, `/etc/httpd/conf.d`, `/etc/nginx/nginx.conf`, `/etc/nginx/conf.d`, `/etc/hostdeck/settings.json` |

## Captures

- `captures/01-tableau-de-bord-reel.png` : tableau de bord réel dans le conteneur de test (sans systemd, sans polkit).
- `captures/02-tableau-de-bord-demo.png` : aperçu avec données d'exemple (`--demo`), bandeau « Mode démo » visible.
- `captures/03-journal-demo.png` : journal des commandes en mode démo.
- `captures/04-reglages.png` : réglages (langue, chemins, à propos).
- `captures/05-sites-en-preparation.png` : page d'une étape future.
- `captures/06-dashboard-en.png` : tableau de bord en anglais.
- `captures/07-serveur-web-demo.png` : page Serveur web en mode démo (Apache actif, nginx installé, pare-feu, sauvegardes).
- `captures/08-serveur-web-reel.png` : page Serveur web réelle dans le conteneur de test (sans systemd ni dnf).
- `captures/09-serveur-web-demo-en.png` : page Serveur web en anglais.

## Prérequis (Fedora)

```bash
sudo dnf install python3-gobject gtk4 libadwaita polkit
```

Les étapes suivantes ajouteront les paquets des services (httpd ou nginx, php, mariadb-server, etc.) au moment de leur installation depuis l'application.

## Lancer depuis les sources

```bash
python3 -m hostdeck                # ouvre l'application
python3 -m hostdeck --demo         # données d'exemple, aucune commande réelle
python3 -m hostdeck --lang en      # force l'anglais pour la session
python3 -m hostdeck --help
```

Options utiles pour les tests : `--page <id>`, `--width <px>`, `--height <px>`, `--screenshot <fichier.png>` (enregistre une capture puis quitte).

## Installation système

```bash
meson setup builddir --prefix=/usr
ninja -C builddir
sudo meson install -C builddir
```

Le préfixe `/usr` est important : la politique polkit autorise l'assistant à l'emplacement `/usr/libexec/hostdeck/hostdeck-helper`.

L'installation place :

- `hostdeck` dans `/usr/bin` et le paquet Python dans le dossier de `python3` ;
- l'assistant dans `/usr/libexec/hostdeck/hostdeck-helper` ;
- la politique polkit `org.nexgen999.HostDeck.policy` (action `org.nexgen999.HostDeck.helper`) ;
- l'icône, le `.desktop`, les métadonnées AppStream et `style.css`.

L'application elle-même ne tourne **jamais en root**.
Pour les actions système, elle appelle l'assistant via `pkexec` ; l'assistant n'accepte qu'une liste fermée d'actions (`hostdeck/helper/actions.py`), valide chaque paramètre et ne passe jamais par un shell.

Journal :

- `/var/log/hostdeck/commands.jsonl` : actions privilégiées, écrites par l'assistant (root:root, mode 0640) ;
- `~/.local/state/hostdeck/commands.jsonl` : lectures locales ;
- les valeurs sensibles (mot de passe, jeton, clé) sont remplacées par `***` avant écriture.

Configuration future : `/etc/hostdeck/`, sauvegardes dans `/etc/hostdeck/backups/`, sites par défaut dans `/srv/www/hostdeck/<nom>`.

## Traductions

Le français est la langue source. L'anglais est dans `po/en.po` (et `po/fr.po` reprend le français pour les relectures).
Les fichiers `.mo` sont compilés sans `msgfmt` :

```bash
python3 tools/compile_mo.py
```

Un test vérifie que chaque chaîne `_("…")` du code existe dans les deux `.po` avec une traduction non vide et les mêmes `{placeholders}`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

90 tests couvrent : journal (fusion, tri, secrets masqués, export), chemins et préférences, lecture système (os-release, mémoire, SELinux, systemd, firewalld), assistant (liste blanche d'actions, unités et verbes refusés, refus sans root, journalisation), appelant polkit (codes 126/127, réponses invalides), collecte du tableau de bord, serveur web (test de configuration, installation avec ou sans autre serveur actif, échecs dnf/test/démarrage, bascule avec sauvegarde, échecs et retour arrière, état activé/arrêté, pare-feu, sauvegardes et purge), traductions complètes.

## Limites connues et vérifications sur une vraie Fedora

L'espace de développement ne fournit ni systemd, ni polkit, ni root, ni SELinux actif. Les captures réelles montrent donc l'état « système indisponible ».
À vérifier sur la machine Fedora cible :

- lancement réel sous Wayland et X11 ;
- `pkexec /usr/libexec/hostdeck/hostdeck-helper` avec la politique installée (fenêtre d'authentification polkit, action `systemd.control`) ;
- lecture de l'état réel des services via `systemctl show` et affichage des unités installées ;
- lecture du journal système `/var/log/hostdeck/commands.jsonl` par un utilisateur du groupe prévu (sinon un bandeau l'indique) ;
- icônes Adwaita sur Fedora 45, taille de fenêtre et lisibilité ;
- étape 2 : `dnf install -y httpd mod_ssl` / `nginx`, `httpd -t`, `nginx -t`, `systemctl enable --now`, `firewall-cmd --permanent --add-service=http/https` et le retour automatique en cas d'échec de démarrage ;
- le bouton « Tester la configuration » et les actions système demandent les droits root via polkit (une seule fenêtre d'authentification, mémorisée quelques minutes par polkit).

## Feuille de route détaillée

Voir les étapes 2 à 10 dans le tableau ci-dessus. Chaque étape ajoute des actions d'assistant testées, un aperçu avant modification, une sauvegarde dans `/etc/hostdeck/backups/`, un test de configuration et une annulation en cas d'échec.

## Licence

MIT — voir [LICENSE](LICENSE). © 2026 nexgen999.
