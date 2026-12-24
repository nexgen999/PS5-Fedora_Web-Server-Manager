# Installation, mise à jour et désinstallation

## Installation en une ligne

Sur Fedora, avec `git` et `sudo` :

```bash
git clone https://github.com/nexgen999/PS5-Fedora_Web-Server-Manager.git ~/PS5-Fedora_Web-Server-Manager && cd ~/PS5-Fedora_Web-Server-Manager && bash tools/install.sh
```

`bash tools/install.sh` est volontaire : les fichiers poussés sur GitHub ne
conservent pas toujours le droit d'exécution. Le script rend ensuite tous les
scripts exécutables (0755).

Ce que fait `tools/install.sh` :

1. Vérifie que le système est Fedora (`/etc/os-release`).
2. Installe avec `dnf` : `python3-gobject`, `gtk4`, `libadwaita`, `polkit`.
3. Rend exécutables `bin/hostdeck`, `bin/hostdeck-helper`,
   `bin/hostdeck-uninstall`, `tools/*.sh`, `tools/compile_mo.py`.
4. Crée l'entrée de menu **HostDeck** avec l'icône (Synology Webstation), et un
   raccourci sur le Bureau si le dossier `~/Desktop` existe.
5. Compile les traductions avec `msgfmt` s'il est présent (sinon HostDeck lit
   directement les fichiers `po/*.po`).
6. Lance l'application.

Options :

| Option | Effet |
|---|---|
| `--no-launch` | Prépare seulement, ne lance pas l'application |
| `--no-dnf` | Ne pas appeler `dnf` (dépendances déjà installées) |
| `--install-system` | Installe aussi dans `/usr` (meson + ninja + sudo), requis pour l'assistant polkit |

## Icône, menu et raccourci

- **Menu Applications** : entrée « HostDeck » avec l'icône du projet.
- **Bureau** : fichier `org.nexgen999.HostDeck.desktop` sur le Bureau.
- **Désinstaller** : clic droit sur l'icône → **Désinstaller HostDeck**. Cela
  lance `bin/hostdeck-uninstall`, qui appelle `tools/uninstall.sh` pour un dépôt
  ou `pkexec dnf remove -y hostdeck` pour un paquet RPM.
- **Lancer à la main** : `~/PS5-Fedora_Web-Server-Manager/bin/hostdeck`
  (ou `hostdeck` si installé dans `/usr`).

## Installation système (meson)

```bash
meson setup builddir --prefix=/usr
ninja -C builddir
sudo meson install -C builddir
```

Le préfixe `/usr` est obligatoire : la politique polkit autorise l'assistant à
l'emplacement `/usr/libexec/hostdeck/hostdeck-helper`. L'application ne tourne
jamais en root ; les actions système passent par l'assistant (`pkexec`).

## Paquet RPM

```bash
sudo dnf install rpm-build rpmdevtools
rpmdev-setuptree
git archive --prefix=hostdeck-0.1.0/ -o ~/rpmbuild/SOURCES/hostdeck-0.1.0.tar.gz HEAD
rpmbuild -ba rpm/hostdeck.spec
sudo dnf install ~/rpmbuild/RPMS/noarch/hostdeck-0.1.0-1*.noarch.rpm
```

Le paquet est `noarch`. Il installe `/usr/bin/hostdeck`,
`/usr/bin/hostdeck-uninstall`, l'assistant, les modules Python, la politique
polkit, les traductions, les icônes, l'entrée de bureau et le journal des
modifications.

## Mise à jour automatique depuis GitHub

Au lancement, avant l'interface, `hostdeck/updater.py` :

1. lit la révision locale : fichier `REVISION` s'il existe, sinon
   `git rev-parse HEAD` dans le dossier du projet ;
2. demande à GitHub la dernière révision de `main`
   (`https://api.github.com/repos/nexgen999/PS5-Fedora_Web-Server-Manager/commits/main`) ;
3. si les révisions diffèrent, télécharge l'archive de `main`
   (`https://codeload.github.com/nexgen999/PS5-Fedora_Web-Server-Manager/tar.gz/refs/heads/main`),
   vérifie que l'archive ne contient ni chemin `..`, ni lien symbolique, ni
   dossier hors du projet ;
4. copie les fichiers sur l'installation, remet les modes exécutables sur
   `bin/*` et `tools/*.sh`, écrit la nouvelle révision dans `REVISION` ;
5. **relance HostDeck automatiquement** avec les mêmes arguments
   (`os.execv`), sans action de l'utilisateur.

Comportements sûrs :

- **Hors ligne** ou erreur réseau : aucune erreur affichée, l'application
  démarre normalement.
- **Installation non modifiable** (`/usr` d'un paquet RPM ou meson) : la mise à
  jour est ignorée ; utilise `sudo dnf update` ou `git pull`.
- **Pas de boucle** : la variable d'environnement `HOSTDECK_JUST_UPDATED=1` est
  posée avant la relance pour ne pas revérifier immédiatement.
- **Option `--no-update`** : `hostdeck --no-update` (ou
  `bin/hostdeck --no-update`) désactive le contrôle pour cette session.

Première mise à jour : un clone créé avant l'étape 12 n'a pas `updater.py`.
Fais une fois `git pull` dans le dossier (ou relance la commande d'installation),
ensuite la mise à jour est automatique.

## Désinstallation

Depuis le dossier du projet :

```bash
bash tools/uninstall.sh --yes            # retire paquet/installation, icône, raccourci, caches
bash tools/uninstall.sh --yes --purge    # retire aussi /etc/hostdeck et /var/log/hostdeck
```

Puis supprime le dossier :

```bash
rm -rf ~/PS5-Fedora_Web-Server-Manager
```

Commandes en une ligne (désinstaller l'ancienne version puis réinstaller) :

```bash
bash ~/PS5-Fedora_Web-Server-Manager/tools/uninstall.sh --yes --purge && rm -rf ~/PS5-Fedora_Web-Server-Manager
git clone https://github.com/nexgen999/PS5-Fedora_Web-Server-Manager.git ~/PS5-Fedora_Web-Server-Manager && cd ~/PS5-Fedora_Web-Server-Manager && bash tools/install.sh
```

Les fichiers des sites (`/srv/www`), les bases et les services installés ne sont
jamais supprimés par la désinstallation.

## Lancer depuis les sources

```bash
python3 -m hostdeck                # ouvre l'application
python3 -m hostdeck --demo         # données d'exemple, aucune commande réelle
python3 -m hostdeck --lang en      # force l'anglais pour la session
python3 -m hostdeck --no-update    # pas de contrôle de mise à jour
python3 -m hostdeck --help
```

Options de test : `--page <id>`, `--width <px>`, `--height <px>`,
`--screenshot <fichier.png>`.
