# Suivi d'avancement — HostDeck

Fichier de travail pour suivre l'état réel du projet. À mettre à jour à chaque
étape ou correction : cocher ce qui est fait et vérifié, noter ce qui reste à
tester sur une vraie Fedora.

## Résumé

- **Projet** : HostDeck, application GTK4/libadwaita pour installer et gérer un
  serveur web Fedora sans ligne de commande.
- **Dépôt** : `nexgen999/PS5-Fedora_Web-Server-Manager` (branche `main`).
- **Version** : 0.1.0. Licence MIT.
- **État** : étapes 0 à 12 livrées (code, tests unitaires, documentation).
- **Tests** : `python3 -m unittest discover -s tests` (suite complète dans
  l'espace de développement, sans GTK4, ni rpmbuild, ni msgfmt).
- **Limite de l'espace de développement** : pas de GTK4, pas de systemd/polkit,
  pas de `rpmbuild`. L'interface et les paquets ne sont pas testés ici.

## Étapes livrées

- [x] Étape 0 — squelette de l'application
- [x] Étape 1 — moteur, assistant polkit, journal, réglages
- [x] Étape 2 — serveur web (Apache/nginx)
- [x] Étape 3 — sites, hôtes virtuels, PHP 8.5
- [x] Étape 4 — PHP multi-versions (Remi)
- [x] Étape 5 — MariaDB
- [x] Étape 6 — DDNS, certificats, reverse proxy
- [x] Étape 7 — WordPress et h5ai
- [x] Étape 8 — conteneurs Podman
- [x] Étape 9 — FTP et SFTP
- [x] Étape 10 — messagerie
- [x] Étape 11 — finitions et paquet RPM
- [x] Étape 12 — icône Synology Webstation, icônes de services, menu
      Désinstaller, mise à jour automatique, documentation, journal des
      modifications dans l'application

## À vérifier sur une vraie Fedora

- [ ] Lancement réel sous Wayland et X11 avec GTK4/libadwaita installés
- [ ] Icône Synology Webstation visible dans le menu Applications et sur le bureau
- [ ] Icônes de services visibles dans la barre latérale
- [ ] Clic droit sur l'icône → « Désinstaller HostDeck »
- [ ] Mise à jour automatique réelle depuis GitHub (révision distante plus
      récente → téléchargement → relance sans action)
- [ ] Menu principal → Journal des modifications
- [ ] `pkexec /usr/libexec/hostdeck/hostdeck-helper` avec la politique polkit
- [ ] `tools/install.sh` et `tools/uninstall.sh` sur une Fedora vierge
- [ ] `rpmbuild -ba rpm/hostdeck.spec` puis installation/désinstallation par `dnf`
- [ ] Captures d'écran avec `tools/screenshots.sh`

## Notes de suivi

| Date | Étape | Note |
|---|---|---|
| 2026-12-24 | 11 | RPM non construit ici (`rpmbuild` absent) |
| 2026-12-24 | 12 | Interface non lancée ici (GTK4 absent) ; relance d'auto-mise à jour vérifiée par tests simulés |

## Comment mettre à jour ce fichier

1. Cocher la ligne concernée dès que le point est vérifié sur la machine cible.
2. Ajouter une ligne dans « Notes de suivi » pour toute décision ou limite.
3. Garder le résumé à jour (version, état, nombre de tests).
