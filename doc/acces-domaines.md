# Accès et domaines — DDNS, certificats, reverse proxy

<img src="../data/icons/services/lets-encrypt.svg" width="36">

Page **Accès et domaines** : DDNS, certificats Let's Encrypt et emplacements
reverse proxy par site.

## DDNS

Deux fournisseurs :

- **changeip.com** : identifiant, mot de passe, nom d'hôte, interface réseau
  (ou détection automatique) ;
- **URL personnalisée** : modèle d'appel avec `{hostname}`, `{ip}`, `{username}`,
  `{password}`, et URL de vérification facultative.

Le mot de passe est écrit en **0600** dans `/etc/hostdeck/secrets/ddns.txt`. Il
n'apparaît ni dans l'interface, ni dans le journal, ni dans la ligne de commande
(`curl -K -` lit la requête et les identifiants sur l'entrée standard).

Boutons :

- **Tester l'enregistrement** : lit l'IP publiée chez le fournisseur
  (`https://ip.changeip.com/` pour changeip.com) et la compare à l'IP locale
  (`ip -4`) → « à jour » ou « à corriger » ;
- **Mettre à jour maintenant** : envoie la requête et interprète les réponses
  `good`, `nochg`, `badauth`, `nohost`, `911`, `dnserr` ;
- **Activer / Désactiver le service** : unités `hostdeck-ddns.service`
  (`Type=oneshot`, `ExecStart=/usr/libexec/hostdeck/hostdeck-helper ddns.update`)
  et `hostdeck-ddns.timer` (`OnUnitActiveSec=5min`, `Persistent=true`).

Configuration : `/etc/hostdeck/ddns/config.json`.

## Certificats Let's Encrypt

- **Installer certbot** : `certbot`, `python3-certbot-nginx`,
  `python3-certbot-apache` ; minuteur `certbot-renew.timer` activé et vérifié.
- **Obtenir un certificat** par site en mode `--webroot` : le dossier
  `.well-known/acme-challenge` du site est créé et servi sur le port 80, puis
  `certbot certonly --webroot --cert-name hostdeck-<nom> -d <domaines>`.
  Le `fullchain` et la clé sont copiés dans `/etc/pki/tls/` (clé 0600) et
  l'hôte virtuel est réécrit en HTTPS par le cycle `sites.apply`.
- **Expiration** : lue avec `openssl x509 -enddate -noout`, badge « À renouveler »
  à 30 jours ou moins. Bouton **Renouveler** : `certbot renew --non-interactive`,
  recopie des certificats et rechargement des serveurs actifs.
- **Messages clairs** avant l'appel : DNS/DNSSEC non résolu, port 80
  bloqué/inactif. Les échecs certbot (timeout HTTP-01, NXDOMAIN, SERVFAIL,
  DNSSEC) sont classés de la même façon.

## Reverse proxy

Depuis **Sites**, bouton **Gérer les emplacements proxy** :

- exemple : `/api` → `http://127.0.0.1:8080` ;
- cible validée : `http`/`https`, hôte, port 1 à 65535, chemin sans `..`, sans
  identifiants ;
- option **WebSocket** ;
- **aperçu du fichier de configuration complet** avant validation.

Blocs générés :

- **Apache** : `ProxyPreserveHost On`, `ProxyPass` / `ProxyPassReverse` (avec
  `upgrade=websocket`), `RequestHeader` `X-Forwarded-For`, `X-Forwarded-Proto`,
  `Upgrade`, `Connection` ;
- **nginx** : `location /api`, `proxy_pass`, `proxy_http_version 1.1`, `Host`,
  `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`, `Upgrade`,
  `Connection "upgrade"`.

Action `proxy.save` : sauvegarde → écriture → test → rechargement → annulation.

## Actions de l'assistant

`ddns.list`, `ddns.save`, `ddns.check`, `ddns.update`, `ddns.enable`,
`ddns.disable`, `cert.list`, `cert.install`, `cert.issue`, `cert.renew`,
`proxy.save`.
