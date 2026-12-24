# PHP 8.5 et versions parallèles

<img src="../data/icons/services/php.svg" width="36">

Page **PHP** : installer PHP 8.5, ajouter les versions Remi 8.3, 8.4 et 8.6 à
côté, choisir les extensions et régler la mémoire.

## Versions

| Version | Origine | Paquets | Unité |
|---|---|---|---|
| 8.5 | Fedora (PHP système) | `php-cli`, `php-fpm`, `php-<ext>` | `php-fpm` |
| 8.3 | Remi | `php83-php-cli`, `php83-php-fpm`… | `php83-php-fpm` |
| 8.4 | Remi | `php84-php-cli`, `php84-php-fpm`… | `php84-php-fpm` |
| 8.6 | Remi | `php86-php-cli`, `php86-php-fpm`… | `php86-php-fpm` |

Le bouton **Installer à côté** installe d'abord le dépôt `remi-release` si
besoin (téléchargé avec `curl`), puis les paquets `phpXX-php-*`. Les paquets
`php-*` du système ne sont **jamais** modifiés. L'unité est testée
(`php-fpm -t`) puis activée et démarrée.

## Extensions

Cases à cocher : `mbstring`, `xml`, `gd`, `mysqlnd`, `opcache`, `curl`, `zip`,
`intl`, `bcmath`. Le bouton **Installer les extensions cochées** installe
`phpXX-php-<ext>` (ou `php-<ext>` pour 8.5), teste et recharge l'unité.

## Réglages par version

- `memory_limit`, `upload_max_filesize`, `post_max_size`,
  `max_execution_time`, `max_input_time` ;
- `max_children` (1 à 32) ;
- **estimation de RAM** du pool : processus × `memory_limit` + 20 % de buffers.

Valeurs par défaut petites : 2 processus, 128M (la machine cible a 12/14 Go et
tourne sur CPU).

Fichiers écrits :

- `/etc/php.d/99-hostdeck.ini` pour 8.5 ;
- `/etc/opt/remi/phpXX/php.d/99-hostdeck.ini` pour les versions Remi ;
- sockets : `/run/php-fpm/` ou `/var/opt/remi/phpXX/run/php-fpm/` ;
- métadonnées : `/etc/hostdeck/php/<version>.json`.

## Lien avec les sites

La version PHP choisie dans un site pilote le socket FPM, le dossier de pool et
la configuration générée. Changer de version sur un site régénère son pool.

## Cycle

`aperçu → confirmation → sauvegarde php-… → écriture atomique → php-fpm -t →
systemctl reload-or-restart phpXX-php-fpm → annulation si échec → journal`.

## Actions de l'assistant

`php.list`, `php.install`, `php.configure`, `php.extensions.install`,
`php.test`.

## Vérifier à la main

```bash
php -v ; php84 -v ; php85 -m
systemctl status php-fpm php83-php-fpm
php-fpm -t
```
