# Bases de données MariaDB

<img src="../data/icons/services/mariadb.svg" width="36">

Page **Bases de données** : installer MariaDB, sécuriser l'accès root, créer des
bases avec un utilisateur dédié et les lier aux sites.

## Installation et durcissement

- **Installer MariaDB** : `dnf install -y mariadb-server mariadb`, puis
  `systemctl enable --now mariadb`. Un bouton **Démarrer MariaDB** apparaît si
  le service est arrêté.
- **Premier durcissement** (équivalent de `mariadb-secure-installation`, sans
  mot de passe root) :
  - suppression des comptes anonymes et de la base `test` ;
  - suppression des accès `root` depuis un autre hôte que `localhost` ;
  - `root@localhost` limité au socket Unix (`IDENTIFIED VIA unix_socket`) ;
  - vérification par requêtes en lecture.

L'accès root se fait uniquement par socket Unix :
`mariadb --protocol=socket --user=root`. Aucun mot de passe root n'est stocké.

## Créer une base

- Base en `utf8mb4` (`utf8mb4_unicode_ci`) ;
- utilisateur dédié `'utilisateur'@'localhost'` ;
- mot de passe généré : 24 caractères alphanumériques ;
- aperçu SQL avant confirmation ;
- secret écrit en 0600 dans `/etc/hostdeck/secrets/<base>.txt` ;
- mot de passe affiché **une seule fois** avec bouton **Copier le mot de passe** ;
- métadonnées dans `/etc/hostdeck/db/databases.json` ;
- jamais de mot de passe dans le journal.

Noms acceptés : `^[a-z][a-z0-9_]{0,31}$` pour les bases,
`^[a-z][a-z0-9_]{0,15}$` pour les utilisateurs. Bases et comptes système refusés.
Aucune requête SQL n'est construite par concaténation : SQL fixe, paramètres par
entrée standard.

## Lier une base à un site

Depuis la page **Sites** : bouton **Lier une base de données**, aperçu du bloc
de configuration (`DB_HOST`, `DB_NAME`, `DB_USER`), boutons **Copier le bloc**
et **Délier la base**. La liaison est enregistrée par `db.link`.

## Sauvegarde et suppression

- **Sauvegarde manuelle** : `mariadb-dump --protocol=socket --user=root
  --single-transaction --routines --triggers` vers
  `/var/backups/hostdeck/<base>-<horodatage>.sql` en 0600. La taille est
  affichée et inscrite au journal.
- **Suppression** : confirmation obligatoire, **sauvegarde obligatoire avant**
  (jamais de suppression sans dump réussi), suppression de la base, de
  l'utilisateur et du fichier de secret, puis vérification. Si la vérification
  échoue, le dump est réinjecté.

## Actions de l'assistant

`db.list`, `db.install`, `db.start`, `db.harden`, `db.create`, `db.dump`,
`db.drop`, `db.link`.

## Vérifier à la main

```bash
systemctl status mariadb
sudo mariadb --protocol=socket --user=root -e 'SHOW DATABASES;'
ls -l /etc/hostdeck/secrets/ /var/backups/hostdeck/
```
