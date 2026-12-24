project(
  'hostdeck',
  version: '0.1.0',
  license: 'MIT',
  meson_version: '>=0.63.0',
  default_options: ['buildtype=release'],
)

python = import('python').find_installation(pure: true)
pythondir = python.get_install_dir()
datadir = get_option('datadir')
bindir = get_option('bindir')
libexecdir = get_option('libexecdir')

# Code Python (les traductions .po sont installées séparément ci-dessous).
install_subdir(
  'hostdeck',
  install_dir: pythondir,
  exclude_directories: ['__pycache__'],
)

# Lanceurs
install_data(
  'bin/hostdeck',
  install_dir: bindir,
  install_mode: 'rwxr-xr-x',
)
install_data(
  'bin/hostdeck-uninstall',
  install_dir: bindir,
  install_mode: 'rwxr-xr-x',
)
install_data(
  'bin/hostdeck-helper',
  install_dir: libexecdir / 'hostdeck',
  install_mode: 'rwxr-xr-x',
)
install_data(
  'tools/uninstall.sh',
  install_dir: datadir / 'hostdeck',
  install_mode: 'rwxr-xr-x',
)

# Données de l'application
install_data('data/org.nexgen999.HostDeck.png', install_dir: datadir / 'icons/hicolor/256x256/apps')
install_subdir('data/icons', install_dir: datadir / 'hostdeck')
install_data('CHANGELOG.md', install_dir: datadir / 'hostdeck')
install_data('data/org.nexgen999.HostDeck.desktop', install_dir: datadir / 'applications')
install_data('data/org.nexgen999.HostDeck.appdata.xml', install_dir: datadir / 'metainfo')
install_data('data/org.nexgen999.HostDeck.policy', install_dir: datadir / 'polkit-1/actions')
install_data('data/style.css', install_dir: datadir / 'hostdeck')

# Traductions (texte .po lu directement par l'application).
install_data('po/fr.po', 'po/en.po', install_dir: datadir / 'hostdeck' / 'po')
