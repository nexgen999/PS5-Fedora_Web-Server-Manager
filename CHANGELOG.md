# Journal des modifications de HostDeck

Toutes les étapes notables du projet. L'application lit ce fichier depuis
**Menu principal → Journal des modifications**.

## Version 0.1.0 — 24 décembre 2026

### Étape 12 — icône, menu Désinstaller, mise à jour automatique, documentation

- **Icône du projet** : icône *Synology Webstation* (dashboardicons.com), utilisée
  pour le lanceur du bureau, l'entrée de menu, l'en-tête de la fenêtre et le README.
- **Icônes de services** : icônes dashboardicons.com pour Apache, nginx, PHP,
  MariaDB, WordPress, Podman, Docker, Postfix, Dovecot, Filezilla/FTP,
  Let's Encrypt, GitHub, Fedora et h5ai, affichées dans la barre latérale et dans
  la documentation.
- **Menu Désinstaller** : entrée « Désinstaller HostDeck » (clic droit sur l'icône
  du bureau ou du menu Applications) qui lance `bin/hostdeck-uninstall`
  (`tools/uninstall.sh` pour un dépôt, `pkexec dnf remove -y hostdeck` pour un RPM).
- **Mise à jour automatique** : au lancement, HostDeck compare sa révision à
  `main` sur GitHub. Si une nouvelle révision existe, il télécharge l'archive,
  l'applique, l'enregistre dans `REVISION` et se relance seul. Option
  `--no-update` pour désactiver ce contrôle.
- **Icône et raccourci** : `tools/install.sh` crée l'entrée de menu, l'icône et un
  raccourci sur le bureau ; `tools/uninstall.sh` les retire.
- **Documentation** : README allégé (badges, icônes, liens) et documentation
  complète par service dans `doc/`, journal des modifications et suivi
  d'avancement (`doc/AVANCEMENT.md`).
- **Journal des modifications dans l'application** : nouvelle fenêtre accessible
  par le menu principal (`app.changelog`), traduite en français et en anglais.

### Étape 11 — finitions et paquet RPM

- Paquet RPM `rpm/hostdeck.spec` (`noarch`, dépendances par famille d'actions,
  `%post`/`%postun` pour les caches, `%preun` sans toucher aux données).
- Scripts `tools/install.sh` (Fedora, dnf, modes 755, `msgfmt`, `--install-system`,
  `--no-launch`, `--no-dnf`) et `tools/uninstall.sh` (`--yes`, `--purge`).
- Journal : filtre par portée, export `.txt` horodaté, rotation à 1 Mo
  (5 fichiers conservés).
- Page À propos avec bouton « Ouvrir le README », captures `tools/screenshots.sh`.

### Étape 10 — messagerie

- Postfix, Dovecot, OpenDKIM : installation, diagnostic (port 25, IP résidentielle,
  PTR), configuration guidée avec aperçu, comptes et alias, mots de passe générés
  affichés une seule fois, DKIM 2048 bits, enregistrements DNS MX/A/PTR/SPF/DKIM/DMARC
  et vérification `dig`, relais SMTP sortant.

### Étape 9 — FTP et SFTP

- vsftpd géré (`/etc/hostdeck/ftp/vsftpd.conf`, drop-in systemd), comptes
  rattachés à un site, chroot, lecture seule ou écriture, TLS explicite, ports
  passifs ouverts dans firewalld, bannière, limites.
- SFTP par blocs `Match User` dans `/etc/ssh/sshd_config.d/hostdeck-sftp.conf`
  avec `sshd -t` avant rechargement.

### Étape 8 — conteneurs Podman

- Podman rootless par défaut, bascule rootful explicite, conteneurs et images,
  création guidée (ports, variables, volumes limités à `/srv/` et
  `/var/lib/hostdeck/`), progression de `podman pull`, journaux, estimation de
  mémoire, exposition via un site (reverse proxy).

### Étape 7 — WordPress et h5ai

- WordPress : téléchargement officiel, vérification de l'archive, `wp-config.php`
  avec clés aléatoires, base MariaDB liée ou créée, préfixe de table aléatoire,
  installation silencieuse, mot de passe admin affiché une seule fois.
- h5ai : dernière version GitHub, dossier dédié, configuration minimale, lecture
  seule par défaut.

### Étape 6 — accès, certificats et reverse proxy

- DDNS changeip.com ou URL personnalisée, service et minuteur 5 minutes.
- Certificats Let's Encrypt par site (`--webroot`), expiration, renouvellement,
  classification des erreurs DNS/port 80.
- Emplacements reverse proxy Apache et nginx avec aperçu et WebSocket.

### Étape 5 — MariaDB

- Installation, durcissement (comptes anonymes, base `test`, root par socket
  Unix), bases et utilisateurs avec mot de passe généré, sauvegarde
  `mariadb-dump`, suppression précédée d'une sauvegarde obligatoire, liaison
  base-site.

### Étape 4 — PHP multi-versions

- PHP 8.5 système et versions Remi 8.3, 8.4, 8.6 en parallèle, extensions,
  réglages (`99-hostdeck.ini`), estimation de RAM des pools.

### Étape 3 — sites et PHP 8.5

- Hôtes virtuels Apache et nginx générés par site, pools PHP-FPM dédiés ou
  partagés, certificat auto-signé, SELinux (`semanage`/`restorecon`), cycle
  aperçu → sauvegarde → test → rechargement → annulation.

### Étape 2 — serveur web

- Installation et bascule Apache/nginx, démarrage, arrêt, test de configuration,
  ouverture des ports 80 et 443 dans firewalld, sauvegardes.

### Étape 1 — moteur

- Assistant privilégié par polkit, liste blanche d'actions, journal JSONL,
  tableau de bord en lecture seule, page Journal, page Réglages, traductions.

### Étape 0 — squelette

- Fenêtre GTK4/libadwaita, barre latérale, pages, préférences, page À propos,
  icône, `.desktop`, build Meson.
