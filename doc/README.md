# Documentation HostDeck

<img src="../data/org.nexgen999.HostDeck.png" alt="Icône HostDeck" width="96">

HostDeck installe et gère ton serveur web Fedora sans taper de commande.
Cette documentation décrit chaque service : ce qu'il fait, ce qu'il modifie et
comment vérifier que tout va bien.

## Guide utilisateur

| Sujet | Page |
|---|---|
| 🚀 Installation, mise à jour, désinstallation, icône et menu | [installation.md](installation.md) |
| 🧭 Comment fonctionne HostDeck (architecture, sécurité, cycle des modifications) | [fonctionnement.md](fonctionnement.md) |
| 🌐 Serveur web (Apache, nginx, pare-feu) | [serveur-web.md](serveur-web.md) |
| 🗂️ Sites, hôtes virtuels, certificats auto-signés | [sites.md](sites.md) |
| 🐘 PHP 8.5 et versions parallèles Remi | [php.md](php.md) |
| 🛢️ Bases de données MariaDB | [bases-de-donnees.md](bases-de-donnees.md) |
| 🔐 Accès et domaines (DDNS, Let's Encrypt, reverse proxy) | [acces-domaines.md](acces-domaines.md) |
| 📦 Applications web (WordPress, h5ai) | [applications-web.md](applications-web.md) |
| 🐳 Conteneurs Podman | [conteneurs.md](conteneurs.md) |
| 📁 FTP et SFTP | [ftp-sftp.md](ftp-sftp.md) |
| ✉️ Messagerie (Postfix, Dovecot, OpenDKIM) | [messagerie.md](messagerie.md) |
| 📜 Journal des commandes | [journal.md](journal.md) |
| 🩺 Dépannage et limites connues | [depannage.md](depannage.md) |

## Suivi du projet

- [Journal des modifications](../CHANGELOG.md)
- [Suivi d'avancement](AVANCEMENT.md)

## Principe commun à tous les services

Chaque action qui modifie le système suit le même cycle :

1. **Aperçu** : HostDeck montre la commande ou le fichier de configuration exact.
2. **Confirmation** : rien n'est écrit sans ton accord.
3. **Sauvegarde** : l'état existant part dans `/etc/hostdeck/backups/`.
4. **Écriture atomique** : fichier temporaire puis renommage.
5. **Test** : `httpd -t`, `nginx -t`, `php-fpm -t`, `sshd -t`, `postfix check`,
   `doveconf -n` selon le service.
6. **Rechargement** : `systemctl reload` ou `restart` sur l'unité concernée.
7. **Annulation** : si un test ou le rechargement échoue, l'état précédent est
   remis en place.
8. **Journal** : l'action est inscrite dans le journal des commandes, sans
   aucun mot de passe ni secret.

## Icônes de services

Les icônes de services viennent de [dashboardicons.com](https://dashboardicons.com/)
(projet `homarr-labs/dashboard-icons`) et sont stockées dans
`data/icons/services/` :

| Icône | Service | Icône | Service |
|---|---|---|---|
| <img src="../data/icons/services/apache.svg" width="28"> | Apache | <img src="../data/icons/services/nginx.svg" width="28"> | nginx |
| <img src="../data/icons/services/php.svg" width="28"> | PHP | <img src="../data/icons/services/mariadb.svg" width="28"> | MariaDB |
| <img src="../data/icons/services/wordpress.svg" width="28"> | WordPress | <img src="../data/icons/services/h5ai.svg" width="28"> | h5ai |
| <img src="../data/icons/services/podman.svg" width="28"> | Podman | <img src="../data/icons/services/docker.svg" width="28"> | Docker |
| <img src="../data/icons/services/filezilla.svg" width="28"> | FTP | <img src="../data/icons/services/lets-encrypt.svg" width="28"> | Let's Encrypt |
| <img src="../data/icons/services/postfix.svg" width="28"> | Postfix | <img src="../data/icons/services/dovecot.svg" width="28"> | Dovecot |

L'icône du projet est **Synology Webstation**
(<https://dashboardicons.com/icons/synology-webstation>), disponible en PNG
uniquement sur le site : `data/org.nexgen999.HostDeck.png`.
