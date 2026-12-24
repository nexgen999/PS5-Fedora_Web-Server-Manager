"""Petits utilitaires d'interface et textes traduits partagés."""

from __future__ import annotations

from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from hostdeck import i18n  # noqa: E402
from hostdeck.i18n import N_, _  # noqa: E402

ACTION_LABELS = {
    "system.info": N_("Informations système"),
    "systemd.status": N_("État des services"),
    "systemd.control": N_("Contrôle d'un service"),
    "webserver.install": N_("Installation d'un serveur web"),
    "webserver.test": N_("Test de configuration"),
    "webserver.switch": N_("Bascule de serveur web"),
    "firewall.open_web": N_("Ouverture des ports HTTP et HTTPS"),
    "backup.create": N_("Sauvegarde de configuration"),
    "sites.apply": N_("Application d'un site"),
    "sites.remove": N_("Suppression d'un site"),
    "site.test": N_("Test de configuration"),
    "php85.install": N_("Installation de PHP 8.5"),
    "selinux.fcontext": N_("Étiquetage SELinux"),
    "php.list": N_("Lecture des versions de PHP"),
    "php.install": N_("Installation de PHP à côté"),
    "php.configure": N_("Réglages PHP"),
    "php.extensions.install": N_("Installation d'extensions PHP"),
    "php.test": N_("Test de configuration PHP"),
    "db.list": N_("Lecture des bases de données"),
    "db.install": N_("Installation de MariaDB"),
    "db.start": N_("Démarrage de MariaDB"),
    "db.harden": N_("Durcissement de MariaDB"),
    "db.create": N_("Création d'une base de données"),
    "db.dump": N_("Sauvegarde d'une base de données"),
    "db.drop": N_("Suppression d'une base de données"),
    "db.link": N_("Liaison d'une base à un site"),
    "ddns.list": N_("Lecture de la configuration DDNS"),
    "ddns.save": N_("Enregistrement DDNS"),
    "ddns.check": N_("Test de l'enregistrement DDNS"),
    "ddns.update": N_("Mise à jour DDNS"),
    "ddns.enable": N_("Activation du service DDNS"),
    "ddns.disable": N_("Désactivation du service DDNS"),
    "cert.list": N_("Lecture des certificats"),
    "cert.install": N_("Installation de certbot"),
    "cert.issue": N_("Obtention d'un certificat Let's Encrypt"),
    "cert.renew": N_("Renouvellement des certificats Let's Encrypt"),
    "proxy.save": N_("Application des emplacements proxy"),
    "apps.list": N_("Lecture des applications web"),
    "apps.install_wordpress": N_("Installation de WordPress"),
    "apps.install_h5ai": N_("Installation de h5ai"),
    "containers.list": N_("Lecture des conteneurs Podman"),
    "containers.install": N_("Installation de Podman"),
    "containers.set_mode": N_("Choix du mode Podman"),
    "containers.search": N_("Recherche d'image"),
    "containers.pull": N_("Téléchargement d'image Podman"),
    "containers.create": N_("Création d'un conteneur"),
    "containers.action": N_("Action sur un conteneur"),
    "containers.logs": N_("Lecture des journaux d'un conteneur"),
    "containers.remove_image": N_("Suppression d'une image Podman"),
    "ftp.install": N_("Installation de vsftpd"),
    "ftp.configure": N_("Configuration FTP"),
    "ftp.account.create": N_("Création d'un compte FTP"),
    "sftp.account.create": N_("Création d'un compte SFTP"),
    "ftp.account.password": N_("Changement de mot de passe FTP"),
    "ftp.account.remove": N_("Suppression d'un compte FTP"),
    "mail.list": N_("Lecture de la messagerie"),
    "mail.diagnose": N_("Diagnostic de la messagerie"),
    "mail.install": N_("Installation des services de messagerie"),
    "mail.configure": N_("Configuration de la messagerie"),
    "mail.account.create": N_("Création d'un compte de messagerie"),
    "mail.account.password": N_("Changement de mot de passe messagerie"),
    "mail.account.remove": N_("Suppression d'un compte de messagerie"),
    "mail.dkim.generate": N_("Génération de la clé DKIM"),
    "mail.dns.verify": N_("Vérification DNS de la messagerie"),
}

