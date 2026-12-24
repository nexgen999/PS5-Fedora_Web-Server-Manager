# Applications web — WordPress et h5ai

<img src="../data/icons/services/wordpress.svg" width="36"> <img src="../data/icons/services/h5ai.svg" width="36">

Page **Applications web** : installer WordPress ou h5ai sur un site existant ou
créé à la volée (nom, domaines, dossier racine, serveur actif, PHP installé,
certificat auto-signé par défaut). Une confirmation avec aperçu précède chaque
installation.

## WordPress

- Téléchargement officiel `https://wordpress.org/latest.tar.gz` avec `curl`
  (liste d'arguments, sans shell, délai maximal 240 s).
- Vérification de l'archive : `gzip -t`, `tar -tzf`, structure `wordpress/`
  attendue, chemins refusés, empreinte SHA-256 inscrite au journal.
- Extraction sans propriétaire ni permissions de l'archive dans le dossier
  racine.
- `wp-config.php` généré avec :
  - **8 clés de sécurité** aléatoires ;
  - base et utilisateur MariaDB liés automatiquement (base `nom_du_site` créée
    si besoin, secret 0600 dans `/etc/hostdeck/secrets/<base>.txt`) ;
  - **préfixe de table aléatoire** `wp_xxxxxx_` ;
  - `WP_DEBUG` désactivé.
- Permissions : fichiers **0644**, dossiers **0755**, propriétaire
  `apache:apache` (avertissement si le compte est absent).
- Tables et compte `admin` créés silencieusement par PHP CLI avec un script
  temporaire 0600 supprimé aussitôt.
- **Mot de passe admin** affiché **une seule fois** avec le lien d'administration
  et le lien du site, enregistré en 0600 dans
  `/etc/hostdeck/secrets/wp-<site>.txt`, jamais journalisé.
- Site en **HTTPS avec redirection** si le certificat existe (ou auto-signé pour
  un nouveau site), via `sites.apply`.

## h5ai

- Dernière version via l'API GitHub (`tag_name` et archive zip, repli 0.30.0).
- Téléchargement `curl` sans shell, vérification zip (intégrité, chemins `..`
  et absolus refusés, présence de `_h5ai/public/index.php`).
- Extraction dans un sous-dossier du site (`files` par défaut) avec `index.php`
  de lancement.
- Configuration minimale : mode d'affichage (`details`, `grid`, `icons`) dans
  `_h5ai/private/conf/options.json` (commentaires JSON5 retirés) et titre de page.
- **Lecture seule par défaut** (fichiers 0444, dossiers 0555), sauf si
  l'écriture est autorisée (0644/0755). Propriétaire `apache`.

## Dossier cible et sauvegarde

Un dossier cible non vide est refusé sauf confirmation explicite
(`allow_overwrite`). Son contenu est alors sauvegardé dans
`/etc/hostdeck/backups/apps-<horodatage>/content` (manifeste JSON, purge à 10
sauvegardes). En cas d'échec (téléchargement, archive, écriture), le dossier est
remis dans son état précédent et la base créée est supprimée.

## Actions de l'assistant

`apps.list` (lecture), `apps.install_wordpress`, `apps.install_h5ai`.

## Vérifier à la main

```bash
ls -l /srv/www/hostdeck/<site>/
ls -l /etc/hostdeck/secrets/wp-<site>.txt
```
