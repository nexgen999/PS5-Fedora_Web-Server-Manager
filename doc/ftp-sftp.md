# FTP et SFTP

<img src="../data/icons/services/filezilla.svg" width="36">

Page **FTP** : service vsftpd, comptes FTP limités aux dossiers des sites et
comptes SFTP sur le port 22.

## Service vsftpd

- État : version, actif/arrêté, démarrage automatique ; `proftpd` est détecté
  s'il est présent mais HostDeck reste sur `vsftpd` par défaut.
- **Installer vsftpd** : `dnf install -y vsftpd`, écriture de la configuration
  gérée, `systemctl enable --now vsftpd` (désactivation si le démarrage échoue).
- **Activer / Arrêter le service**.
- État de `sshd` pour SFTP (port 22) affiché dans la même section.

## Configuration FTP

- Fichier géré `/etc/hostdeck/ftp/vsftpd.conf` — le fichier de la distribution
  n'est jamais modifié.
- Drop-in systemd `/etc/systemd/system/vsftpd.service.d/hostdeck.conf` :
  `ExecStart=/usr/sbin/vsftpd /etc/hostdeck/ftp/vsftpd.conf`.
- **TLS explicite** (`ssl_enable=YES`) avec le certificat d'un site choisi dans
  `/etc/pki/tls/`, option **refuser les connexions non chiffrées**
  (`force_local_logins_ssl=YES`, `force_local_data_ssl=YES`).
- **Ports passifs** (40000–40100 par défaut, 1000 ports au plus) enregistrés
  dans `/etc/hostdeck/ftp/settings.json` et **ouverts dans firewalld** si actif
  (`--permanent --add-port=<min>-<max>/tcp`, `--reload`).
- **Bannière** : `/etc/hostdeck/ftp/banner.txt`, 200 caractères au plus, une ligne.
- **Limites** : `max_per_ip` (1 à 50, défaut 4) et débit par compte
  (`local_max_rate` en octets/s, 0 = illimité).
- **Aperçu complet du fichier `vsftpd.conf`** avant validation.

## Comptes FTP

- Rattachés à un site existant ; nom validé `^[a-z][a-z0-9-]{2,30}$` ; noms
  système réservés refusés.
- Compte système **sans shell** (`/sbin/nologin`), racine limitée au dossier du
  site (`chroot_local_user=YES`, `allow_writeable_chroot=YES`).
- **Écriture autorisée ou lecture seule** : réglage par compte `write_enable=NO`
  dans `/etc/hostdeck/ftp/users/<compte>` ; en écriture, ajout au groupe `apache`
  et `chmod -R g+rwX` sur le dossier du site.
- **Mot de passe généré affiché une seule fois** (bouton **Copier**), secret
  0600 dans `/etc/hostdeck/secrets/ftp-<compte>.txt`.
- Liste des comptes, **changement de mot de passe**, **suppression** avec
  confirmation (`userdel` sans `-r`, le dossier du site est conservé).

## SFTP

- Compte rattaché à un site, limité à son dossier par un bloc `Match User` dans
  le seul fichier `/etc/ssh/sshd_config.d/hostdeck-sftp.conf` :
  `ChrootDirectory <dossier du site>`, `ForceCommand internal-sftp`,
  `AllowTcpForwarding no`, `AllowAgentForwarding no`, `X11Forwarding no`,
  `PermitTunnel no`.
- **`sshd -t` avant rechargement** (`systemctl reload sshd`) et annulation du
  compte et du fichier si le test ou le rechargement échoue. Le reste de
  `sshd_config` n'est jamais modifié.

## Actions de l'assistant

`ftp.list`, `ftp.install`, `ftp.configure`, `ftp.account.create`,
`sftp.account.create`, `ftp.account.password`, `ftp.account.remove`.

## Vérifier à la main

```bash
systemctl status vsftpd sshd
cat /etc/hostdeck/ftp/vsftpd.conf
sudo sshd -t
sudo firewall-cmd --list-ports
```
