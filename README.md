# HostDeck

**Installe et gère ton serveur web Fedora sans taper de commande.**

HostDeck est une application de bureau GTK4 + libadwaita (Python / PyGObject) pour Fedora.
Elle se veut simple d'usage, comme l'interface DSM d'un NAS Synology : tu coches, tu cliques, l'app installe et configure.
L'interface est disponible en français et en anglais.

Le projet est autonome. Le dépôt GitHub est `nexgen999/PS5-Fedora_Web-Server-Manager`.

## État actuel : étapes 0 à 11 livrées

- **Étape 0 — squelette** : fenêtre libadwaita avec barre latérale et 12 pages, traductions FR/EN, préférences utilisateur, page À propos, icône, fichier `.desktop`, build Meson, captures de test.
- **Étape 1 — moteur** : couche moteur sans GTK, assistant privilégié lancé par polkit (`pkexec`), journal des commandes (JSONL), tableau de bord **en lecture seule**, page Journal avec filtre et export, page Réglages avec changement de langue immédiat.
- **Étape 2 — serveur web** : page **Serveur web** :
  - installer Apache (`httpd` + `mod_ssl`) ou nginx (`nginx`) avec un aperçu de la commande avant confirmation ; si aucun autre serveur n'est actif, il est activé et démarré ; sinon il reste seulement installé ;
  - démarrer, arrêter, redémarrer (confirmation avant chaque action) ;
  - tester la configuration (`httpd -t` ou `nginx -t`) et afficher la sortie complète ;
  - basculer proprement d'un serveur à l'autre : test de la configuration cible, sauvegarde dans `/etc/hostdeck/backups/webserver-…`, arrêt/désactivation de l'ancien, activation/démarrage du nouveau, et **retour automatique** à l'ancien serveur si le démarrage échoue ;
  - ouvrir les ports 80 et 443 dans firewalld (`--permanent --add-service=http/https`, `--reload`) avec état actuel des ports ;
  - lister les dernières sauvegardes de configuration (10 conservées par type).
  La bascule de serveur web ne convertit pas les sites existants : chaque site a son serveur cible, modifiable depuis la page Sites.
- **Étape 3 — sites et PHP 8.5** : page **Sites** :
  - liste des sites (nom, domaines, serveur, version PHP, actif/inactif, HTTPS) avec les actions **Modifier**, **Activer/Désactiver**, **Tester la configuration**, **Ouvrir dans le navigateur**, **Copier l'URL**, **Supprimer** ;
  - bouton **Nouveau site** : formulaire guidé (nom, domaines et alias, dossier racine avec bouton Parcourir, serveur cible qui suit le serveur actif, version PHP ou aucun, pool par site ou partagé,
redirection HTTP → HTTPS, certificat aucun ou auto-signé) et **aperçu complet du fichier de configuration avant validation** ;
  - génération des hôtes virtuels **Apache et nginx**, un fichier par site (`/etc/httpd/conf.d/hostdeck-<nom>.conf` ou `/etc/nginx/conf.d/hostdeck-<nom>.conf`), en-tête « Généré par HostDeck » ; un fichier sans cet en-tête n'est **jamais écrasé ni supprimé** ;
  - désactivation par renommage en `.disabled` (les fichiers du site restent en place) ;
  - **PHP-FPM 8.5** : installation de `php-cli`, `php-fpm` et des extensions utiles (`php-mbstring`, `php-xml`, `php-gd`, `php-mysqlnd`, `php-opcache`, `php-curl`, `php-zip`, `php-intl`,
`php-bcmath`), pool par site avec socket dédié `/run/php-fpm/hostdeck-<nom>.sock` ou pool partagé `/run/php-fpm/hostdeck-shared.sock`, `listen.acl_users = apache,nginx` quand le site cible nginx ;
  - dossier racine par défaut `/srv/www/hostdeck/<nom>` créé en 0755 (jamais 0777), étiquetage **SELinux** avec `semanage fcontext -a -t httpd_sys_content_t` puis `restorecon -R` (action `selinux.fcontext` séparée aussi) ;
  - cycle systématique : aperçu → confirmation → sauvegarde `/etc/hostdeck/backups/sites-…` → écriture atomique → `php-fpm -t` puis `httpd -t` / `nginx -t` → rechargement (`systemctl reload`,
`systemctl reload-or-restart php-fpm`) → **annulation** (fichiers remis dans leur état précédent) si un test ou le rechargement échoue → journal.
  Le pare-feu est déjà couvert à l'étape 2 (ports 80 et 443).
  Si SELinux est **désactivé** (`getenforce` → `Disabled`), l'étiquetage est sauté proprement : une ligne d'information l'indique dans la page Sites et dans le journal (`SELinux désactivé : étiquetage ignoré`), sans réclamer `policycoreutils` ni `semanage`.
- **Étape 4 — PHP multi-versions** : page **PHP** :
  - versions détectées : PHP 8.5 (Fedora, PHP système) et les paquets parallèles Remi 8.3, 8.4, 8.6 ; bouton **Installer à côté** qui installe le dépôt Remi si besoin puis
`php83-php-cli`/`php84-php-cli`/`php86-php-cli`, `phpXX-php-fpm` et les extensions utiles, sans jamais toucher aux paquets `php-*` du système ; l'unité dédiée `phpXX-php-fpm` est activée et démarrée
après `php-fpm -t` ;
  - extensions par version (cases à cocher : `mbstring`, `xml`, `gd`, `mysqlnd`, `opcache`, `curl`, `zip`, `intl`, `bcmath`, paquets `phpXX-php-<ext>` ou `php-<ext>` pour 8.5) avec bouton **Installer les extensions cochées** ;
  - état des unités `php-fpm` et `phpXX-php-fpm` (installé, actif, arrêté) ;
  - réglages par version : `memory_limit`, `upload_max_filesize`, `post_max_size`, `max_execution_time`, `max_input_time` et nombre de processus `max_children` (1 à 32), avec **estimation de RAM du
pool** affichée (processus × `memory_limit` + 20 % de buffers) ; valeurs par défaut petites (2 processus, 128M) car la machine a 12/14 Go et tourne sur CPU ;
  - ces réglages s'appliquent aux pools des sites de la version : la version PHP choisie dans le formulaire d'un site pilote le socket FPM, le dossier de pool et la configuration générée
(`/etc/php.d/99-hostdeck.ini` pour 8.5, `/etc/opt/remi/phpXX/php.d/99-hostdeck.ini` pour les versions Remi ; sockets dans `/run/php-fpm/` ou `/var/opt/remi/phpXX/run/php-fpm/`) ;
  - même cycle : aperçu → confirmation → sauvegarde `php-…` → écriture atomique → `php-fpm -t` → `systemctl reload-or-restart phpXX-php-fpm` → annulation si échec → journal.
- **Étape 5 — MariaDB** : page **Bases de données** :
  - état du service `mariadb` (non installé, installé/arrêté, actif) ; bouton **Installer MariaDB** (`dnf install -y mariadb-server mariadb`, puis `systemctl enable --now mariadb`) et bouton **Démarrer MariaDB** si le service est arrêté ;
  - **Premier durcissement** (équivalent `mariadb-secure-installation`, sans mot de passe root) : `mysql_install_db` est déjà fait par le paquet ; HostDeck supprime les comptes anonymes, la base
`test`, les accès `root` depuis tout hôte autre que `localhost`, et limite `root@localhost` au socket Unix (`IDENTIFIED VIA unix_socket`), puis vérifie le résultat par requêtes en lecture ; si la
vérification échoue, l'action est signalée en échec dans le journal ;
  - liste des bases gérées avec utilisateur dédié, hôte `localhost`, site lié, bloc de configuration prêt à copier (`DB_HOST`, `DB_NAME`, `DB_USER`) et taille des sauvegardes ; vue « Bases de données » et « Utilisateurs » via `mariadb --protocol=socket --user=root --batch --skip-column-names` ;
  - **création** d'une base `utf8mb4` (`utf8mb4_unicode_ci`) avec utilisateur dédié `'utilisateur'@'localhost'` et mot de passe généré (24 caractères alphanumériques) : aperçu SQL avant confirmation,
écriture atomique du secret en 0600 dans `/etc/hostdeck/secrets/<base>.txt`, affichage **une seule fois** dans une boîte de dialogue avec bouton **Copier le mot de passe**, métadonnées dans
`/etc/hostdeck/db/databases.json` ; le mot de passe n'est jamais écrit dans le journal ;
  - **rattachement d'une base à un site** depuis la page **Sites** : bloc « Base de données liée » avec le bloc de configuration copiable (hôte `localhost`, base, utilisateur), boutons **Copier le
bloc de configuration** et **Délier la base**, bouton **Lier une base de données** ouvrant une fenêtre de choix avec aperçu du bloc ;
  - **sauvegarde manuelle** d'une base : `mariadb-dump --protocol=socket --user=root --single-transaction --routines --triggers` vers `/var/backups/hostdeck/<base>-<horodatage>.sql` en 0600, taille affichée et inscrite au journal ;
  - **suppression** d'une base : confirmation obligatoire, `mariadb-dump` **obligatoire avant** toute suppression (jamais de suppression sans sauvegarde réussie), suppression de la base, de
