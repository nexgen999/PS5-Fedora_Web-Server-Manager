# Serveur web — Apache et nginx

<img src="../data/icons/services/apache.svg" width="36"> <img src="../data/icons/services/nginx.svg" width="36">

Page **Serveur web** : installer, piloter, tester et basculer entre Apache
(`httpd` avec `mod_ssl`) et nginx.

## Ce que fait la page

- **Installer Apache ou nginx** : aperçu de la commande `dnf install -y …` avant
  confirmation. Si aucun autre serveur n'est actif, le serveur installé est
  activé et démarré ; sinon il reste seulement installé.
- **Démarrer, arrêter, redémarrer** : confirmation avant chaque action
  (`systemctl start|stop|restart`).
- **Tester la configuration** : `httpd -t` ou `nginx -t`, sortie complète
  affichée (ligne fautive en rouge).
- **Basculer d'un serveur à l'autre** :
  1. test de la configuration du serveur cible ;
  2. sauvegarde dans `/etc/hostdeck/backups/webserver-…` ;
  3. arrêt et désactivation de l'ancien serveur ;
  4. activation et démarrage du nouveau ;
  5. **retour automatique** à l'ancien serveur si le démarrage échoue.
  La bascule ne convertit pas les sites existants : chaque site a son serveur
  cible, modifiable dans la page Sites.
- **Pare-feu** : état des services `http` et `https`, ouverture avec
  `firewall-cmd --permanent --add-service=http --add-service=https` puis
  `firewall-cmd --reload`. Ports 80 et 443 ouverts.
- **Sauvegardes** : les 10 dernières sauvegardes de configuration.

## Fichiers et unités

| Élément | Apache | nginx |
|---|---|---|
| Paquets | `httpd`, `mod_ssl` | `nginx` |
| Unité | `httpd.service` | `nginx.service` |
| Test | `httpd -t` | `nginx -t` |
| Config générale | `/etc/httpd/conf/httpd.conf` | `/etc/nginx/nginx.conf` |
| Hôtes virtuels HostDeck | `/etc/httpd/conf.d/hostdeck-<nom>.conf` | `/etc/nginx/conf.d/hostdeck-<nom>.conf` |

## Actions de l'assistant

- `webserver.test` : tester la configuration.
- `webserver.install` : installer les paquets et activer si aucun serveur n'est actif.
- `webserver.switch` : bascule avec sauvegarde, test, annulation si échec.
- `firewall.open_web` : ouvrir `http` et `https`.
- `systemd.control` : démarrer, arrêter, redémarrer, recharger une unité de la
  liste blanche.

## Vérifier à la main

```bash
systemctl status httpd nginx
sudo httpd -t && sudo nginx -t
sudo firewall-cmd --list-services
curl -I http://localhost
```

En cas de doute sur le port 80, voir [depannage.md](depannage.md).