ERROR_TITLES = {
    "pkexec_missing": N_("pkexec est introuvable"),
    "helper_missing": N_("Assistant HostDeck introuvable"),
    "authorization_cancelled": N_("Autorisation annulée"),
    "authorization_denied": N_("Autorisation refusée"),
    "systemd_unavailable": N_("systemd indisponible"),
    "not_installed": N_("Service non installé"),
    "install_failed": N_("L'installation a échoué"),
    "config_test_failed": N_("Test de configuration échoué"),
    "start_failed": N_("Le démarrage a échoué"),
    "stop_failed": N_("L'arrêt a échoué"),
    "switch_failed": N_("La bascule a échoué"),
    "backup_failed": N_("La sauvegarde a échoué"),
    "firewalld_unavailable": N_("Pare-feu indisponible"),
    "command_failed": N_("La commande a échoué"),
    "invalid_params": N_("Paramètres invalides"),
    "unknown_action": N_("Action inconnue"),
    "unit_not_allowed": N_("Unité systemd non autorisée"),
    "foreign_file": N_("Fichier non géré par HostDeck"),
    "unknown_site": N_("Site inconnu"),
    "reload_failed": N_("Le rechargement a échoué"),
    "cert_failed": N_("Certificat impossible à créer"),
    "write_failed": N_("L'écriture a échoué"),
    "repo_failed": N_("Le dépôt Remi n'a pas pu être installé"),
    "mariadb_unavailable": N_("MariaDB n'est pas installé"),
    "database_exists": N_("La base de données existe déjà"),
    "user_exists": N_("L'utilisateur de base existe déjà"),
    "unknown_database": N_("Base de données inconnue"),
    "dump_failed": N_("La sauvegarde de la base a échoué"),
    "verify_failed": N_("La vérification a échoué"),
    "not_configured": N_("DDNS n'est pas configuré"),
    "ip_failed": N_("IP locale introuvable"),
    "no_check_url": N_("Aucune URL de vérification"),
    "check_failed": N_("Le test du DDNS a échoué"),
    "network_failed": N_("La requête DDNS a échoué"),
    "auth_failed": N_("Identifiant ou mot de passe refusé"),
    "host_unknown": N_("Nom d'hôte inconnu"),
    "abuse": N_("Compte bloqué par le fournisseur"),
    "provider_error": N_("Erreur du fournisseur DDNS"),
    "cert_missing": N_("Certificat Let's Encrypt absent"),
    "certbot_missing": N_("certbot n'est pas installé"),
    "certbot_failed": N_("certbot a échoué"),
    "dns_failed": N_("Problème DNS ou DNSSEC"),
    "port80_blocked": N_("Port 80 bloqué ou inaccessible"),
    "site_disabled": N_("Le site est désactivé"),
    "renew_timer_failed": N_("Minuteur certbot-renew non activé"),
    "docroot_not_empty": N_("Le dossier cible n'est pas vide"),
    "download_failed": N_("Le téléchargement a échoué"),
    "archive_invalid": N_("L'archive téléchargée est invalide"),
    "no_active_server": N_("Aucun serveur web actif"),
    "secret_missing": N_("Fichier de secret illisible"),
    "podman_unavailable": N_("Podman n'est pas installé"),
    "pull_failed": N_("Le téléchargement de l'image a échoué"),
    "container_exists": N_("Ce nom de conteneur existe déjà"),
    "unknown_container": N_("Conteneur inconnu"),
    "unknown_image": N_("Image inconnue"),
    "image_in_use": N_("Image utilisée par un conteneur"),
    "account_exists": N_("Ce compte existe déjà"),
    "unknown_account": N_("Compte inconnu"),
    "sshd_unavailable": N_("sshd n'est pas installé"),
    "mail_not_configured": N_("Messagerie non configurée"),
    "dig_unavailable": N_("dig n'est pas installé"),
    "openssl_failed": N_("La génération de la clé DKIM a échoué"),
    "internal_error": N_("Erreur interne"),
}