l'utilisateur `'utilisateur'@'localhost'` et du fichier de secret, puis vérification ; si la vérification échoue après suppression, le dump est réinjecté ;
  - **sécurité** : accès `root` par socket Unix uniquement, aucun mot de passe root stocké ; aucune requête SQL construite par concaténation depuis l'interface : noms validés par expressions strictes
(`^[a-z][a-z0-9_]{0,31}$` pour les bases, `^[a-z][a-z0-9_]{0,15}$` pour les utilisateurs, bases et comptes système refusés), SQL lancé avec des arguments fixes et envoyé par l'entrée standard, aucune
commande shell ;
  - même cycle : aperçu → confirmation → sauvegarde de configuration (`mariadb-…`) → exécution → vérification → annulation → journal ; actions `db.*` enregistrées dans le journal avec le mot de passe masqué.
- **Étape 6 — DDNS, certificats et reverse proxy** :
  - page **Accès et domaines**, section **DDNS** : fournisseur **changeip.com** (identifiant, mot de passe, nom d'hôte, interface réseau ou détection automatique) ou **URL personnalisée** avec modèle
d'appel (`{hostname}`, `{ip}`, `{username}`, `{password}`) et URL de vérification facultative ; le mot de passe est écrit en **0600** dans `/etc/hostdeck/secrets/ddns.txt` et n'apparaît ni dans
l'interface, ni dans le journal, ni dans la ligne de commande (`curl -K -`, requête et identifiants sur l'entrée standard) ;
  - **Tester l'enregistrement** : lit l'IP publiée chez le fournisseur (`https://ip.changeip.com/` pour changeip.com) et la compare à l'IP locale lue avec `ip -4` : affiche « à jour » ou « à corriger
» avec les deux adresses ; **Mettre à jour maintenant** envoie la requête de mise à jour et interprète les réponses (`good`, `nochg`, `badauth`, `nohost`, `911`, `dnserr`) ;
  - **service automatique** : unités `hostdeck-ddns.service` (`Type=oneshot`, `ExecStart=/usr/libexec/hostdeck/hostdeck-helper ddns.update`) et `hostdeck-ddns.timer` (`OnUnitActiveSec=5min`,
`Persistent=true`), activées par `systemctl daemon-reload` puis `systemctl enable --now hostdeck-ddns.timer` ; état installé/actif affiché, boutons Activer / Désactiver (suppression des unités) ;
  - section **Certificats** : installation de `certbot`, `python3-certbot-nginx` et `python3-certbot-apache`, minuteur `certbot-renew.timer` vérifié (état systemd et activation si besoin) ; obtention
**Let's Encrypt** par site en mode `--webroot` avec le dossier `.well-known/acme-challenge` du site créé et servi sur le port 80, puis copie du `fullchain` et de la clé dans `/etc/pki/tls/` (clé 0600)
et réécriture de l'hôte virtuel avec HTTPS par le cycle `sites.apply` (sauvegarde, test, rechargement, annulation) ;
  - **date d'expiration et jours restants** lus avec `openssl x509 -enddate -noout` pour chaque site (auto-signé ou Let's Encrypt), badge « À renouveler » à 30 jours ou moins, bouton **Renouveler**
(`certbot renew --non-interactive`, recopie des certificats renouvelés et rechargement des serveurs actifs) ; si le DNS/DNSSEC ne résout pas ou si le port 80 est bloqué/inactif, un message clair donne
la cause probable avant même d'appeler certbot, et les échecs certbot (timeout HTTP-01, NXDOMAIN/SERVFAIL/DNSSEC) sont classés de la même façon ;
  - **reverse proxy** depuis la page **Sites** : bouton **Gérer les emplacements proxy** par site, emplacements `/api` → `http://127.0.0.1:8080` (cible validée : `http`/`https`, hôte, port 1 à 65535,
chemin sans `..`, sans identifiants), option WebSocket, **aperçu du fichier de configuration complet avant validation** ; blocs générés pour Apache (`ProxyPreserveHost On`,
`ProxyPass`/`ProxyPassReverse` avec `upgrade=websocket`, `RequestHeader` `X-Forwarded-For`, `X-Forwarded-Proto`, `Upgrade`, `Connection`) et nginx (`location /api`, `proxy_pass`, `proxy_http_version
1.1`, `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`, `Upgrade`, `Connection "upgrade"`) ; action `proxy.save` avec le même cycle sauvegarde → écriture → test → rechargement → annulation
;
  - mêmes règles : actions fermées sans shell, journal (mot de passe DDNS jamais journalisé), traductions FR/EN, tests unitaires.

- **Étape 7 — WordPress et h5ai** :
  - page **Applications** : catalogue simple avec **WordPress** et **h5ai**, choix d'un site existant ou création d'un site (nom, domaines, dossier racine, serveur actif, PHP installé, certificat auto-signé par défaut), confirmation explicite avec aperçu de l'action ;
  - **WordPress** : téléchargement officiel `https://wordpress.org/latest.tar.gz` avec `curl` (liste d'arguments, sans shell, délai maximal 240 s), vérification de l'archive (`gzip -t`, `tar -tzf`,
structure `wordpress/` attendue, chemins refusés, empreinte SHA-256 inscrite au journal), extraction sans propriétaire ni permissions de l'archive dans le dossier racine ; génération de
`wp-config.php` avec les **8 clés de sécurité** aléatoires, base et utilisateur MariaDB **liés automatiquement** (base `nom_du_site` créée à la volée si besoin, secret root en 0600 dans
`/etc/hostdeck/secrets/<base>.txt`), **préfixe de table aléatoire** `wp_xxxxxx_`, `WP_DEBUG` désactivé ; permissions **fichiers 0644 et dossiers 0755**, propriétaire `apache:apache` (avertissement si
le compte apache est absent) ; création silencieuse des tables et du compte `admin` par PHP CLI avec un script temporaire 0600 supprimé aussitôt (sinon avertissement et lien d'administration) ; le
**mot de passe admin** est affiché **une seule fois** avec le lien d'administration et le lien du site, enregistré en 0600 dans `/etc/hostdeck/secrets/wp-<site>.txt`, jamais journalisé ; site en
**HTTPS avec redirection** si le certificat existe (ou certificat auto-signé pour un nouveau site), via le cycle `sites.apply` (sauvegarde, test, rechargement, annulation) ;
  - **h5ai** : récupération de la **dernière version** via l'API GitHub (`tag_name` et archive zip, repli sur 0.30.0), téléchargement `curl` sans shell, vérification zip (intégrité, chemins
`..`/absolus refusés, présence de `_h5ai/public/index.php`), extraction dans un **sous-dossier téléchargeable** du site (`files` par défaut) avec `index.php` de lancement, **configuration minimale** :
mode d'affichage des fichiers (`details`, `grid`, `icons`) dans `_h5ai/private/conf/options.json` (commentaires JSON5 retirés) et titre de page, **protection en écriture** par défaut (fichiers 0444,
dossiers 0555) sauf si l'écriture est autorisée (0644/0755), propriétaire `apache`, lien affiché et copiable ;
  - **refus d'un dossier cible non vide** sauf confirmation explicite (`allow_overwrite`) : le contenu est alors **sauvegardé** dans `/etc/hostdeck/backups/apps-<horodatage>/content` (manifeste JSON,
purge à 10 sauvegardes) avant remplacement ; en cas d'échec (téléchargement, archive, écriture), le dossier est remis dans son état précédent et la base créée pendant l'installation est supprimée ;
  - actions fermées `apps.list` (lecture, sans root), `apps.install_wordpress` et `apps.install_h5ai` (root), journal sans mot de passe ni secret, traductions FR/EN, tests unitaires.

