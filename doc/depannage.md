# Dépannage

## Installation et lancement

- **`bash: tools/install.sh: Permission non accordée`** : lance
  `bash tools/install.sh` (ou rends le script exécutable :
  `chmod +x tools/*.sh bin/*`). Le script rétablit ensuite les modes 0755.
- **GTK4/libadwaita absent** : `sudo dnf install python3-gobject gtk4 libadwaita`
  puis relance `bash tools/install.sh` ou `./bin/hostdeck`. Message exact :
  « HostDeck ne peut pas démarrer : GTK4/libadwaita (PyGObject) est requis ».
- **« Assistant HostDeck introuvable » ou « pkexec est introuvable »** :
  installe le paquet RPM ou lance `sudo meson install -C builddir`. L'assistant
  doit être dans `/usr/libexec/hostdeck/hostdeck-helper`. Vérifie avec
  `pkexec /usr/libexec/hostdeck/hostdeck-helper --help`.
- **L'icône n'apparaît pas dans le menu** : relance `bash tools/install.sh` ou
  `update-desktop-database ~/.local/share/applications` et
  `gtk-update-icon-cache ~/.local/share/icons/hicolor`.
- **Raccourci du bureau non cliquable** : clic droit → « Autoriser le lancement »,
  ou `gio set ~/Desktop/org.nexgen999.HostDeck.desktop metadata::trusted true`.

## Serveur web

- **Port 80 déjà occupé** : `ss -ltnp | grep ':80 '` ou
  `systemctl status httpd nginx`. Deux serveurs actifs en même temps bloquent
  HostDeck (« httpd et nginx sont actifs en même temps ») : arrête l'un des deux
  depuis la page Serveur web. Un conteneur ou un autre programme sur le port 80
  doit être arrêté ou déplacé. `httpd -t` / `nginx -t` affiche la ligne fautive.
- **SELinux désactivé** (`getenforce` → `Disabled`) : cas normal sur la Fedora
  PS5 cible. HostDeck saute l'étiquetage (`semanage`/`restorecon`) avec une ligne
  d'information et ne demande pas `policycoreutils`.
- **SELinux actif et nginx n'atteint pas PHP-FPM** : vérifie
  `getsebool -a | grep httpd` et active `httpd_can_network_connect` si besoin.

## PHP

- **PHP Remi absent** (`php84`/`php83`/`php86` introuvables, `dnf` refuse
  `--enablerepo=remi`) : vérifie que le dépôt `remi-release` de la bonne version
  de Fedora est installable. Sinon le message « Le dépôt Remi n'a pas pu être
  installé » s'affiche et le PHP système 8.5 reste utilisé.

## Messagerie

- **IP résidentielle** : le port 25 sortant est souvent bloqué et beaucoup de
  fournisseurs refusent les IP résidentielles. Le diagnostic de la page
  Messagerie le dit sans dramatiser. Solution : renseigner un **relais SMTP
  sortant** (serveur, port, utilisateur, mot de passe), créer SPF, DKIM, DMARC,
  MX et PTR chez le fournisseur DNS, puis cliquer sur « Vérifier maintenant ».

## Journal

- **Journal système illisible** : `/var/log/hostdeck/commands.jsonl` est en 0640
  root. Ajoute l'utilisateur au groupe `hostdeck` (créé par le paquet) ou lis le
  fichier en root.

## Mise à jour automatique

- **Rien ne se passe au lancement** : vérifie la connexion Internet, puis que le
  dossier du projet est modifiable (pas `/usr`). Teste avec
  `git -C ~/PS5-Fedora_Web-Server-Manager log -1 --oneline`.
- **Mise à jour refusée** : l'archive distante est rejetée si elle contient un
  chemin `..`, un lien symbolique ou pas de dossier `hostdeck/`. Relance
  `git pull` à la main.
- **Pas de vérification immédiate après relance** : normal, la relance pose
  `HOSTDECK_JUST_UPDATED=1`.

## Autres

- **Sauvegardes** : `/etc/hostdeck/backups/` (10 conservées par type).
- **Réinitialiser les préférences** : supprime `~/.config/hostdeck`.
- **Sites et données** : `/srv/www/hostdeck/<nom>` et `/var/backups/hostdeck/`.
