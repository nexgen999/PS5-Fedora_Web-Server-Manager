"""Tableau de bord : état des services et du système, en lecture seule."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from hostdeck.engine.dashboard import collect_dashboard  # noqa: E402
from hostdeck.engine.demo import DEMO_WARNING, demo_dashboard  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    action_label,
    esc,
    format_gigabytes,
    format_timestamp,
    make_info_row,
    make_pill,
    service_status,
    service_subtitle,
)

WARNING_TEXTS = {
    "system_info_failed": "Impossible de lire les informations système.",
    "systemd_status_failed": "Impossible de lire l'état des services.",
    "system_log_unreadable": "Le journal système n'est pas lisible (droits insuffisants).",
}


class DashboardPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._loading = False
        self._data: dict | None = None

        self._banner = Adw.Banner(title="")
        self._banner.set_revealed(False)
        self._preferences = Adw.PreferencesPage()
        self._groups: list[Adw.PreferencesGroup] = []
        self._preferences.set_vexpand(True)
        self._preferences.set_hexpand(True)
        self.append(self._banner)
        self.append(self._preferences)

    # -- chargement -------------------------------------------------------
    def refresh(self) -> None:
        if self._loading:
            return
        if self._window.demo:
            self._apply(demo_dashboard(self._window.paths))
            return
        self._loading = True
        self._show_loading()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_dashboard(self._window.paths, self._window.runner, self._window.journal)
        except Exception as exc:  # défensif : le tableau de bord ne doit jamais planter
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire l'état du système : {error}").format(error=error or "?"))
            self._banner.set_revealed(True)
            self._clear_groups()
            group = Adw.PreferencesGroup()
            group.add(make_info_row(_("Erreur de lecture"), error or ""))
            self._add_group(group)
            return False
        self._apply(data)
        return False

    # -- rendu ------------------------------------------------------------
    def _clear_groups(self) -> None:
        for group in self._groups:
            self._preferences.remove(group)
        self._groups.clear()

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self._groups.append(group)
        self._preferences.add(group)

    def _show_loading(self) -> None:
        self._clear_groups()
        group = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=_("Lecture de l'état du système…"))
        spinner = Gtk.Spinner(spinning=True)
        row.add_prefix(spinner)
        group.add(row)
        self._add_group(group)

    def _apply(self, data: dict) -> None:
        self._data = data
        self._update_banner(data.get("warnings", []))
        self._clear_groups()
        self._add_group(self._build_services_group(data))
        self._add_group(self._build_system_group(data))
        self._add_group(self._build_recent_group(data))

    def _update_banner(self, warnings: list[str]) -> None:
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        texts = [_(WARNING_TEXTS[code]) for code in warnings if code in WARNING_TEXTS]
        if texts:
            self._banner.set_title(" ".join(texts))
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _build_services_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Services"))
        group.set_description(_("Services détectés sur cette machine, avec leur unité systemd et le démarrage automatique."))
        services = data.get("services", [])
        if not services:
            row = Adw.ActionRow(
                title=_("Aucun service détecté"),
                subtitle=_("Installe un serveur web, PHP ou MariaDB depuis sa page pour commencer."),
            )
            icon = Gtk.Image.new_from_icon_name("network-server-symbolic")
            icon.set_pixel_size(20)
            row.add_prefix(icon)
            row.set_activatable(False)
            group.add(row)
            return group
        for service in services:
            row = Adw.ActionRow(title=esc(service["label"]), subtitle=esc(service_subtitle(service)))
            icon = Gtk.Image.new_from_icon_name("network-server-symbolic")
            icon.set_pixel_size(20)
            row.add_prefix(icon)
            text, style = service_status(service)
            row.add_suffix(make_pill(text, style))
            row.set_activatable(False)
            group.add(row)
        return group

    def _build_system_group(self, data: dict) -> Adw.PreferencesGroup:
        system = data.get("system", {})
        group = Adw.PreferencesGroup(title=_("Système"))

        group.add(make_info_row(_("Distribution"), system.get("distro") or _("Inconnue")))
        kernel = system.get("kernel") or ""
        arch = system.get("arch") or ""
        hostname = system.get("hostname") or ""
        kernel_text = " ".join(part for part in (kernel, arch) if part) or "—"
        if hostname:
            kernel_text = f"{kernel_text} · {hostname}"
        group.add(make_info_row(_("Noyau"), kernel_text))

        total = system.get("mem_total_kb")
        available = system.get("mem_available_kb")
        if total:
            memory_text = _("{total} au total, {available} disponibles").format(
                total=format_gigabytes(total),
                available=format_gigabytes(available),
            )
        else:
            memory_text = "—"
        group.add(make_info_row(_("Mémoire"), memory_text))

        selinux = system.get("selinux")
        if selinux == "enforcing":
            selinux_text = _("Actif (mode strict)")
        elif selinux == "permissive":
            selinux_text = _("Permissif (avertissements seulement)")
        else:
            selinux_text = _("Absent")
        group.add(make_info_row("SELinux", selinux_text))

        firewalld = system.get("firewalld")
        if firewalld is True:
            firewall_text = _("Actif")
        elif firewalld is False:
            firewall_text = _("Arrêté")
        else:
            firewall_text = _("Non installé")
        group.add(make_info_row(_("Pare-feu (firewalld)"), firewall_text))

        if system.get("systemd"):
            systemd_text = _("Actif")
        else:
            systemd_text = _("Indisponible dans cet environnement (pas de systemd)")
        group.add(make_info_row("systemd", systemd_text))

        helper_path = system.get("helper_path") or ""
        if system.get("helper_installed"):
            helper_text = _("Installé : {path}").format(path=helper_path)
        else:
            helper_text = _("Non installé : {path}").format(path=helper_path)
        if not system.get("pkexec_path"):
            helper_text = f"{helper_text} · " + _("pkexec introuvable")
        group.add(make_info_row(_("Assistant privilégié (polkit)"), helper_text))
        return group

    def _build_recent_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Commandes récentes"))
        entries = data.get("entries", [])
        if not entries:
            group.add(make_info_row(_("Aucune commande enregistrée"), _("Les actions système apparaîtront ici.")))
        for entry in entries:
            subtitle_parts = [format_timestamp(entry.ts)]
            if entry.command:
                subtitle_parts.append(entry.command)
            subtitle = " · ".join(subtitle_parts)
            row = Adw.ActionRow(title=esc(action_label(entry.action)), subtitle=esc(subtitle))
            row.set_activatable(False)
            text = _("Réussie") if entry.ok else _("Échouée")
            row.add_suffix(make_pill(text, "success" if entry.ok else "error"))
            group.add(row)
        link = Adw.ActionRow(title=_("Ouvrir le journal"), activatable=True)
        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        link.add_suffix(arrow)
        link.connect("activated", lambda *_: self._window.show_page("journal"))
        group.add(link)
        return group
