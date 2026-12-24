# Sites (hôtes virtuels)

Page **Sites** : créer et gérer les sites hébergés par Apache ou nginx.

## Liste des sites

Chaque site affiche son nom, ses domaines, son serveur, sa version PHP et son
état (actif/inactif, HTTPS). Actions disponibles : **Modifier**,
**Activer/Désactiver**, **Tester la configuration**, **Ouvrir dans le
navigateur**, **Copier l'URL**, **Supprimer**, **Gérer les emplacements proxy**
et le bloc « Base de données liée ».

## Nouveau site

Le formulaire guidé demande :

- **nom** du site (lettres minuscules, chiffres, tirets) ;
- **domaines** et alias ;
- **dossier racine** (bouton Parcourir), par défaut `/srv/www/hostdeck/<nom>`,
  créé en 0755 (jamais 0777) ;
- **serveur cible** (suit le serveur actif par défaut) ;
- **version PHP** ou aucun ; pool PHP-FPM **par site** ou **partagé** ;
- **redirection HTTP → HTTPS** ;
- **certificat** : aucun ou auto-signé (`openssl`).

Un **aperçu complet du fichier de configuration** est affiché avant validation.

## Fichiers générés

| Élément | Emplacement |
|---|---|
| Hôte virtuel | `/etc/httpd/conf.d/hostdeck-<nom>.conf` ou `/etc/nginx/conf.d/hostdeck-<nom>.conf` |
| Pool PHP-FPM du site | socket `/run/php-fpm/hostdeck-<nom>.sock` |
| Pool partagé | `/run/php-fpm/hostdeck-shared.sock` |
| Métadonnées | `/etc/hostdeck/sites/<nom>.json` |
| Certificat auto-signé | `/etc/pki/tls/certs/hostdeck-<nom>.crt` et clé privée 0600 dans `/etc/pki/tls/private/` |

Chaque fichier généré porte l'en-tête « Généré par HostDeck ». Un fichier sans
cet en-tête n'est **jamais écrasé ni supprimé**.

La désactivation renomme le fichier en `.disabled` ; les fichiers du site
restent en place. La suppression retire la configuration et les métadonnées,
**le dossier racine est conservé**.

## SELinux

- Actif : `semanage fcontext -a -t httpd_sys_content_t` puis `restorecon -R`
  sur le dossier du site (action `selinux.fcontext`).
- Désactivé (`getenforce` → `Disabled`) : étiquetage sauté proprement, avec une
  ligne d'information dans la page et dans le journal.

## Site nginx et PHP

Quand le site cible nginx, le pool PHP-FPM reçoit
`listen.acl_users = apache,nginx` pour que nginx puisse ouvrir le socket.

## Cycle de modification

`aperçu → confirmation → sauvegarde sites-… → écriture atomique → php-fpm -t →
httpd -t / nginx -t → rechargement → annulation si échec → journal`.

## Actions de l'assistant

`sites.list` (lecture), `sites.apply` (créer, modifier, activer, désactiver),
`sites.remove`, `site.test`, `selinux.fcontext`.

## Vérifier à la main

```bash
ls /etc/httpd/conf.d/hostdeck-* /etc/nginx/conf.d/hostdeck-*
sudo httpd -t ; sudo nginx -t
systemctl list-units 'php*-php-fpm*'
```
