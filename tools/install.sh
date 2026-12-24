#!/bin/bash
# Installe les dépendances de HostDeck sur Fedora, rétablit les modes des
# scripts, compile les traductions si msgfmt est présent, puis lance l'application.
#
# Usage : tools/install.sh [options de hostdeck…]
#   --no-launch    prépare seulement (ne lance pas l'application)
#   --no-dnf       n'appelle pas dnf (dépendances déjà installées)
#   --install-system  installe aussi l'application dans /usr (via meson/ninja, sudo)
set -u
cd "$(dirname "$0")/.." || exit 1

lancer=1
faire_dnf=1
systeme=0
for arg in "$@"; do
  case "$arg" in
    --no-launch) lancer=0 ;;
    --no-dnf) faire_dnf=0 ;;
    --install-system) systeme=1 ;;
  esac
done

# -- 1. Fedora ? -------------------------------------------------------------
if [ ! -r /etc/os-release ]; then
  echo "Impossible de lire /etc/os-release : système non reconnu." >&2
  exit 1
fi
# shellcheck disable=SC1091
. /etc/os-release
if [ "${ID:-}" != "fedora" ]; then
  echo "HostDeck cible Fedora (système détecté : ${PRETTY_NAME:-inconnu})." >&2
  echo "Sur une autre distribution, installe à la main : python3-gobject, gtk4, libadwaita, polkit." >&2
  exit 1
fi
echo "Système détecté : ${PRETTY_NAME:-Fedora}"

# -- 2. Dépendances dnf ------------------------------------------------------
dependances=(python3-gobject gtk4 libadwaita polkit)
if [ "$faire_dnf" -eq 1 ]; then
  if ! command -v dnf >/dev/null 2>&1; then
    echo "dnf est introuvable : installe manuellement ${dependances[*]}." >&2
    exit 1
  fi
  if [ "$(id -u)" -eq 0 ]; then
    sudo_cmd=()
  elif command -v sudo >/dev/null 2>&1; then
    sudo_cmd=(sudo)
  else
    echo "Les droits root sont nécessaires pour dnf (sudo absent)." >&2
    exit 1
  fi
  echo "Installation des dépendances : ${dependances[*]}"
  if ! "${sudo_cmd[@]}" dnf install -y "${dependances[@]}"; then
    echo "L'installation des dépendances a échoué." >&2
    exit 1
  fi
else
  echo "Étape dnf ignorée (--no-dnf)."
fi

# -- 3. Modes 755 des scripts ------------------------------------------------
chmod 755 bin/hostdeck bin/hostdeck-helper \
  tools/compile_mo.py tools/screenshots.sh tools/install.sh tools/uninstall.sh 2>/dev/null \
  || echo "avertissement : certains scripts n'ont pas pu être rendus exécutables." >&2
echo "Modes des scripts vérifiés (0755)."

# -- 4. Traductions ----------------------------------------------------------
if command -v msgfmt >/dev/null 2>&1; then
  for po in po/*.po; do
    [ -f "$po" ] || continue
    langue="$(basename "$po" .po)"
    dossier="hostdeck/locale/$langue/LC_MESSAGES"
    mkdir -p "$dossier"
    if msgfmt -c -o "$dossier/hostdeck.mo" "$po"; then
      echo "Traduction compilée : $po -> $dossier/hostdeck.mo"
    else
      echo "avertissement : msgfmt a refusé $po (l'application lit de toute façon po/$langue.po)." >&2
    fi
  done
else
  echo "msgfmt est absent : traductions non compilées (l'application lit directement po/*.po)."
fi

# -- 5. Installation système facultative -------------------------------------
if [ "$systeme" -eq 1 ]; then
  if ! command -v meson >/dev/null 2>&1 || ! command -v ninja >/dev/null 2>&1; then
    echo "meson et ninja sont requis pour --install-system (sudo dnf install meson ninja-build)." >&2
    exit 1
  fi
  sudo_cmd=()
  [ "$(id -u)" -ne 0 ] && sudo_cmd=(sudo)
  "${sudo_cmd[@]}" meson setup builddir --prefix=/usr --reconfigure >/dev/null \
    && "${sudo_cmd[@]}" ninja -C builddir \
    && "${sudo_cmd[@]}" meson install -C builddir \
    || { echo "Installation système échouée." >&2; exit 1; }
  echo "HostDeck est installé dans /usr (commande : hostdeck)."
fi

# -- 6. Lancement ------------------------------------------------------------
if [ "$lancer" -eq 0 ]; then
  echo "Prêt. Lance l'application avec : ./bin/hostdeck"
  exit 0
fi

args=()
for arg in "$@"; do
  case "$arg" in
    --no-launch|--no-dnf|--install-system) ;;
    *) args+=("$arg") ;;
  esac
done
if ! python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); from gi.repository import Adw, Gtk" 2>/dev/null; then
  echo "GTK4/libadwaita reste introuvable : relance l'application sur une session graphique Fedora." >&2
  exit 1
fi
echo "Lancement de HostDeck…"
exec ./bin/hostdeck "${args[@]}"
