# Conteneurs Podman

<img src="../data/icons/services/podman.svg" width="36"> <img src="../data/icons/services/docker.svg" width="36">

Page **Conteneurs** : installer Podman, gérer conteneurs et images, créer un
conteneur guidé et l'exposer derrière un site.

## Podman et mode rootless

- État affiché : version `podman --version` ou « non installé ».
- **Installer Podman** : `dnf install -y podman slirp4netns fuse-overlayfs`
  (`podman-docker` en option), puis vérification de `podman --version`.
- **Rootless par défaut** : commandes lancées via `runuser -u <propriétaire> -- podman …`
  quand l'assistant est root.
- **Bascule rootful** uniquement sur demande explicite, avec l'avertissement
  clair « les conteneurs tourneront avec les droits root ». Préférence dans
  `/etc/hostdeck/containers/config.json` (marqueur `hostdeck-containers`).

## Conteneurs et images

- **Conteneurs** : nom, image, état, ports publiés, date de création, taille,
  estimation de mémoire. Actions : **Démarrer**, **Arrêter**, **Redémarrer**,
  **Supprimer** (confirmation obligatoire), **Journaux**
  (`podman logs --tail 200`, fenêtre avec bouton **Copier**).
- **Images** : nom, étiquette, taille, date de création ; suppression refusée si
  un conteneur l'utilise (message avec le nom du conteneur).

## Création guidée

- image : saisie libre ou recherche dans un registre (`podman search`) ;
- nom validé `^[a-zA-Z0-9][a-zA-Z0-9_.-]*$`, 63 caractères au plus ;
- ports `hôte:conteneur` validés (1 à 65535, pas de doublon d'hôte) ;
- variables d'environnement `CLE=valeur` (clés en majuscules, valeurs masquées
  dans l'aperçu et jamais journalisées ; seuls les noms sont inscrits) ;
- volumes limités à `/srv/` et `/var/lib/hostdeck/`
  (`chemin_hôte:chemin_conteneur[:ro]`) ;
- politique `--restart=unless-stopped` ;
- **aperçu de la commande équivalente** avant validation, puis commande
  affichée dans le rapport (secrets masqués par `***`).

## Téléchargement et mémoire

- `podman pull` avec **progression** affichée (couches copiées, manifeste).
- Estimation mémoire : 256 Mo par conteneur en cours d'exécution, 64 Mo sinon ;
  avertissement si la somme dépasse la RAM disponible (`/proc/meminfo`).

## Exposer via un site

Bouton **Exposer via un site** sur un conteneur avec port publié : choix du
site, puis éditeur d'emplacements proxy **prérempli** avec
`/nom-du-conteneur` → `http://127.0.0.1:<port>` et WebSocket activé, appliqué
par `proxy.save` (sauvegarde, test, rechargement, annulation).

## Actions de l'assistant

`containers.list`, `containers.install`, `containers.set_mode`,
`containers.search`, `containers.pull`, `containers.create`,
`containers.action`, `containers.logs`, `containers.remove_image`.

## Vérifier à la main

```bash
podman --version
podman ps -a --size
podman images
```
