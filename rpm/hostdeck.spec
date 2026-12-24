# Spécification RPM de HostDeck.
#
# Construction sur Fedora :
#   sudo dnf install rpm-build rpmdevtools meson ninja-build
#   rpmdev-setuptree
#   git archive --prefix=hostdeck-%{version}/ -o ~/rpmbuild/SOURCES/hostdeck-%{version}.tar.gz HEAD
#   rpmbuild -ba rpm/hostdeck.spec
#   sudo dnf install ~/rpmbuild/RPMS/noarch/hostdeck-%{version}-1*.noarch.rpm
#
# Le paquet est "noarch" : tout est en Python et en fichiers de données.
# L'application ne tourne jamais en root ; l'assistant
# /usr/libexec/hostdeck/hostdeck-helper est lancé par polkit (pkexec).

%global project    hostdeck
%global github     nexgen999/PS5-Fedora_Web-Server-Manager
%global appid      org.nexgen999.HostDeck

Name:      %{project}
Version:   0.1.0
Release:   1%{?dist}
Summary:   Installe et gère un serveur web Fedora sans taper de commande

License:   MIT
URL:       https://github.com/%{github}
Source0:   %{name}-%{version}.tar.gz
BuildArch: noarch

# Application (interface GTK4 + libadwaita, assistant polkit).
Requires:  python3
Requires:  python3-gobject
Requires:  gtk4
Requires:  libadwaita
Requires:  polkit
Requires:  dnf

# Une ligne par famille d'actions de l'assistant (hostdeck/helper/actions.py) :
# system.info / systemd.*          -> systemd (systemctl), /proc, iproute
Requires:  systemd
Requires:  iproute
# webserver.* (test, install, switch, test de configuration) -> httpd, mod_ssl, nginx
Requires:  httpd
Requires:  mod_ssl
Requires:  nginx
# firewall.open_web / firewall.web_status -> firewall-cmd
Requires:  firewalld
# sites.* / php85.install / php.* -> PHP 8.5, extensions utiles, openssl, SELinux
Requires:  php-cli
Requires:  php-fpm
Requires:  php-mbstring
Requires:  php-xml
Requires:  php-gd
Requires:  php-mysqlnd
Requires:  php-opcache
Requires:  php-curl
Requires:  php-zip
Requires:  php-intl
Requires:  php-bcmath
Requires:  openssl
Requires:  policycoreutils
Requires:  policycoreutils-python-utils
# php.install (versions Remi 8.3/8.4/8.6) -> curl pour le RPM remi-release
Requires:  curl
# db.* (list, install, start, harden, create, dump, drop, link) -> MariaDB
Requires:  mariadb
Requires:  mariadb-server
# ddns.* (save, check, update, enable, disable) -> curl, ip
Requires:  /usr/bin/curl
# cert.* (install, issue, renew) et proxy.save -> certbot et greffons web
Requires:  certbot
Requires:  python3-certbot-nginx
Requires:  python3-certbot-apache
# apps.install_wordpress / apps.install_h5ai -> tar, gzip, unzip, curl
Requires:  tar
Requires:  gzip
Requires:  unzip
# containers.* (list, install, set_mode, search, pull, create, action, logs, remove_image)
Requires:  podman
Requires:  slirp4netns
Requires:  fuse-overlayfs
# ftp.* (list, install, configure, account.*) -> vsftpd ; sftp.account.create -> sshd
Requires:  vsftpd
Requires:  openssh-server
Requires:  shadow-utils
Requires:  util-linux
# mail.* (list, diagnose, install, configure, account.*, dkim.generate, dns.verify)
Requires:  postfix
Requires:  dovecot
Requires:  opendkim
Requires:  bind-utils
# Encodage, rsync absent : HostDeck n'utilise ni rsync ni shell.

# Paquets seulement utiles pour les fonctions optionnelles.
Recommends: meson
Recommends: ninja-build
Recommends: podman-docker

%description
HostDeck est une application de bureau GTK4/libadwaita pour Fedora qui installe
et gère un serveur web sans taper de commande : Apache ou nginx, PHP 8.3 à 8.6,
MariaDB, sites et certificats Let's Encrypt, DDNS, reverse proxy, WordPress et
h5ai, conteneurs Podman, FTP/SFTP et messagerie (Postfix, Dovecot, OpenDKIM).
Chaque modification passe par un aperçu, une sauvegarde, un test de
configuration, un rechargement et une annulation en cas d'échec.
L'interface est disponible en français et en anglais.

%prep
%setup -q