ENABLED_LABELS = {
    "enabled": N_("activé"),
    "disabled": N_("désactivé"),
    "static": N_("statique"),
    "indirect": N_("indirect"),
}


def esc(text: object) -> str:
    """Échappe un texte pour les libellés Pango (Adw.ActionRow interprète le balisage)."""
    return GLib.markup_escape_text("" if text is None else str(text))


def error_title(code: str) -> str:
    """Titre traduit d'une erreur renvoyée par le moteur."""
    if code in ERROR_TITLES:
        return _(ERROR_TITLES[code])
    return _("Erreur")


def confirm_action(
    window,
    *,
    heading: str,
    body: str,
    confirm_label: str,
    on_confirm,
    destructive: bool = False,
) -> None:
    """Affiche une confirmation ; ``on_confirm`` n'est appelé que si l'utilisateur valide."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", _("Annuler"))
    dialog.add_response("confirm", confirm_label)
    dialog.set_response_appearance(
        "confirm",
        Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED,
    )
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect(
        "response",
        lambda _dialog, response: on_confirm() if response == "confirm" else None,
    )
    dialog.present(window)


def show_message(window, *, heading: str, body: str, close_label: str | None = None) -> None:
    """Affiche un message d'information ou d'erreur avec un seul bouton."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("close", close_label or _("Fermer"))
    dialog.set_close_response("close")
    dialog.set_default_response("close")
    dialog.present(window)


def make_pill(text: str, style: str) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("hd-pill")
    if style:
        label.add_css_class(style)
    label.set_halign(Gtk.Align.END)
    label.set_valign(Gtk.Align.CENTER)
    return label


def service_status(service: dict) -> tuple[str, str]:
    """Retourne (texte traduit, classe de style) pour l'état d'un service."""
    if not service.get("installed"):
        return _("Non installé"), "dim-label"
    active = service.get("active")
    if active == "active":
        return _("Actif"), "success"
    if active in ("activating", "reloading"):
        return _("En cours"), "warning"
    if active == "failed":
        return _("En échec"), "error"
    if active in ("inactive", "deactivating"):
        return _("Arrêté"), "dim-label"
    return _("État inconnu"), "dim-label"


def service_subtitle(service: dict) -> str:
    unit = f"{service.get('unit', '')}.service"
    if not service.get("installed"):
        return f"{unit} · " + _("non installé")
    enabled = service.get("enabled")
    if enabled is None:
        return f"{unit} · " + _("état inconnu (systemd indisponible)")
    label = _(ENABLED_LABELS[enabled]) if enabled in ENABLED_LABELS else str(enabled)
    return f"{unit} · " + _("Démarrage automatique : {value}").format(value=label)


def action_label(action: str) -> str:
    if action in ACTION_LABELS:
        return _(ACTION_LABELS[action])
    return action


def format_timestamp(ts: str) -> str:
    try:
        moment = datetime.fromisoformat(ts).astimezone()
    except ValueError:
        return ts
    pattern = "%d/%m/%Y %H:%M:%S" if i18n.current_language() == "fr" else "%Y-%m-%d %H:%M:%S"
    return moment.strftime(pattern)


def format_gigabytes(kb: int | float | None) -> str:
    if not kb:
        return "—"
    value = f"{float(kb) / 1048576:.1f}"
    if i18n.current_language() == "fr":
        value = value.replace(".", ",")
    return f"{value} Go"


def make_info_row(title: str, subtitle: str) -> Adw.ActionRow:
    row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle))
    row.set_activatable(False)
    return row
