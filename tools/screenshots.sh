#!/bin/bash
# Régénère les captures de test dans captures/ (nécessite GTK4 et libadwaita).
# Usage : tools/screenshots.sh
#
# Le script couvre les 12 pages de HostDeck. Sans GTK4/PyGObject, il affiche
# un message clair, la liste des captures attendues, puis s'arrête sans erreur
# de shell (code de sortie 2).
set -u
cd "$(dirname "$0")/.." || exit 1

attendu=(
  "01-tableau-de-bord-reel.png"
  "02-tableau-de-bord-demo.png"
  "03-journal-demo.png"
  "04-reglages.png"
  "05-dashboard-en.png"
  "06-serveur-web-demo.png"
  "07-sites-demo.png"
  "08-php-demo.png"
  "09-bases-de-donnees-demo.png"
  "10-acces-domaines-demo.png"
  "11-applications-demo.png"
  "12-conteneurs-demo.png"
  "13-ftp-demo.png"
  "14-messagerie-demo.png"
  "15-journal-final-en.png"
  "16-a-propos.png"
  "17-site-formulaire.png"
)

liste_attendue() {
  echo "Captures attendues dans captures/ :"
  printf '  - captures/%s\n' "${attendu[@]}"
}

if ! python3 - <<'PY' 2>/dev/null
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
assert Gtk.get_major_version() >= 4
PY
then
  echo "GTK4/libadwaita (PyGObject) est absent de cet environnement." >&2
  echo "Installe-le sur Fedora : sudo dnf install python3-gobject gtk4 libadwaita" >&2
  echo "Les captures n'ont pas pu être générées." >&2
  liste_attendue
  exit 2
fi

mkdir -p captures
echecs=0
capture() {
  local fichier="$1"
  shift
  if ! python3 -m hostdeck "$@" --screenshot "captures/$fichier"; then
    echo "échec de la capture : $fichier" >&2
    echecs=$((echecs + 1))
  fi
}

# Les 12 pages
capture "01-tableau-de-bord-reel.png" --page dashboard
capture "02-tableau-de-bord-demo.png" --demo --page dashboard
capture "09-bases-de-donnees-demo.png" --demo --page databases --width 1160 --height 980
capture "06-serveur-web-demo.png" --demo --page server --width 1160 --height 980
capture "07-sites-demo.png" --demo --page sites --width 1160 --height 980
capture "08-php-demo.png" --demo --page php --width 1160 --height 980
capture "10-acces-domaines-demo.png" --demo --page access --width 1160 --height 980
capture "11-applications-demo.png" --demo --page webapps --width 1160 --height 980
capture "12-conteneurs-demo.png" --demo --page containers --width 1160 --height 980
capture "13-ftp-demo.png" --demo --page ftp --width 1160 --height 980
capture "14-messagerie-demo.png" --demo --page mail --width 1160 --height 980
capture "03-journal-demo.png" --demo --page journal --width 1160 --height 900
capture "04-reglages.png" --demo --page settings --width 1160 --height 900

# Variantes anglais et dialogue
capture "05-dashboard-en.png" --demo --lang en --page dashboard
capture "15-journal-final-en.png" --demo --lang en --page journal --width 1160 --height 900
capture "16-a-propos.png" --demo --page settings --width 1160 --height 900
capture "17-site-formulaire.png" --demo --page sites --dialog new-site --width 1160 --height 980

echo
liste_attendue
manquantes=0
for nom in "${attendu[@]}"; do
  if [ ! -s "captures/$nom" ]; then
    echo "manquante : captures/$nom" >&2
    manquantes=$((manquantes + 1))
  fi
done

if [ "$echecs" -gt 0 ] || [ "$manquantes" -gt 0 ]; then
  echo "Terminé avec $echecs échec(s) et $manquantes capture(s) manquante(s)." >&2
  exit 1
fi
echo "Toutes les captures sont présentes dans captures/."
