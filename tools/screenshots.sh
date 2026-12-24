#!/bin/bash
# Régénère les captures de test dans captures/ (nécessite un affichage GTK4).
# Usage : tools/screenshots.sh
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p captures
run() {
  python3 -m hostdeck "$@" || echo "échec de la capture : $*" >&2
}
run --page dashboard --screenshot captures/01-tableau-de-bord-reel.png
run --demo --page dashboard --screenshot captures/02-tableau-de-bord-demo.png
run --demo --page journal --screenshot captures/03-journal-demo.png
run --demo --page settings --screenshot captures/04-reglages.png
run --demo --page sites --screenshot captures/05-sites-en-preparation.png
run --demo --lang en --page dashboard --screenshot captures/06-dashboard-en.png
run --demo --page server --width 1160 --height 980 --screenshot captures/07-serveur-web-demo.png
run --page server --width 1160 --height 900 --screenshot captures/08-serveur-web-reel.png
run --demo --lang en --page server --width 1160 --height 980 --screenshot captures/09-serveur-web-demo-en.png
ls -la captures/
