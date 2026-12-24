# <img src="data/org.nexgen999.HostDeck.png" alt="HostDeck" width="48"> HostDeck

**Installe et gère ton serveur web Fedora sans taper de commande.**

[![Fedora](https://img.shields.io/badge/Fedora-41%2B-51A2DA?logo=fedora&logoColor=white)](https://fedoraproject.org/)
[![GTK4](https://img.shields.io/badge/GTK4-libadwaita-3584E4?logo=gnome&logoColor=white)](https://gnome.pages.gitlab.gnome.org/libadwaita/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Version](https://img.shields.io/badge/version-0.1.0-brightgreen)](CHANGELOG.md)
[![Licence](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-487%20OK-success)](tests/)

HostDeck est une application de bureau GTK4 + libadwaita (Python / PyGObject)
pour Fedora. Elle se veut simple d'usage, comme l'interface DSM d'un NAS
Synology : tu coches, tu cliques, l'application installe et configure.
Interface disponible en français et en anglais.

<img src="data/org.nexgen999.HostDeck.png" alt="Icône du projet" width="96">

> **Icône du projet** : *Synology Webstation* —
> <https://dashboardicons.com/icons/synology-webstation>.
> Les icônes des services viennent aussi de
> [dashboardicons.com](https://dashboardicons.com/).

## Installation en une ligne

```bash
git clone https://github.com/nexgen999/PS5-Fedora_Web-Server-Manager.git ~/PS5-Fedora_Web-Server-Manager && cd ~/PS5-Fedora_Web-Server-Manager && bash tools/install.sh
```

`bash tools/install.sh` est volontaire : les fichiers sur GitHub ne gardent pas
toujours le droit d'exécution. Le script rend tous les scripts exécutables,
installe les dépendances, crée l'**icône dans le menu Applications** et le
**raccourci sur le bureau**, puis lance HostDeck. Il faut Fedora, `git` et
`sudo`.

Ajoute `--install-system` à la fin de la commande pour installer aussi dans
`/usr` (requis pour l'assistant privilégié polkit).

**Désinstaller** : clic droit sur l'icône → **Désinstaller HostDeck**, ou :

```bash
bash ~/PS5-Fedora_Web-Server-Manager/tools/uninstall.sh --yes --purge && rm -rf ~/PS5-Fedora_Web-Server-Manager
```

**Mise à jour** : automatique au lancement. HostDeck lit la dernière révision
de `main` sur GitHub ; s'il y en a une plus récente, il la télécharge, se met à
jour et **se relance tout seul**. Hors ligne ou paquet RPM : rien ne bloque.
Détails : [doc/installation.md](doc/installation.md).

## Les services, en un coup d'œil

| Page | Icône | Ce que ça fait | Doc |
|---|---|---|---|
| **Serveur web** | <img src="data/icons/services/apache.svg" width="22"> <img src="data/icons/services/nginx.svg" width="22"> | Installer Apache ou nginx, démarrer/arrêter, tester, basculer, ouvrir 80/443 | [serveur-web.md](doc/serveur-web.md) |
| **Sites** | <img src="data/icons/services/nginx.svg" width="22"> | Hôtes virtuels Apache/nginx, PHP-FPM par site, HTTPS, certificat auto-signé | [sites.md](doc/sites.md) |
| **PHP** | <img src="data/icons/services/php.svg" width="22"> | PHP 8.5 système + Remi 8.3/8.4/8.6 à côté, extensions, réglages, RAM | [php.md](doc/php.md) |
| **Bases de données** | <img src="data/icons/services/mariadb.svg" width="22"> | MariaDB, durcissement, bases + utilisateurs, sauvegarde, liaison aux sites | [bases-de-donnees.md](doc/bases-de-donnees.md) |
| **Accès et domaines** | <img src="data/icons/services/lets-encrypt.svg" width="22"> | DDNS changeip ou URL perso, Let's Encrypt, renouvellement, reverse proxy | [acces-domaines.md](doc/acces-domaines.md) |
| **Applications web** | <img src="data/icons/services/wordpress.svg" width="22"> <img src="data/icons/services/h5ai.svg" width="22"> | WordPress (base et mot de passe auto) et h5ai | [applications-web.md](doc/applications-web.md) |
| **Conteneurs** | <img src="data/icons/services/podman.svg" width="22"> <img src="data/icons/services/docker.svg" width="22"> | Podman rootless, conteneurs, images, création guidée, proxy | [conteneurs.md](doc/conteneurs.md) |
| **FTP** | <img src="data/icons/services/filezilla.svg" width="22"> | vsftpd, comptes chrootés, TLS, ports passifs, SFTP sur le port 22 | [ftp-sftp.md](doc/ftp-sftp.md) |
| **Messagerie** | <img src="data/icons/services/postfix.svg" width="22"> <img src="data/icons/services/dovecot.svg" width="22"> | Postfix, Dovecot, OpenDKIM, comptes, DKIM, DNS, relais SMTP | [messagerie.md](doc/messagerie.md) |
| **Journal** | — | Journal des commandes, filtres, export `.txt`, rotation 1 Mo | [journal.md](doc/journal.md) |
| **Réglages** | — | Langue, chemins, à propos, **Journal des modifications** (`CHANGELOG.md`) | [fonctionnement.md](doc/fonctionnement.md) |

Toutes ces actions suivent le même principe : **aperçu → confirmation →
sauvegarde → test → rechargement → annulation en cas d'échec → journal**.
Explications complètes : [doc/fonctionnement.md](doc/fonctionnement.md).

## Sécurité en bref

- L'application **ne tourne jamais en root** ; les actions système passent par
  l'assistant `/usr/libexec/hostdeck/hostdeck-helper` via polkit (`pkexec`).
- Liste fermée d'actions, paramètres validés, **jamais de shell**.
- Mots de passe générés, écrits en **0600** dans `/etc/hostdeck/secrets/`,
  affichés une seule fois, jamais journalisés.
- Sauvegardes dans `/etc/hostdeck/backups/`, sites par défaut dans
  `/srv/www/hostdeck/<nom>` en 0755.

## Documentation

Tout est dans [`doc/`](doc/README.md) :

- [Installation, mise à jour, désinstallation](doc/installation.md)
- [Fonctionnement et sécurité](doc/fonctionnement.md)
- Une page par service (tableau ci-dessus)
- [Journal](doc/journal.md) et [Dépannage](doc/depannage.md)
- [Suivi d'avancement](doc/AVANCEMENT.md) et [Journal des modifications](CHANGELOG.md)

## Développement

```bash
python3 -m hostdeck                  # lancer depuis les sources
python3 -m hostdeck --demo           # données d'exemple, aucune commande réelle
python3 -m hostdeck --no-update      # sans contrôle de mise à jour
python3 -m unittest discover -s tests -v
```

- `hostdeck/engine/` : moteur sans GTK ; `hostdeck/helper/` : assistant polkit ;
  `hostdeck/ui/` : interface GTK4 ; `data/` : icônes, `style.css`, `.desktop`.
- Traductions : `po/fr.po` et `po/en.po`, lues directement (aucun `.mo` requis).
- Paquet RPM : `rpmbuild -ba rpm/hostdeck.spec` (détails dans
  [doc/installation.md](doc/installation.md)).
- Scripts : `tools/install.sh`, `tools/uninstall.sh`, `tools/screenshots.sh`.

État : **étapes 0 à 11 livrées**, plus l'**étape 12** (icône Synology
Webstation, icônes de services, menu Désinstaller, mise à jour automatique,
documentation, journal des modifications dans l'application).

## Dépannage rapide

Port 80 occupé, SELinux désactivé, IP résidentielle en messagerie, PHP Remi
absent, assistant introuvable : voir [doc/depannage.md](doc/depannage.md).

## Licence

MIT — voir [LICENSE](LICENSE). © 2026 nexgen999.