- **Étape 8 — conteneurs Podman** :
  - page **Conteneurs** : état de Podman (`podman --version`, version affichée ou « non installé ») ; bouton **Installer Podman** (`dnf install -y podman slirp4netns fuse-overlayfs`, avec
`podman-docker` en option, puis vérification de `podman --version`) ; mode **rootless par défaut** (commandes lancées via `runuser -u <propriétaire> -- podman …` quand l'assistant est root) et
**bascule rootful** uniquement sur demande explicite, avec un avertissement clair (« les conteneurs tourneront avec les droits root ») ; préférence enregistrée dans
`/etc/hostdeck/containers/config.json` (marqueur `hostdeck-containers`) ;
  - **liste des conteneurs** (nom, image, état, ports publiés, date de création, taille, estimation de mémoire) avec les actions **Démarrer**, **Arrêter**, **Redémarrer**, **Supprimer** (confirmation
obligatoire) et **Journaux** (`podman logs --tail 200`, fenêtre avec bouton **Copier**) ; **liste des images** (nom, étiquette, taille, date de création) avec suppression refusée si un conteneur
l'utilise (message donnant le nom du conteneur) ;
  - **création guidée** : image (saisie libre ou recherche dans un registre via `podman search`), nom validé (`^[a-zA-Z0-9][a-zA-Z0-9_.-]*$`, 63 caractères au plus), ports `hôte:conteneur` validés (1
à 65535, pas de doublon d'hôte), variables d'environnement `CLE=valeur` (clés en majuscules, valeurs masquées dans l'aperçu et jamais journalisées), volumes limités à `/srv/` et `/var/lib/hostdeck/`
(`chemin_hôte:chemin_conteneur[:ro]`), politique de redémarrage `--restart=unless-stopped` ; **aperçu de la commande équivalente** avant validation, puis **commande équivalente** affichée dans le
rapport (secrets masqués par `***`) ;
  - **téléchargement d'image** (`podman pull`) avec **progression** affichée (couches copiées, manifeste) ;
  - **mémoire** : estimation par conteneur (256 Mo si en cours d'exécution, 64 Mo sinon) et avertissement si la somme dépasse la RAM disponible lue dans `/proc/meminfo` ;
  - **reverse proxy** : bouton **Exposer via un site** sur un conteneur ayant un port publié ; choix du site puis ouverture de l'éditeur d'emplacements proxy de l'étape 6 **prérempli** avec
`/nom-du-conteneur` → `http://127.0.0.1:<port>` et WebSocket activé, appliqué via `proxy.save` (sauvegarde, test, rechargement, annulation) ;
  - même discipline : actions fermées sans shell (arguments en liste, jamais de concaténation), journal (seuls les **noms** de variables d'environnement sont inscrits, jamais leurs valeurs), cycle
aperçu → confirmation → sauvegarde (`containers-…`) → exécution → vérification → annulation (création annulée par `podman rm -f` si le conteneur reste introuvable, arrêt relancé si la vérification
échoue, mode Podman restauré si la vérification échoue) → journal ; traductions FR/EN, tests unitaires.

- **Étape 9 — FTP et SFTP** :
  - page **FTP** : état du service `vsftpd` (version, actif/arrêté, démarrage automatique), bouton **Installer vsftpd** (`dnf install -y vsftpd`, écriture de la configuration gérée puis `systemctl
enable --now vsftpd`, désactivation si le démarrage échoue), boutons **Activer le service** / **Arrêter le service** ; `proftpd` est détecté s'il est présent mais HostDeck reste sur `vsftpd` par
defaut ; état de `sshd` pour SFTP (port 22) affiché dans la même section ;
  - **comptes FTP** : création rattachée à un site existant (nom validé `^[a-z][a-z0-9-]{2,30}$`, noms système réservés refusés), compte système **sans shell** (`/sbin/nologin`), racine limitée au
dossier du site (`chroot_local_user=YES`, `allow_writeable_chroot=YES`), **écriture autorisée ou lecture seule** au choix (réglage par compte `write_enable=NO` dans `/etc/hostdeck/ftp/users/<compte>`
; en écriture, ajout au groupe `apache` et `chmod -R g+rwX` sur le dossier du site), **mot de passe généré affiché une seule fois** avec bouton **Copier** et enregistré en 0600 dans
`/etc/hostdeck/secrets/ftp-<compte>.txt`, liste des comptes, **changement de mot de passe** et **suppression** avec confirmation (le dossier du site est conservé, `userdel` sans `-r`) ;
  - **configuration** : fichier géré `/etc/hostdeck/ftp/vsftpd.conf` (jamais le fichier d'origine de la distribution) et unité drop-in `/etc/systemd/system/vsftpd.service.d/hostdeck.conf`
(`ExecStart=/usr/sbin/vsftpd /etc/hostdeck/ftp/vsftpd.conf`) ; **TLS explicite** (`ssl_enable=YES`, `rsa_cert_file` et `rsa_private_key_file` du certificat du site choisi dans `/etc/pki/tls/`) avec
option **refuser les connexions non chiffrées** (`force_local_logins_ssl=YES`, `force_local_data_ssl=YES`) ; **ports passifs** (plage `pasv_min_port`/`pasv_max_port`, 40000–40100 par défaut, 1000
ports au plus) enregistrée dans `/etc/hostdeck/ftp/settings.json` et **ouverte dans firewalld** (`--permanent --add-port=<min>-<max>/tcp` puis `--reload`) si firewalld est actif ; **bannière**
(`banner_file=/etc/hostdeck/ftp/banner.txt`, 200 caractères au plus, une ligne) ; **limites** : connexions par IP (`max_per_ip`, 1 à 50, défaut 4) et débit par compte (`local_max_rate` en octets/s, 0
= illimité) ; **aperçu complet du fichier `vsftpd.conf`** avant validation ;
  - **SFTP** : rappel du port 22 ; création d'un compte SFTP rattaché à un site, limité à son dossier par un bloc `Match User <compte>` (`ChrootDirectory <dossier du site>`, `ForceCommand
internal-sftp`, `AllowTcpForwarding no`, `AllowAgentForwarding no`, `X11Forwarding no`, `PermitTunnel no`) dans le seul fichier `/etc/ssh/sshd_config.d/hostdeck-sftp.conf` ; **`sshd -t` avant
rechargement** (`systemctl reload sshd`) et **annulation** du compte et du fichier si le test ou le rechargement échoue ; le reste de `sshd_config` n'est **jamais** modifié ;
  - même discipline : actions fermées sans shell (arguments en liste, `chpasswd` par l'entrée standard), journal sans mot de passe (seuls compte, type, site et sauvegarde sont inscrits), cycle aperçu
→ confirmation → sauvegarde (`ftp-…`) → écriture atomique → test (`sshd -t`) / redémarrage → vérification (`id -u`) → annulation → journal ; traductions FR/EN, tests unitaires.

- **Étape 10 — messagerie** :
  - page **Messagerie** : état de **Postfix**, **Dovecot** et **OpenDKIM** (version, actif/arrêté, démarrage automatique), bouton **Installer Postfix, Dovecot et OpenDKIM** (`dnf install -y postfix
dovecot opendkim`, `systemctl enable --now`, désactivation des unités déjà démarrées si un démarrage échoue) ; le bandeau et la section Diagnostic disent **clairement et sans dramatiser** que beaucoup
de fournisseurs refusent les adresses IP résidentielles et que l'envoi direct sur le port 25 peut être bloqué, avec le conseil d'utiliser un relais SMTP sortant ;
  - **diagnostic** : test TCP sortant sur le port 25 (connexion seule, rien n'est envoyé), lecture de l'IP locale (`ip -4`), **IP résidentielle probable** (adresse privée/CGNAT ou PTR de type
`dsl`/`ppp`/`dyn`/`pool`…) et **PTR du domaine** (`dig +short -x`) comparé au nom d'hôte, avec badges lisible et conseil ;
  - **configuration guidée** : nom d'hôte (`mail.<domaine>` par défaut), domaine principal, **site dont le certificat sert au TLS** (chemins de l'étape 6 : `/etc/pki/tls/certs/hostdeck-<site>.crt` et
`/etc/pki/tls/private/hostdeck-<site>.key`), options **587 soumission**, **465 SMTPS**, **993 IMAPS** et **refuser les connexions non chiffrées**, sélecteur DKIM ; **aperçu du `/etc/postfix/main.cf`
généré** avant validation ;
  - **sécurité** : SASL délégué à Dovecot (`smtpd_sasl_type = dovecot`, socket `/var/spool/postfix/private/auth`), TLS obligatoire sur 587/465, `mynetworks = 127.0.0.0/8` et `smtpd_relay_restrictions
= permit_mynetworks, permit_sasl_authenticated, reject_unauth_destination` (refus du relais ouvert relu dans le fichier généré et vérifié après écriture) ;
  - **comptes** : création d'une **boîte aux lettres** dans le domaine principal (nom validé, noms réservés refusés, **mot de passe généré affiché une seule fois** dans une fenêtre avec bouton Copier,
**quota** en Mo, 0 = illimité, dossier `/var/vmail/<domaine>/<local>`, secret 0600 dans `/etc/hostdeck/secrets/mail-<local>-<domaine>.txt`, fichier Dovecot `users` en 0600 reconstruit depuis les
secrets) ou d'une **boîte de redirection (alias)** vers une adresse (`aliases` + `postmap`) ; liste des comptes existants, **changement de mot de passe** (affiché une seule fois), **suppression avec
confirmation** : le dossier mail est **sauvegardé** dans `/etc/hostdeck/backups/mailbox-<local>-<domaine>-<horodatage>/maildir` avant suppression, le secret et l'entrée Dovecot sont retirés, le compte
système n'est pas touché ;
  - **DKIM et DNS** : génération de la clé DKIM par domaine (`openssl genrsa 2048` puis `openssl rsa -pubout`, clé privée `dkim/<domaine>.key` en 0600, publique `<domaine>.pub`, `KeyTable` et
`SigningTable`, redémarrage d'OpenDKIM s'il est actif) ; affichage des enregistrements DNS à créer (**MX**, **A**, **PTR**, **SPF**, **DKIM**, **DMARC**) en lignes copiables et en **bloc de zone
copiable** ; bouton **Vérifier maintenant** (`dig +short` sur MX, A, PTR, TXT SPF, TXT DKIM, TXT DMARC) avec état OK / à corriger par enregistrement ;
  - **relais SMTP sortant** (optionnel) : serveur, port, utilisateur et mot de passe saisis dans le formulaire ; le mot de passe n'est jamais écrit dans `main.cf`, `settings.json` ni le journal : il
va dans `/etc/hostdeck/mail/sasl_passwd` en **0600** puis `postmap`, `relayhost = [serveur]:port`, `smtp_sasl_auth_enable = yes` ; en mode direct, `sasl_passwd` est supprimé et `smtp_sasl_auth_enable
= no` ;
  - même cycle : aperçu → confirmation → sauvegarde (`mail-…`, scope `mail` : `/etc/hostdeck/mail`, `/etc/hostdeck/secrets`, `/etc/postfix/main.cf`, `/etc/postfix/master.cf`,
`/etc/dovecot/local.conf`, `/etc/opendkim.conf`) → écriture atomique → `postmap` → **`postfix check`** et **`doveconf -n`** → rechargement (`systemctl reload postfix|dovecot`, `restart opendkim`) →
**annulation** complète (fichiers restaurés avec leur mode) si un test ou le rechargement échoue → journal sans mot de passe ; actions fermées sans shell, traductions FR/EN, tests unitaires.

- **Étape 11 — finitions et paquet RPM** :
  - **paquet RPM** : `rpm/hostdeck.spec` complet (nom `hostdeck`, version 0.1.0, licence MIT, `noarch`, dépendances GTK4/PyGObject, polkit, `systemd`, `firewalld`, `dnf` et un `Requires` par famille
d'actions de l'assistant : `httpd`, `mod_ssl`, `nginx`, PHP 8.5 et ses extensions, `openssl`, `policycoreutils`/`policycoreutils-python-utils`, `mariadb`/`mariadb-server`, `curl`, `certbot` et ses
greffons, `tar`, `gzip`, `unzip`, `podman`, `slirp4netns`, `fuse-overlayfs`, `vsftpd`, `openssh-server`, `shadow-utils`, `util-linux`, `postfix`, `dovecot`, `opendkim`, `bind-utils`, `iproute`) ;
`%files` installant l'application (`/usr/bin/hostdeck`), l'assistant (`/usr/libexec/hostdeck/hostdeck-helper`), les modules Python, la politique polkit `org.nexgen999.HostDeck.policy`, les traductions
`po/fr.po` et `po/en.po`, `style.css`, l'entrée de bureau, l'icône, l'AppStream et `README.md`/`LICENSE` ; `%post`/`%postun` (cache d'icônes, base des `.desktop`, groupe `hostdeck` optionnel pour le
journal) et `%preun` (retrait des `__pycache__`, données conservées) sans jamais tuer de service ; commande de construction : `rpmbuild -ba rpm/hostdeck.spec` (documentée dans l'en-tête du `.spec`,
non exécutée ici car `rpm-build` est absent de l'espace de développement) ;
  - **`tools/install.sh`** : vérifie Fedora (`/etc/os-release`), installe les dépendances `dnf` (`python3-gobject`, `gtk4`, `libadwaita`, `polkit`), rétablit les modes 755 de `bin/hostdeck`,
`bin/hostdeck-helper`, `tools/compile_mo.py`, `tools/screenshots.sh`, `tools/install.sh` et `tools/uninstall.sh`, compile les traductions avec `msgfmt` s'il est présent (sinon l'application lit
`po/*.po`), option `--install-system` (meson/ninja dans `/usr`) et lance l'application (`--no-launch` et `--no-dnf` disponibles) ; **`tools/uninstall.sh`** retire le paquet RPM ou l'installation
meson, les caches du dépôt, et les données seulement avec `--purge` (les fichiers des sites ne sont jamais touchés) ;
  - **captures** : `tools/screenshots.sh` couvre les 12 pages (Tableau de bord, Sites, Serveur web, PHP, Bases de données, Accès et domaines, Applications web, Conteneurs, FTP, Messagerie, Journal,
Réglages), le dialogue « Nouveau site » et deux variantes en anglais ; il liste les 17 fichiers attendus et affiche un message clair avec la commande d'installation si GTK4/libadwaita manque (code de
sortie 2, sans trace d'erreur) ;
  - **journal** : filtre par portée (préfixe d'action : `systemd`, `sites`, `db`, `mail`…), recherche, filtre par résultat, export `.txt` horodaté (`journal-AAAAMMJJ-HHMMSS.txt`, en-tête et une ligne
par entrée, les entrées filtrées si un filtre est actif), taille du fichier affichée dans la page et dans la notification, rotation automatique documentée : au-delà de **1 Mo**, `commands.jsonl`
devient `commands.jsonl.1`, les fichiers glissent jusqu'à `.5` (5 fichiers conservés) ;
  - **à propos** : nom du projet, version 0.1.0, licence MIT, crédit (`Développé par nexgen999`), lien du dépôt et bouton **Ouvrir le README** (ouvre le README sur GitHub dans le navigateur) ;
  - **README final** : étapes 0 à 11, feuille de route terminée, vérifications sur une vraie Fedora, limites connues et section **Dépannage** (port 80 occupé, SELinux désactivé, IP résidentielle en messagerie, PHP Remi absent).

La feuille de route est terminée : toutes les étapes 0 à 11 sont livrées.

| Étape | État |
|---|---|
| 0 à 11 | livrées (étape 11 : finitions et paquet RPM) |

### Actions de l'assistant (`hostdeck/helper/actions.py`)

| Action | Root | Effet |
|---|---|---|
| `system.info`, `systemd.status`, `firewall.web_status`, `backup.list` | non | lecture seule |
| `systemd.control` | oui | `systemctl start/stop/restart/reload` sur une unité de la liste blanche |
| `webserver.test` | oui | `httpd -t` ou `nginx -t` |
| `webserver.install` | oui | `dnf install -y` des paquets du serveur, test de conf, activation si aucun autre serveur n'est actif |
| `webserver.switch` | oui | sauvegarde, test, arrêt de la source, démarrage de la cible, annulation si échec |
| `firewall.open_web` | oui | ouverture de `http` et `https` dans firewalld |
| `backup.create` | oui | copie de `/etc/httpd/conf/httpd.conf`, `/etc/httpd/conf.d`, `/etc/nginx/nginx.conf`, `/etc/nginx/conf.d`, `/etc/hostdeck/settings.json` (ou `conf.d` + `/etc/php-fpm.d` pour le type `sites`) |
| `sites.list` | non | liste les sites depuis `/etc/hostdeck/sites/*.json` et indique si PHP-FPM 8.5 est installé |
| `sites.apply` | oui | crée, modifie, active ou désactive un site : sauvegarde, dossier racine 0755, certificat auto-signé (`openssl`), SELinux, écriture atomique de la conf et du pool PHP-FPM, tests, rechargement, annulation si échec |
| `sites.remove` | oui | sauvegarde puis supprime la conf, le pool et les métadonnées du site (le dossier racine est conservé), test, rechargement, annulation si échec |
| `site.test` | oui | `httpd -t` ou `nginx -t` pour un site (d'après ses métadonnées) |
| `php85.install` | oui | `dnf install -y php-cli php-fpm` + extensions utiles, `php-fpm -t`, `systemctl enable --now php-fpm` |
| `selinux.fcontext` | oui | `semanage fcontext -a/-m -t httpd_sys_content_t` + `restorecon -R` sur un dossier de site (sauté proprement si SELinux est désactivé) |
| `php.list` | non | versions PHP détectées, réglages enregistrés, état SELinux |
| `php.install` | oui | installe le dépôt Remi si besoin puis `phpXX-php-cli`, `phpXX-php-fpm` et les extensions utiles, `php-fpm -t`, `systemctl enable --now phpXX-php-fpm` |
| `php.configure` | oui | valide et écrit les réglages (`99-hostdeck.ini` + métadonnées `/etc/hostdeck/php/<version>.json`), `php-fpm -t`, recharge l'unité, annule si échec |
| `php.extensions.install` | oui | `dnf install -y phpXX-php-<ext>` (ou `php-<ext>` pour 8.5), `php-fpm -t`, recharge l'unité |
| `php.test` | oui | `php-fpm -t` (ou `phpXX-fpm -t`) pour une version |
| `db.list` | non | bases gérées, état de `mariadb` et disponibilité des binaires MariaDB |
| `db.install` | oui | `dnf install -y mariadb-server mariadb`, vérification du client, `systemctl enable --now mariadb` (désactivation si le démarrage échoue) |
| `db.start` | oui | `systemctl enable --now mariadb` |
| `db.harden` | oui | sauvegarde, SQL fixe (comptes anonymes, base `test`, `root` limité à `localhost` par socket Unix), requêtes de vérification |
| `db.create` | oui | sauvegarde, SQL fixe `CREATE DATABASE … utf8mb4` + `CREATE USER … @localhost` + `GRANT`, secret 0600, vérification, annulation si échec |
| `db.dump` | oui | `mariadb-dump` vers `/var/backups/hostdeck/<base>-<horodatage>.sql` (0600), taille renvoyée |
| `db.drop` | oui | `mariadb-dump` obligatoire puis suppression de la base, de l'utilisateur et du secret, vérification, réinjection du dump si échec |
| `db.link` | oui | lie une base à un site (ou délie avec `database: "none"`) dans `/etc/hostdeck/db/databases.json` et renvoie le bloc de configuration |
| `ddns.list` | non | configuration DDNS sans le mot de passe, présence du secret, unités installées |
| `ddns.save` | oui | valide la configuration, sauvegarde (`domains-…`), écrit `/etc/hostdeck/ddns/config.json` (0644) et `/etc/hostdeck/secrets/ddns.txt` (0600) |
| `ddns.check` | oui | lit l'IP locale (`ip -4`), interroge l'URL de vérification avec `curl -K -` et compare (à jour / à corriger) |
| `ddns.update` | oui | lit l'IP locale, appelle le fournisseur (`curl -K -`), interprète `good`/`nochg`/erreurs (aussi utilisé par le service systemd) |
| `ddns.enable` / `ddns.disable` | oui | écrit les unités `hostdeck-ddns.service`/`.timer`, `systemctl daemon-reload`, `enable --now` (ou `disable --now` et suppression des unités) |
| `cert.list` | non | sites et certificats : type, expiration (`openssl x509 -enddate`), jours restants, certbot installé |
| `cert.install` | oui | `dnf install -y certbot python3-certbot-nginx python3-certbot-apache`, active et vérifie `certbot-renew.timer` |
| `cert.issue` | oui | vérifie serveur actif, port 80, DNS (`getent ahosts`), crée `.well-known/acme-challenge`, `certbot certonly --webroot --cert-name hostdeck-<nom> -d …`, copie le certificat (clé 0600), réécrit le site en Let's Encrypt via le cycle sites.apply ; classe les échecs (DNS/DNSSEC, port 80) |
| `cert.renew` | oui | `certbot renew --non-interactive`, recopie les certificats renouvelés vers `/etc/pki/tls/` et recharge les serveurs web actifs |
| `proxy.save` | oui | remplace les emplacements proxy d'un site (validation préfixe/cible/WebSocket) via le cycle sites.apply : sauvegarde, écriture atomique, test, rechargement, annulation |
| `apps.list` | non | applications gérées (`/etc/hostdeck/apps/apps.json`), sites, bases liées et versions PHP installées |
| `apps.install_wordpress` | oui | site existant ou créé (PHP, HTTPS + redirection si certificat), dossier vide ou écrasement confirmé avec sauvegarde, `curl` de `latest.tar.gz`, vérification gzip/tar/structure + SHA-256, extraction, base MariaDB liée ou créée, `wp-config.php` (clés, préfixe aléatoire), permissions 0644/0755 et `chown apache`, installation silencieuse par PHP CLI, secret admin 0600, annulation si échec |
| `apps.install_h5ai` | oui | dernière version GitHub (repli 0.30.0), `curl`, vérification zip, extraction dans un sous-dossier du site, configuration minimale (mode d'affichage, titre), lecture seule 0444/0555 par défaut (0644/0755 si écriture autorisée), `chown apache`, sauvegarde/annulation |
| `containers.list` | oui | état de Podman (`podman --version`), mode (rootless/rootful), conteneurs et images (`podman ps -a --size --format json`, `podman images --format json`), mémoire de `/proc/meminfo`, avertissements de lecture |
| `containers.install` | oui | sauvegarde, `dnf install -y podman slirp4netns fuse-overlayfs` (+ `podman-docker` si demandé), vérification de `podman --version` |
| `containers.set_mode` | oui | sauvegarde, écrit le mode dans `/etc/hostdeck/containers/config.json` et vérifie la relecture ; renvoie l'avertissement rootful si demandé |
| `containers.search` | non | `podman search --limit 20 --format json <terme>` dans un registre, résultat analysé (nom, description, officiel, étoiles) |
| `containers.pull` | oui | `podman pull <image>` avec progression par étapes (copie des couches, manifeste), image vérifiée dans `podman images` |
| `containers.create` | oui | sauvegarde, `podman run -d --name … --restart=unless-stopped …` (ports, variables, volumes validés), vérification du conteneur, annulation par `podman rm -f` si échec ; journal sans valeur d'environnement |
| `containers.action` | oui | `podman start/stop/restart <nom>` ou `podman rm -f <nom>` (sauvegarde pour la suppression), vérification de l'état, relance de l'arrêt en cas d'échec de vérification |
| `containers.logs` | oui | `podman logs --tail 200 <nom>` (stdout + stderr), 200 lignes par défaut, sans sauvegarde |
| `containers.remove_image` | oui | refuse si un conteneur (nom, image ou identifiant) utilise l'image, sinon sauvegarde, `podman rmi <image>` et vérification de la suppression |
| `ftp.list` | non | état de `vsftpd` (version, actif, activé), état de `sshd`, réglages `/etc/hostdeck/ftp/settings.json`, comptes gérés et présence du compte système (`id -u`) |
| `ftp.install` | oui | sauvegarde, `dnf install -y vsftpd` (si absent), `vsftpd -v`, écriture de `vsftpd.conf`, `banner.txt`, `settings.json` et du drop-in systemd, `daemon-reload`, `systemctl enable --now vsftpd` (désactivation si échec) |
| `ftp.configure` | oui | valide TLS, certificat du site, plage passive, bannière, `max_per_ip` et débit ; sauvegarde, écriture atomique de `vsftpd.conf`, `banner.txt` et `settings.json`, ouverture de la plage passive dans firewalld si actif, `systemctl restart vsftpd` et annulation si le redémarrage échoue |
| `ftp.account.create` | oui | sauvegarde, `useradd --no-create-home --home-dir <docroot> --shell /sbin/nologin`, mot de passe généré par `chpasswd` en entrée standard, écriture de `accounts.json`, `users.txt` et `users/<compte>` (`write_enable`), redémarrage de vsftpd si actif, vérification `id -u`, annulation si échec, secret 0600 |
| `sftp.account.create` | oui | idem pour un compte SFTP : écriture de `/etc/ssh/sshd_config.d/hostdeck-sftp.conf` (`Match User`, `ChrootDirectory`, `ForceCommand internal-sftp`), `sshd -t`, `systemctl reload sshd`, annulation du compte et du fichier si le test ou le rechargement échoue |
| `ftp.account.password` | oui | sauvegarde, nouveau mot de passe généré, `chpasswd` en entrée standard, secret 0600 réécrit, jamais journalisé |
| `ftp.account.remove` | oui | sauvegarde, mise à jour de la configuration (test et rechargement pour SFTP) avant suppression, `userdel <compte>` sans toucher au dossier du site, suppression du secret et vérification |
| `mail.list` | non | état de `postfix`, `dovecot` et `opendkim` (version, actif, activé), réglages, comptes, clé publique DKIM, DNS et contrôles de sécurité relus dans `main.cf` |
| `mail.diagnose` | oui | IP locale (`ip -4`), PTR (`dig +short -x`), test TCP sortant sur le port 25, IP résidentielle probable et avertissements |
| `mail.install` | oui | sauvegarde, `dnf install -y postfix dovecot opendkim` si besoin, versions, `systemctl enable --now` des trois unités (désactivation de celles déjà démarrées si échec) |
| `mail.configure` | oui | valide nom d'hôte, domaine, certificat du site, ports et relais ; sauvegarde, écriture atomique de `main.cf`, `master.cf`, `local.conf`, `opendkim.conf`, tables DKIM, tables virtuelles et `sasl_passwd` (0600), `postmap`, `postfix check`, `doveconf -n`, rechargement et annulation si échec ; renvoie les contrôles anti-relais-ouvert |
| `mail.account.create` | oui | boîte (mot de passe généré, secret 0600, dossier `/var/vmail/<domaine>/<local>`, `users` Dovecot 0600, `vmailbox`, `virtual_domains`) ou alias (`aliases`), `postmap`, rechargement, annulation (dossier supprimé) si échec, secret jamais journalisé |
| `mail.account.password` | oui | nouveau mot de passe généré, secret 0600 réécrit, `users` Dovecot reconstruit, rechargement, annulation si échec, jamais journalisé |
| `mail.account.remove` | oui | sauvegarde du dossier mail dans `/etc/hostdeck/backups/mailbox-<local>-<domaine>-<horodatage>/maildir`, mise à jour des tables et rechargement avant suppression du dossier d'origine et du secret ; annulation si échec |
| `mail.dkim.generate` | oui | `openssl genrsa 2048` + `openssl rsa -pubout`, clé privée 0600, clé publique, `KeyTable`, `SigningTable`, `opendkim.conf`, redémarrage d'OpenDKIM, enregistrements DNS et zone ; annulation si échec |
| `mail.dns.verify` | oui | `dig +short` sur MX, A, PTR, TXT (SPF, DKIM, DMARC) et évaluation OK / à corriger par enregistrement |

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
- `captures/10-sites-demo.png` : page Sites en mode démo (à générer avec `tools/screenshots.sh` sur une machine avec GTK4 : l'espace de développement sans GTK n'a pas pu produire les captures de l'étape 3).
- `captures/11-sites-demo-en.png` : page Sites en anglais (idem).
- `captures/12-site-formulaire.png` : formulaire « Nouveau site » avec aperçu du fichier de configuration (idem).
- Captures de l'étape 11 attendues par `tools/screenshots.sh` (à générer sur une machine avec GTK4 ; l'espace de développement n'a pas GTK4, le script affiche alors la liste et le message
d'installation) : `01-tableau-de-bord-reel.png`, `02-tableau-de-bord-demo.png`, `03-journal-demo.png`, `04-reglages.png`, `05-dashboard-en.png`, `06-serveur-web-demo.png`, `07-sites-demo.png`,
`08-php-demo.png`, `09-bases-de-donnees-demo.png`, `10-acces-domaines-demo.png`, `11-applications-demo.png`, `12-conteneurs-demo.png`, `13-ftp-demo.png`, `14-messagerie-demo.png`,
`15-journal-final-en.png`, `16-a-propos.png`, `17-site-formulaire.png`.

## Installation en une ligne

Clone le dépôt depuis GitHub, rend les scripts exécutables et lance l'installation :

```bash
git clone https://github.com/nexgen999/PS5-Fedora_Web-Server-Manager.git && cd PS5-Fedora_Web-Server-Manager && chmod +x bin/hostdeck bin/hostdeck-helper tools/*.sh tools/compile_mo.py && tools/install.sh
```

Cette commande installe les dépendances avec `dnf` (il faut donc Fedora et `sudo`), compile les traductions si `msgfmt` est présent et lance HostDeck. Pour ajouter l'installation dans `/usr` (actions root via polkit), ajoute `--install-system` à la fin : `tools/install.sh --install-system`.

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

Les modes exécutables ne suivent pas toujours par les outils GitHub : après un clone ou une copie, rendre les lanceurs et scripts exécutables si besoin :

```bash
chmod +x bin/hostdeck bin/hostdeck-helper tools/compile_mo.py tools/screenshots.sh tools/install.sh tools/uninstall.sh
```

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
Les traductions sont lues **directement depuis les fichiers texte `po/<langue>.po`** (compilés en mémoire au format gettext, voir `hostdeck/po.py`) : aucun fichier binaire `.mo` n'est versionné. `meson install` installe les `.po` dans `/usr/share/hostdeck/po`.
Si un empaqueteur veut des `.mo`, le script reste disponible :

```bash
python3 tools/compile_mo.py
```

Un test vérifie que chaque chaîne `_("…")` du code existe dans les deux `.po` avec une traduction non vide et les mêmes `{placeholders}`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

447 tests couvrent : journal (fusion, tri, secrets masqués, export), chemins et préférences, lecture système (os-release, mémoire, SELinux, systemd, firewalld), assistant (liste blanche d'actions,
unités et verbes refusés, refus sans root, journalisation), appelant polkit (codes 126/127, réponses invalides), collecte du tableau de bord, serveur web (test de configuration, installation avec ou
sans autre serveur actif, échecs dnf/test/démarrage, bascule avec sauvegarde, échecs et retour arrière, état activé/arrêté, pare-feu, sauvegardes et purge), sites (validation des noms, domaines et
dossiers racine, rendu Apache et nginx avec PHP/HTTPS/redirection, pools PHP-FPM avec `listen.acl_users` pour nginx, création/modification/désactivation/suppression de site, refus d'écraser un fichier
étranger, annulation sur échec de test ou de rechargement, SELinux `semanage`/`restorecon`, installation PHP 8.5, test de configuration de site, collecte et mode démo), PHP multi-versions
(spécifications et paquets parallèles Remi sans toucher au PHP système, validation des réglages et des extensions, estimation de RAM, rendu du fichier `99-hostdeck.ini` et des pools par version,
installation à côté avec dépôt Remi, échecs dnf/test/démarrage, configuration avec sauvegarde, test, rechargement et annulation, extensions, test de configuration, site sur PHP 8.4 avec pool et socket
dédiés, bascule de version d'un site, SELinux désactivé sauté proprement sans demande de `policycoreutils`), collecte de
la page PHP et mode démo), MariaDB (validation stricte des noms de bases et d'utilisateurs, politique du mot de passe généré, SQL fixe pour création/suppression/durcissement, refus des bases et
comptes système, installation et démarrage avec échecs, durcissement et vérification, création avec secret 0600 et annulation, refus des doublons, sauvegarde `mariadb-dump` avec taille et échec sans
fichier, suppression précédée du dump obligatoire et réinjection en cas d'échec, liaison et déliaison base-site avec bloc de configuration, lecture et mode démo, traductions), domaines (validation
DDNS changeip et URL personnalisée, construction des URL et des requêtes curl sur stdin sans secret dans argv, analyse des réponses fournisseur, comparaison IP locale/publiée à jour ou à corriger,
unités systemd et minuteur 5 min, activation/désactivation avec annulation, secret 0600 jamais journalisé, expiration et jours restants des certificats, classification des échecs certbot DNS/DNSSEC et
port 80, installation certbot et minuteur renew, obtention `--webroot` avec copie des certificats et réécriture du site, renouvellement avec rechargement, validation et rendu des emplacements proxy
Apache/nginx avec en-têtes `Host`/`X-Forwarded-*`/`Upgrade`, sauvegarde/test/annulation de `proxy.save`, conservation des proxy lors d'un `sites.apply`, mode démo), applications web (validation des
noms de dossier, titres, e-mails et modes d'affichage, clés de sécurité, préfixe de table et mot de passe admin
aléatoires, rendu `wp-config.php` et du script d'installation PHP, analyse des versions WordPress et h5ai, options h5ai JSON5 et titre, métadonnées et mode démo, installation WordPress simulée avec
téléchargement curl, vérification d'archive, base liée ou créée à la volée, permissions 0644/0755, secret admin 0600 jamais journalisé, HTTPS + redirection si certificat, refus du dossier non vide,
écrasement avec sauvegarde préalable, annulation sur archive invalide ou téléchargement en échec, installation h5ai en lecture seule ou inscriptible, repli de version, refus zip `..`, absence de
serveur actif), conteneurs Podman (validation des noms, images, ports, variables et volumes limités à `/srv/` et `/var/lib/hostdeck/`, construction des arguments `podman run` avec
`--restart=unless-stopped` et masquage des secrets, préremplissage de l'emplacement proxy vers `127.0.0.1:<port>`, analyse des sorties `ps`/`images`/`search` et progression de `pull`, estimation de
mémoire et alerte de dépassement, installation avec ou sans `podman-docker`, mode rootless par défaut et bascule rootful avec avertissement, préfixe `runuser`, recherche, téléchargement et échec de
`pull`, création avec refus des doublons, échec et annulation, vérification et annulation, démarrage/arrêt/redémarrage/suppression avec relance de l'arrêt si vérification échouée, journaux 200 lignes,
suppression d'image refusée si utilisée, journal sans valeur sensible, traductions), FTP et SFTP (validation des noms de comptes, plages de ports passifs, bannière, `max_per_ip` et débit, réglages TLS
avec certificat de site, rendu `vsftpd.conf` avec `chroot_local_user`, `allow_writeable_chroot`, TLS explicite et refus des connexions non chiffrées, bannière, réglage par compte et liste blanche
d'utilisateurs, rendu `sshd_config.d/hostdeck-sftp.conf` limité aux blocs `Match User` avec `internal-sftp` et `ChrootDirectory`, métadonnées et secret 0600, lecture `ftp.list` et mode démo,
installation de vsftpd avec ou sans paquets et échec, configuration avec ouverture des ports passifs dans firewalld et annulation si le redémarrage échoue, création de compte FTP sans shell avec
`chpasswd` sur l'entrée standard, écriture ou lecture seule, refus des doublons et des sites inconnus, annulation si `useradd`/mot de passe/vérification/redémarrage échoue, compte SFTP avec `sshd -t`
puis rechargement et annulation si le test échoue, `sshd_config` principal jamais modifié, changement de mot de passe, suppression FTP et SFTP avec compte conservé si le rechargement ou `sshd -t`
échoue, journal sans mot de passe, traductions), messagerie (validation du nom d'hôte, du domaine, des noms de comptes et des adresses, noms réservés refusés, quota, sélecteur DKIM, identifiants de
relais et options de sécurité, rendu de `main.cf` (direct et relais, sans mot de passe), `master.cf` (587/465), `local.conf` Dovecot et `opendkim.conf`, tables `vmailbox`/`aliases`/`users`
Dovecot/`sasl_passwd`, comptes JSON et relecture tolérante, enregistrements DNS MX/A/PTR/SPF/DKIM/DMARC et zone, évaluation DNS OK et à corriger, IP privée/CGNAT, PTR résidentiel, diagnostic avec port
25 simulé, lecture `mail.list` et mode démo, installation avec échecs et désactivation, configuration directe et via relais (`sasl_passwd` 0600, `postmap`, aucun mot de passe dans `main.cf` ni le
journal), refus d'un relais incomplet, échecs `postfix check`/`doveconf -n`/rechargement avec annulation complète, certificat absent ou site inconnu, boîte avec secret 0600 et `users` 0600, alias,
doublons, changement de mot de passe, suppression avec sauvegarde du dossier `maildir` et conservation en cas d'échec, génération DKIM et échec `openssl` avec annulation, vérification DNS complète,
partielle et `dig` absent, actions enregistrées et root requis), finitions (portée d'une action, ligne de texte d'une entrée, export `.txt` horodaté complet ou filtré, taille lisible, rotation à 1 Mo
avec 5 fichiers conservés et rotation automatique à l'écriture, syntaxe `bash -n` des scripts `install.sh`/`uninstall.sh`/`screenshots.sh`, couverture des 12 pages et repli sans GTK4, `.spec` RPM :
identification, `Requires` de base et par famille d'actions, sections, `%files`, `%post`/`%preun` sans `kill`, métadonnées et README final), traductions complètes.

## Paquet RPM et scripts d'installation

### Paquet RPM

```bash
sudo dnf install rpm-build rpmdevtools
rpmdev-setuptree
git archive --prefix=hostdeck-0.1.0/ -o ~/rpmbuild/SOURCES/hostdeck-0.1.0.tar.gz HEAD
rpmbuild -ba rpm/hostdeck.spec
sudo dnf install ~/rpmbuild/RPMS/noarch/hostdeck-0.1.0-1*.noarch.rpm
```

Le paquet est `noarch` (Python et données uniquement). Il installe `/usr/bin/hostdeck`, l'assistant `/usr/libexec/hostdeck/hostdeck-helper`, les modules dans le dossier Python système, la politique
polkit `org.nexgen999.HostDeck.policy`, les traductions dans `/usr/share/hostdeck/po/`, `style.css`, l'entrée de bureau, l'icône et les métadonnées AppStream. Les `Requires` couvrent les paquets des
actions de l'assistant ; `%post`/`%postun` mettent à jour les caches (icônes, `.desktop`), `%preun` retire les `__pycache__` sans toucher à `/etc/hostdeck` ni `/var/log/hostdeck`. Dans cet espace de
développement `rpm-build` est absent : le `.spec` n'a pas été construit ici, la commande ci-dessus est celle à lancer sur Fedora.

### Scripts

```bash
tools/install.sh                 # Fedora : dnf, modes 755, msgfmt si présent, lance l'application
tools/install.sh --no-launch     # prépare seulement
tools/install.sh --install-system  # installe aussi dans /usr via meson/ninja
tools/uninstall.sh              # retire le paquet/installation et les caches (données conservées)
tools/uninstall.sh --purge --yes  # retire aussi /etc/hostdeck et /var/log/hostdeck
```

`tools/install.sh` refuse tout système autre que Fedora, installe `python3-gobject`, `gtk4`, `libadwaita` et `polkit` avec `dnf`, rend les scripts exécutables (0755) et compile les `.po` avec `msgfmt`
s'il est présent. Sans `--install-system`, l'application tourne depuis les sources : les actions privilégiées demandent l'assistant installé dans `/usr` (sinon HostDeck affiche « Assistant HostDeck
introuvable » et propose d'installer le paquet ou de lancer `sudo meson install`).

## Journal : export texte et rotation

- Deux fichiers JSONL : `/var/log/hostdeck/commands.jsonl` (actions privilégiées, 0640 root) et `~/.local/state/hostdeck/commands.jsonl` (lectures locales).
- La page **Journal** lit les deux fichiers, filtre par résultat, par **portée** (préfixe d'action : `system`, `systemd`, `webserver`, `sites`, `php`, `db`, `ddns`, `cert`, `apps`, `containers`, `ftp`, `mail`…) et par recherche texte.
- **Export** : bouton « Exporter le journal » → fichier `.txt` horodaté `~/.local/state/hostdeck/exports/journal-AAAAMMJJ-HHMMSS.txt` (créé en `mkdir -p`), avec un en-tête (`# HostDeck — journal des
commandes`, date d'export, nombre d'entrées) puis une ligne par entrée : horodatage, `OK`/`ECHEC`, action, portée, utilisateur, origine (`root` ou `utilisateur`), code, durée, commande et erreur
éventuelle. Si un filtre est actif, seules les entrées affichées sont exportées. La taille du fichier est affichée dans la notification et la taille du journal utilisateur dans la page.
- **Rotation** : avant chaque écriture, si le fichier dépasse **1 Mo**, il est renommé `commands.jsonl.1`, les anciens glissent (`commands.jsonl.2` … `commands.jsonl.5`) et le plus ancien au-delà de 5
est supprimé. La rotation s'applique aux deux journaux ; elle est silencieuse en cas d'erreur de droits (le journal système n'est pas écrit par l'utilisateur).
- Aucun mot de passe ni secret n'est écrit : les champs sensibles sont remplacés par `***` avant écriture (`sanitize_params`).

## Dépannage

- **Port 80 déjà occupé** : `ss -ltnp | grep ':80 '` (ou `systemctl status httpd nginx`). Deux serveurs web actifs en même temps bloquent HostDeck (« httpd et nginx sont actifs en même temps ») :
arrête l'un des deux depuis la page Serveur web. Un autre programme (conteneur publié sur 80, reverse proxy externe) doit être arrêté ou déplacé. Le test `httpd -t`/`nginx -t` affiche la ligne fautive
en cas de doublon de `Listen` ou de `ServerName`.
- **SELinux désactivé** (`getenforce` → `Disabled`) : c'est normal sur la Fedora PS5 cible. HostDeck saute l'étiquetage (`semanage`/`restorecon`) avec une ligne d'information, ne demande pas
`policycoreutils`. S'il est actif et que nginx n'atteint pas PHP-FPM, vérifie `httpd_can_network_connect` (`getsebool -a | grep httpd`).
- **IP résidentielle en messagerie** : le port 25 sortant est souvent bloqué et beaucoup de fournisseurs refusent les IP résidentielles. Le diagnostic de la page Messagerie le dit sans dramatiser.
Solution : renseigner un **relais SMTP sortant** (serveur, port, utilisateur, mot de passe) dans la configuration guidée, puis créer SPF, DKIM, DMARC, MX et PTR chez le fournisseur DNS et cliquer sur
« Vérifier maintenant ». Sans PTR correct, l'envoi direct est presque toujours rejeté.
- **PHP Remi absent** (`php84`/`php83`/`php86` introuvables, `dnf` refuse `--enablerepo=remi`) : vérifie que le dépôt `remi-release` de la bonne version de Fedora est installable (le téléchargement se
fait avec `curl` ; en cas d'échec, l'action renvoie « Le dépôt Remi n'a pas pu être installé »), puis relance « Installer à côté » dans la page PHP. Le PHP système 8.5 reste utilisé en attendant ;
aucune version Remi n'est installée sans le dépôt.
- **« Assistant HostDeck introuvable » ou « pkexec est introuvable »** : installe le paquet RPM ou lance `sudo meson install -C builddir` (l'assistant doit être dans
`/usr/libexec/hostdeck/hostdeck-helper`, chemin déclaré dans la politique polkit). Vérifie `pkexec /usr/libexec/hostdeck/hostdeck-helper --help`.
- **Journal système illisible** : `/var/log/hostdeck/commands.jsonl` est en 0640 root ; ajoute l'utilisateur au groupe `hostdeck` (créé par le paquet) ou lis le fichier en root.
- **GTK4/libadwaita absent** : `sudo dnf install python3-gobject gtk4 libadwaita` puis relance `tools/install.sh` ou `./bin/hostdeck`. Message exact : « HostDeck ne peut pas démarrer : GTK4/libadwaita (PyGObject) est requis ».

## Limites connues et vérifications sur une vraie Fedora

L'espace de développement ne fournit ni systemd, ni polkit, ni root, ni SELinux actif. Les captures réelles montrent donc l'état « système indisponible ».
À vérifier sur la machine Fedora cible :

- lancement réel sous Wayland et X11 ;
- `pkexec /usr/libexec/hostdeck/hostdeck-helper` avec la politique installée (fenêtre d'authentification polkit, action `systemd.control`) ;
- lecture de l'état réel des services via `systemctl show` et affichage des unités installées ;
- lecture du journal système `/var/log/hostdeck/commands.jsonl` par un utilisateur du groupe prévu (sinon un bandeau l'indique) ;
- icônes Adwaita sur Fedora 45, taille de fenêtre et lisibilité ;
- étape 2 : `dnf install -y httpd mod_ssl` / `nginx`, `httpd -t`, `nginx -t`, `systemctl enable --now`, `firewall-cmd --permanent --add-service=http/https` et le retour automatique en cas d'échec de démarrage ;
- le bouton « Tester la configuration » et les actions système demandent les droits root via polkit (une seule fenêtre d'authentification, mémorisée quelques minutes par polkit) ;
- étape 3 : écriture réelle des hôtes virtuels et pools PHP-FPM, `httpd -t` / `nginx -t` sur les fichiers générés, `systemctl reload httpd|nginx`, `systemctl reload-or-restart php-fpm` ;
- étape 3 : création du certificat auto-signé avec `openssl` (chemins `/etc/pki/tls/certs` et `/etc/pki/tls/private`), accès de nginx au socket PHP-FPM (`listen.acl_users`) et éventuel booléen SELinux `httpd_can_network_connect` à vérifier si nginx n'arrive pas à joindre le socket ;
- étape 3 : `semanage fcontext` + `restorecon -R` sur `/srv/www/hostdeck/<nom>` (paquets `policycoreutils` et `policycoreutils-python-utils`), domaine dans le navigateur, ouverture réelle via `Gtk.UriLauncher`, copie dans le presse-papiers et boîte de dialogue « Parcourir » ;
- étape 3 : les captures 10 à 12 de la page Sites et du formulaire n'ont pas pu être générées dans cet espace (GTK4/PyGObject absent) ; lancer `tools/screenshots.sh` sur Fedora pour les produire ;
- SELinux est `Disabled` sur la Fedora PS5 cible : l'étiquetage est sauté sans erreur (ligne d'information dans la page Sites et dans le journal), aucun paquet `policycoreutils` n'est demandé ;
- étape 4 : installation réelle du dépôt Remi (`https://rpms.remirepo.net/fedora/remi-release-<version>.rpm`) et des paquets `phpXX-php-*` ; vérifier sur la Fedora cible que `dnf` accepte
`--enablerepo=remi-safe --enablerepo=remi` et que les chemins `/etc/opt/remi/phpXX/php-fpm.d/`, `/var/opt/remi/phpXX/run/php-fpm/` et les unités `phpXX-php-fpm` correspondent bien aux paquets
installés ;
- étape 4 : `php84 -v`, chargement réel des extensions (`phpXX -m`), accès de nginx/Apache aux sockets des versions Remi (éventuel booléen SELinux `httpd_can_network_connect` ou étiquette du dossier
`/var/opt/remi/phpXX/run/php-fpm/` si SELinux est actif), rechargement réel des unités `phpXX-php-fpm` ;
- étape 4 : la page Sites propose la version choisie parmi les versions installées ; vérifier l'aperçu du pool généré et l'estimation de RAM affichée dans la page PHP ; les captures de la page PHP ne sont pas fournies (pas de GTK4 dans cet espace) ;
- étape 5 : installation réelle de `mariadb-server`/`mariadb` sur la Fedora cible, `systemctl enable --now mariadb`, connexion par socket Unix (`mariadb --protocol=socket --user=root`) et absence de
mot de passe root enregistré ; vérifier que le durcissement (`DROP USER` anonymes, `DROP DATABASE test`, `ALTER USER IF EXISTS 'root'@'localhost' IDENTIFIED VIA unix_socket`) est accepté par la
version de MariaDB de Fedora et que le compte `root@localhost` par socket reste utilisable ;
- étape 5 : création réelle d'une base et d'un utilisateur, connexion PHP avec le mot de passe généré, contenu du fichier `/etc/hostdeck/secrets/<base>.txt` en 0600, affichage unique du mot de passe et bouton Copier ;
- étape 5 : `mariadb-dump` réel (droits sur `/var/backups/hostdeck/`, taille affichée), suppression avec sauvegarde préalable, et réinjection du dump en cas d'échec ;
- étape 5 : fenêtre « Lier une base de données » et bloc de configuration dans la page Sites ; les captures de la page Bases de données et de la page Sites modifiée ne sont pas fournies (pas de GTK4 dans cet espace).
- étape 6 : compte changeip.com réel (ou URL personnalisée) pour vérifier la requête `curl -K -` et les réponses `good`/`nochg`/`badauth`, le service `hostdeck-ddns.service` déclenché par `hostdeck-ddns.timer` toutes les 5 minutes, et la lecture réelle de l'interface réseau avec `ip -4` ;
- étape 6 : obtention Let's Encrypt réelle avec `certbot certonly --webroot` (port 80 joignable depuis Internet, DNS et DNSSEC corrects, `getent ahosts`), paquets Fedora `certbot`,
`python3-certbot-nginx`, `python3-certbot-apache` et minuteur `certbot-renew.timer`, activation éventuelle de `httpd_can_network_connect` si SELinux est actif ;
- étape 6 : blocs proxy Apache (`mod_proxy`, `mod_proxy_http`, `mod_headers` chargés par défaut sur Fedora) et nginx testés sur la machine cible (`httpd -t`, `nginx -t`), en particulier
`upgrade=websocket` avec la version d'Apache de Fedora ; la page Accès et domaines et la fenêtre des emplacements proxy n'ont pas pu être capturées (pas de GTK4 dans cet espace) ;
- étape 7 : téléchargement réel de `https://wordpress.org/latest.tar.gz` et de l'API GitHub `lrsjng/h5ai` depuis la Fedora cible, clés `gzip`/`tar`/`curl`, présence du compte `apache:apache` dans le groupe `apache` (vérifier `id apache` et le propriétaire des fichiers) ;
- étape 7 : installation réelle de WordPress (accès à `wp-admin/`, connexion avec le compte `admin` et le mot de passe affiché une seule fois, présence des tables avec le préfixe aléatoire, HTTPS avec
redirection) et de h5ai (page de listings dans `/files/`, options `view.modes` et titre lus, lecture seule effective du dossier) ; la page Applications n'a pas pu être capturée (pas de GTK4 dans cet
espace).
- étape 8 : installation réelle de `podman`, `slirp4netns`, `fuse-overlayfs` (et `podman-docker` en option) sur la Fedora cible ; vérifier `podman --version`, le mode rootless par défaut via `runuser -u <utilisateur> -- podman ps -a` et la bascule rootful (`/etc/hostdeck/containers/config.json`) ;
- étape 8 : `podman search`, `podman pull` réel avec progression, création d'un conteneur de test (port publié, variable d'environnement, volume dans `/srv/`, `--restart=unless-stopped`), journaux
`podman logs --tail 200`, redémarrage/arrêt/suppression, suppression d'image refusée quand un conteneur l'utilise, exposition via un site (emplacement proxy prérempli vers `http://127.0.0.1:<port>`
puis `httpd -t`/`nginx -t`), estimation de mémoire sur 12/14 Go ; la page Conteneurs et ses fenêtres n'ont pas pu être capturées (pas de GTK4 dans cet espace).
- étape 9 : installation réelle de `vsftpd` sur la Fedora cible, vérifier que le drop-in systemd (`ExecStart=/usr/sbin/vsftpd /etc/hostdeck/ftp/vsftpd.conf`) remplace bien la ligne d'origine et que
`systemctl restart vsftpd` démarre le service ; connexion FTP réelle sur le port 21 avec un compte créé (chroot sur le dossier du site, lecture seule avec `write_enable=NO`, écriture avec le groupe
`apache` + `chmod g+rwX`), TLS explicite avec le certificat d'un site et refus des connexions non chiffrées, ouverture des ports passifs dans firewalld (`firewall-cmd --permanent
--add-port=<min>-<max>/tcp`), `vsftpd -v` pour la version ;
- étape 9 : SFTP réel sur le port 22 : le dossier `ChrootDirectory` d'un site est en général `apache:apache` ; `sshd` exige pour `ChrootDirectory` un dossier appartenant à root et non modifiable par
le groupe ou les autres. À vérifier sur la machine cible : si `sshd` refuse la session SFTP (journal `sshd` : « bad ownership or modes for chroot directory »), remplacer le propriétaire du dossier du
site par root (par exemple `chown root:apache` et `chmod 0755`, ou un sous-dossier dédié) ; HostDeck ne modifie pas le propriétaire du dossier du site ; vérifier aussi que `Include
/etc/ssh/sshd_config.d/*.conf` est présent dans `sshd_config` (cas par défaut sur Fedora) ; la page FTP et sa fenêtre de mot de passe n'ont pas pu être capturées (pas de GTK4 dans cet espace).
- étape 10 : installation réelle de `postfix`, `dovecot` et `opendkim` sur la Fedora cible ; vérifier `postfix check`, `doveconf -n` et `systemctl reload postfix`/`dovecot` ainsi que `systemctl
restart opendkim` sur les fichiers générés ; le compte système `vmail` (UID/GID 1002 dans les tables) doit exister ou être créé par les paquets : vérifier `id vmail` et adapter le cas échéant, et
créer le dossier `/var/vmail` avec les bons droits si nécessaire ;
- étape 10 : **envoi direct** : le port 25 sortant est souvent bloqué chez les fournisseurs d'accès et beaucoup de fournisseurs de messagerie refusent les IP résidentielles ; dans ce cas, configurer
un **relais SMTP sortant** (serveur, port, utilisateur, mot de passe) et créer SPF, DKIM, DMARC, MX et PTR chez le fournisseur DNS ; le test du port 25 et la détection d'IP résidentielle sont des
**indications**, pas une garantie ;
- étape 10 : vérifier sur la machine cible que le service `opendkim` de Fedora lit bien `/etc/opendkim.conf` avec `Socket inet:8891@127.0.0.1`, que Postfix joint le milter (sinon
`milter_default_action = accept` laisse passer le courrier), que dovecot trouve le socket `private/auth` dans `/var/spool/postfix/` et que le dossier `/var/vmail` est accessible à l'utilisateur
`vmail` (vérifier aussi SELinux si actif : `semanage`/booléens) ; l'ouverture des ports 25, 587, 465 et 993 dans firewalld n'est pas faite par cette étape ;
- étape 10 : vérifier la remise réelle dans `/var/vmail/<domaine>/<local>/Maildir`, l'accès IMAPS sur le port 993 avec le certificat du site choisi et le mot de passe affiché une seule fois, l'envoi
authentifié sur 587/465, la relève `dig` sur les enregistrements publiés et la sauvegarde du dossier mail à la suppression d'un compte ; la page Messagerie et la fenêtre de mot de passe n'ont pas pu
être capturées (pas de GTK4 dans cet espace).

- étape 11 : construction réelle du RPM avec `rpmbuild -ba rpm/hostdeck.spec` (non exécutée ici : `rpm-build` absent), installation et désinstallation par `dnf`, vérification de `%post`/`%preun`, de
l'entrée de bureau et de l'icône ; exécution de `tools/install.sh` et `tools/uninstall.sh` sur la Fedora cible (les scripts sont seulement vérifiés par `bash -n` et par tests unitaires dans cet
espace) ; génération des captures avec `tools/screenshots.sh` sur une machine avec GTK4 (non générées ici) ; contrôle visuel de la page Journal (filtre par portée, export `.txt`), de la page
Réglages/À propos et du bouton « Ouvrir le README ».

## Feuille de route détaillée

Feuille de route terminée : les étapes 0 à 11 sont livrées. Chaque étape a ajouté des actions d'assistant testées, un aperçu avant modification, une sauvegarde dans `/etc/hostdeck/backups/`, un test
de configuration et une annulation en cas d'échec. Les évolutions futures restent à proposer dans les issues du dépôt.

## Licence

MIT — voir [LICENSE](LICENSE). © 2026 nexgen999.
