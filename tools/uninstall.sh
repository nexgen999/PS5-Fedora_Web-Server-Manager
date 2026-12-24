#!/bin/bash
# Désinstalle HostDeck proprement.
#
# Usage : tools/uninstall.sh [--yes] [--purge]
#   --yes    ne pose pas de question
#   --purge  supprime aussi les données /etc/hostdeck, /var/log/hostdeck et
#            les préférences utilisateur (~/.config/hostdeck, ~/.local/state/hostdeck)
#            ainsi que les .mo compilés du dépôt.
#
# Sans --purge, seuls le paquet/installation système et les caches sont retirés.
# Les sites, bases et sauvegardes des services ne sont jamais touchés.
set -u
cd "$(dirname "$0")/.." || exit 1

reponse=0
purge=0
for arg in "$@"; do
  case "$arg" in
    --yes) reponse=1 ;;
    --purge) purge=1 ;;
  esac
done

if [ "$reponse" -eq 0 ]; then
  printf "Désinstaller HostDeck ? [o/N] "
  read -r answer
  case "$answer" in
    o|O|oui|Oui|y|Y|yes) ;;
    *) echo "Annulé."; exit 0 ;;
  esac
fi

sudo_cmd=()
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
  sudo_cmd=(sudo)
fi

# -- paquet RPM --------------------------------------------------------------
if command -v rpm >/dev/null 2>&1 && rpm -q hostdeck >/dev/null 2>&1; then
  echo "Suppression du paquet hostdeck…"
  "${sudo_cmd[@]}" dnf remove -y hostdeck || echo "avertissement : dnf remove a échoué." >&2
fi

# -- installation système meson (hors RPM) -----------------------------------
systeme=(/usr/bin/hostdeck /usr/bin/hostdeck-uninstall /usr/libexec/hostdeck/hostdeck-helper)
a_retirer=()
for fichier in "${systeme[@]}"; do
  [ -e "$fichier" ] && a_retirer+=("$fichier")
done
if [ "${#a_retirer[@]}" -gt 0 ] && ! rpm -q hostdeck >/dev/null 2>&1; then
  echo "Retrait des fichiers installés dans /usr…"
  "${sudo_cmd[@]}" rm -f "${a_retirer[@]}"
  "${sudo_cmd[@]}" rm -rf /usr/share/hostdeck /usr/libexec/hostdeck
  "${sudo_cmd[@]}" rm -f /usr/share/polkit-1/actions/org.nexgen999.HostDeck.policy \
    /usr/share/applications/org.nexgen999.HostDeck.desktop \
    /usr/share/metainfo/org.nexgen999.HostDeck.appdata.xml \
    /usr/share/icons/hicolor/scalable/apps/org.nexgen999.HostDeck.svg \
    /usr/share/icons/hicolor/256x256/apps/org.nexgen999.HostDeck.png
  for site in /usr/lib/python3*/site-packages/hostdeck /usr/lib/python3/dist-packages/hostdeck /usr/local/lib/python3*/site-packages/hostdeck; do
    [ -d "$site" ] && "${sudo_cmd[@]}" rm -rf "$site"
  done
  "${sudo_cmd[@]}" update-desktop-database -q /usr/share/applications 2>/dev/null || true
  "${sudo_cmd[@]}" gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null || true
fi

# -- icône de lancement et raccourci du bureau --------------------------------
rm -f "${HOME:-/root}/.local/share/applications/org.nexgen999.HostDeck.desktop" \
  "${HOME:-/root}/.local/share/icons/hicolor/scalable/apps/org.nexgen999.HostDeck.svg" \
  "${HOME:-/root}/.local/share/icons/hicolor/256x256/apps/org.nexgen999.HostDeck.png" \
  "${XDG_DESKTOP_DIR:-${HOME:-/root}/Desktop}/org.nexgen999.HostDeck.desktop"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q "${HOME:-/root}/.local/share/applications" 2>/dev/null || true
fi

# -- fichiers de développement du dépôt --------------------------------------
echo "Nettoyage des caches du dépôt…"
rm -rf hostdeck/locale builddir
find hostdeck tools tests -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

# -- données (optionnel) -----------------------------------------------------
if [ "$purge" -eq 1 ]; then
  echo "Suppression des données HostDeck (--purge)…"
  "${sudo_cmd[@]}" rm -rf /etc/hostdeck /var/log/hostdeck
  rm -rf "${HOME:-/root}/.config/hostdeck" "${HOME:-/root}/.local/state/hostdeck"
  echo "Données supprimées. Les fichiers des sites (/srv/www) et les services restent en place."
else
  echo "Données conservées (/etc/hostdeck, /var/log/hostdeck). Utilise --purge pour les retirer."
fi

echo "HostDeck est désinstallé."