%build
# Rien à compiler : application Python et fichiers de données.

%install
install -Dpm 0755 bin/hostdeck %{buildroot}%{_bindir}/hostdeck
install -Dpm 0755 bin/hostdeck-helper %{buildroot}%{_libexecdir}/hostdeck/hostdeck-helper
install -Dpm 0755 bin/hostdeck-uninstall %{buildroot}%{_bindir}/hostdeck-uninstall
install -Dpm 0755 tools/uninstall.sh %{buildroot}%{_datadir}/hostdeck/uninstall.sh
install -d %{buildroot}%{python3_sitelib}
cp -a hostdeck %{buildroot}%{python3_sitelib}/hostdeck
find %{buildroot}%{python3_sitelib}/hostdeck -type d -name __pycache__ -prune -exec rm -rf {} +
find %{buildroot}%{python3_sitelib}/hostdeck -type f -name '*.pyc' -delete
install -Dpm 0644 data/%{appid}.png %{buildroot}%{_datadir}/icons/hicolor/256x256/apps/%{appid}.png
install -d %{buildroot}%{_datadir}/hostdeck/icons
cp -a data/icons/services %{buildroot}%{_datadir}/hostdeck/icons/services
install -Dpm 0644 CHANGELOG.md %{buildroot}%{_datadir}/hostdeck/CHANGELOG.md
install -Dpm 0644 data/%{appid}.desktop %{buildroot}%{_datadir}/applications/%{appid}.desktop
install -Dpm 0644 data/%{appid}.appdata.xml %{buildroot}%{_datadir}/metainfo/%{appid}.appdata.xml
install -Dpm 0644 data/%{appid}.policy %{buildroot}%{_datadir}/polkit-1/actions/%{appid}.policy
install -Dpm 0644 data/style.css %{buildroot}%{_datadir}/hostdeck/style.css
install -d %{buildroot}%{_datadir}/hostdeck/po
install -pm 0644 po/fr.po po/en.po %{buildroot}%{_datadir}/hostdeck/po/

%check
python3 -m compileall -q %{buildroot}%{python3_sitelib}/hostdeck

%files
%license LICENSE
%doc README.md
%{_bindir}/hostdeck
%{_bindir}/hostdeck-uninstall
%{_libexecdir}/hostdeck/hostdeck-helper
%{_datadir}/hostdeck/uninstall.sh
%{python3_sitelib}/hostdeck
%{_datadir}/hostdeck/style.css
%{_datadir}/hostdeck/po/fr.po
%{_datadir}/hostdeck/po/en.po
%{_datadir}/polkit-1/actions/%{appid}.policy
%{_datadir}/applications/%{appid}.desktop
%{_datadir}/metainfo/%{appid}.appdata.xml
%{_datadir}/icons/hicolor/256x256/apps/%{appid}.png
%{_datadir}/hostdeck/CHANGELOG.md
%{_datadir}/hostdeck/icons/services

%post
update-desktop-database -q %{_datadir}/applications &>/dev/null || :
gtk-update-icon-cache -q -t %{_datadir}/icons/hicolor &>/dev/null || :
# Le journal système est lisible par root ; le groupe hostdeck est optionnel.
getent group hostdeck &>/dev/null || groupadd -r hostdeck &>/dev/null || :
if [ -d /var/log/hostdeck ]; then
  chgrp hostdeck /var/log/hostdeck/commands.jsonl 2>/dev/null || :
  chmod 0640 /var/log/hostdeck/commands.jsonl 2>/dev/null || :
fi

%postun
update-desktop-database -q %{_datadir}/applications &>/dev/null || :
gtk-update-icon-cache -q -t %{_datadir}/icons/hicolor &>/dev/null || :
# Aucun service n'est activé par HostDeck : rien à arrêter ici.

%preun
# Retrait des fichiers Python compilés dans l'installation système.
find %{python3_sitelib}/hostdeck -type d -name __pycache__ -prune -exec rm -rf {} + &>/dev/null || :
# Les données utilisateur (/etc/hostdeck, /var/log/hostdeck) sont conservées.

%changelog
* Thu Dec 24 2026 nexgen999 <nexgen999@users.noreply.github.com> - 0.1.0-1
- Première version : étapes 0 à 11 (interface, assistant polkit, serveur web,
  sites, PHP, MariaDB, domaines et certificats, applications web, conteneurs,
  FTP/SFTP, messagerie, paquet RPM).
  - Étape 12 : icône de serveur web, menu Désinstaller, mise à jour automatique.
