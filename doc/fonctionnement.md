# Comment fonctionne HostDeck

## Vue d'ensemble

HostDeck est une application de bureau GTK4 + libadwaita écrite en Python
(PyGObject). Elle sert d'interface à des outils Fedora standards : `dnf`,
`systemctl`, `firewall-cmd`, `httpd`, `nginx`, `php-fpm`, `mariadb`, `certbot`,
`podman`, `vsftpd`, `sshd`, `postfix`, `dovecot`, `opendkim`.

L'application **ne tourne jamais en root**. Elle affiche l'état, prépare les
modifications et demande l'exécution à un assistant privilégié.

## Deux processus

1. **L'application** (`bin/hostdeck` ou `hostdeck`) : interface, lecture de
   l'état, préférences, journal utilisateur.
2. **L'assistant** (`/usr/libexec/hostdeck/hostdeck-helper`) : seul processus
   root, lancé par `pkexec` avec la politique polkit
   `org.nexgen999.HostDeck.policy`.

L'assistant n'accepte qu'une **liste fermée d'actions** (`hostdeck/helper/actions.py`).
Chaque action valide ses paramètres par des expressions strictes et appelle les
outils système avec des listes d'arguments, **jamais via un shell**.

## Cycle d'une modification

1. **Aperçu** : la commande ou le fichier de configuration est montré avant
   validation.
2. **Confirmation** : rien n'est écrit sans accord.
3. **Sauvegarde** : l'état existant est copié dans `/etc/hostdeck/backups/`
   (10 sauvegardes conservées par type).
4. **Écriture atomique** : fichier temporaire puis renommage.
5. **Test** : `httpd -t`, `nginx -t`, `php-fpm -t`, `sshd -t`, `postfix check`,
   `doveconf -n` selon le service.
6. **Rechargement** : `systemctl reload` ou `restart`.
7. **Annulation** : si un test ou le rechargement échoue, l'état précédent est
   restauré avec ses modes.
8. **Journal** : l'action est inscrite dans le journal, secrets masqués.

## Où sont les fichiers

| Chemin | Contenu |
|---|---|
| `/etc/hostdeck/` | Configuration gérée par HostDeck |
| `/etc/hostdeck/backups/` | Sauvegardes avant modification |
| `/etc/hostdeck/secrets/` | Mots de passe générés, en 0600 |
| `/srv/www/hostdeck/<nom>` | Dossier racine par défaut des sites |
| `/var/backups/hostdeck/` | Dumps MariaDB |
| `/var/log/hostdeck/commands.jsonl` | Journal des actions root (0640) |
| `~/.local/state/hostdeck/` | Journal utilisateur, exports |
| `~/.config/hostdeck/` | Préférences utilisateur |
| `~/PS5-Fedora_Web-Server-Manager/REVISION` | Révision installée par la mise à jour automatique |

## Secrets

- Les mots de passe sont **générés** par HostDeck (alphanumériques), écrits en
  0600 dans `/etc/hostdeck/secrets/` et affichés **une seule fois** dans une
  fenêtre avec un bouton **Copier**.
- Ils ne sont **jamais** inscrits dans le journal ni dans la ligne de commande
  (`chpasswd` et `curl -K -` lisent l'entrée standard).
- Le journal remplace les champs sensibles par `***` avant écriture.

## Traductions

Le français est la langue source, l'anglais est dans `po/en.po`, le français
est recopié dans `po/fr.po` pour relecture. Les `.po` sont lus directement par
l'application (`hostdeck/po.py`), sans fichier `.mo` obligatoire. Un test
vérifie que chaque chaîne `_("…")` existe dans les deux fichiers.

## Mode démo

`hostdeck --demo` (ou `python3 -m hostdeck --demo`) utilise des données
d'exemple et n'exécute aucune commande réelle.
