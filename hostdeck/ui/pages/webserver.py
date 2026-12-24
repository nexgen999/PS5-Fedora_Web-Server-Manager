"""Page Serveur web : installer et piloter Apache ou nginx, pare-feu, sauvegardes."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from hostdeck.engine.demo import DEMO_WARNING, demo_webserver  # noqa: E402
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.engine.webserver import WEB_SERVERS, collect_webserver  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    format_timestamp,
    make_info_row,
    make_pill,
    service_status,
    service_subtitle,
    show_message,
)

WARNING_TEXTS = {
    "systemd_status_failed": "Impossible de lire l'état des services.",
    "firewall_status_failed": "Impossible de lire l'état du pare-feu.",
    "backups_unreadable": "Le dossier des sauvegardes n'est pas lisible.",
    "systemd_unavailable": "systemd est indisponible : les actions sur les services sont désactivées.",
    "both_active": "httpd et nginx sont actifs en même temps : arrête l'un des deux serveurs.",
}

VERB_LABELS = {
    "start": ("Démarrer", "suggested-action"),
    "stop": ("Arrêter", "destructive-action"),
    "restart": ("Redémarrer", None),
}


class WebServerPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons: list[tuple[Gtk.Button, str, bool, str | None]] = []
        self._groups: list[Adw.PreferencesGroup] = []

        self._banner = Adw.Banner(title="")
        self._banner.set_revealed(False)
        self._preferences = Adw.PreferencesPage()
        self._preferences.set_vexpand(True)
        self._preferences.set_hexpand(True)
        self.append(self._banner)
        self.append(self._preferences)

    # -- chargement -------------------------------------------------------
    def refresh(self) -> None:
        if self._busy or self._loading:
            return
        if self._window.demo:
            self._apply(demo_webserver(self._window.paths))
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_webserver(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif : la page ne doit jamais planter
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire l'état du serveur web : {error}").format(error=error or "?"))
            self._banner.set_revealed(True)
            self._clear_groups()
            group = Adw.PreferencesGroup()
            group.add(make_info_row(_("Erreur de lecture"), error or ""))
            self._add_group(group)
            self._update_buttons()
            return False
        self._apply(data)
        return False

    # -- rendu ------------------------------------------------------------
    def _clear_groups(self) -> None:
        for group in self._groups:
            self._preferences.remove(group)
        self._groups.clear()
        self._buttons.clear()

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self._groups.append(group)
        self._preferences.add(group)

    def _apply(self, data: dict) -> None:
        self._data = data
        self._clear_groups()
        self._update_banner(data)
        for server_id in ("apache", "nginx"):
            self._add_group(self._build_server_group(server_id, data))
        self._add_group(self._build_firewall_group(data))
        self._add_group(self._build_backups_group(data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        if len(data.get("active", [])) == 2:
            warnings.append("both_active")
        if not data.get("systemd", False):
            warnings.append("systemd_unavailable")
        texts = []
        for code in warnings:
            if code in WARNING_TEXTS and WARNING_TEXTS[code] not in texts:
                texts.append(_(WARNING_TEXTS[code]))
        if texts:
            self._banner.set_title(" ".join(texts))
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _can_act(self, data: dict | None) -> bool:
        if data is None or self._window.demo or self._busy or self._loading:
            return False
        return bool(data.get("systemd", False))

    def _update_buttons(self) -> None:
        can_act = self._can_act(self._data)
        firewall = (self._data or {}).get("firewall", {})
        can_firewall = (
            not self._window.demo
            and not self._busy
            and not self._loading
            and bool(firewall.get("running"))
        )
        for button, kind, active_only, server_id in self._buttons:
            if kind == "systemd":
                sensitive = can_act
                if active_only and server_id:
                    unit = WEB_SERVERS[server_id]["unit"]
                    state = (self._data or {}).get("units", {}).get(unit, {})
                    sensitive = sensitive and state.get("active") == "active"
            else:
                sensitive = can_firewall
            button.set_sensitive(sensitive)

    def _make_button(
        self,
        label: str,
        style: str | None,
        callback,
        *,
        kind: str = "systemd",
        active_only: bool = False,
        server_id: str | None = None,
    ) -> Gtk.Button:
        button = Gtk.Button(label=label)
        if style:
            button.add_css_class(style)
        button.connect("clicked", lambda *_args: callback())
        self._buttons.append((button, kind, active_only, server_id))
        return button

    # -- groupes ----------------------------------------------------------
    def _build_server_group(self, server_id: str, data: dict) -> Adw.PreferencesGroup:
        spec = WEB_SERVERS[server_id]
        unit = spec["unit"]
        state = data.get("units", {}).get(unit, {})
        service = {
            "unit": unit,
            "installed": bool(state.get("installed")),
            "active": state.get("active"),
            "enabled": state.get("enabled"),
        }
        installed = service["installed"]
        active = service["active"] == "active"
        active_servers = data.get("active", [])

        group = Adw.PreferencesGroup(title=spec["label"])

        status_row = Adw.ActionRow(title=esc(spec["label"]), subtitle=esc(service_subtitle(service)))
        icon = Gtk.Image.new_from_icon_name("network-server-symbolic")
        icon.set_pixel_size(20)
        status_row.add_prefix(icon)
        text, style = service_status(service)
        status_row.add_suffix(make_pill(text, style))
        status_row.set_activatable(False)
        group.add(status_row)

        group.add(make_info_row(_("Paquets Fedora"), ", ".join(spec["packages"])))
        group.add(make_info_row(_("Unité systemd"), f"{unit}.service"))

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)

        if not installed:
            buttons.append(
                self._make_button(
                    _("Installer {server}").format(server=spec["short"]),
                    "suggested-action",
                    lambda sid=server_id: self._on_install(sid),
                )
            )
        else:
            if active:
                buttons.append(
                    self._make_button(
                        _("Arrêter"),
                        "destructive-action",
                        lambda sid=server_id: self._on_simple(sid, "stop"),
                    )
                )
            else:
                buttons.append(
                    self._make_button(
                        _("Démarrer"),
                        "suggested-action",
                        lambda sid=server_id: self._on_simple(sid, "start"),
                    )
                )
            buttons.append(
                self._make_button(
                    _("Redémarrer"),
                    None,
                    lambda sid=server_id: self._on_simple(sid, "restart"),
                    active_only=True,
                    server_id=server_id,
                )
            )
            buttons.append(
                self._make_button(
                    _("Tester la configuration"),
                    None,
                    lambda sid=server_id: self._on_test(sid),
                )
            )
            if server_id not in active_servers and len(active_servers) <= 1:
                if active_servers:
                    switch_label = _("Basculer vers {server}").format(server=spec["short"])
                else:
                    switch_label = _("Activer {server}").format(server=spec["short"])
                buttons.append(
                    self._make_button(
                        switch_label,
                        "suggested-action",
                        lambda sid=server_id: self._on_switch(sid),
                    )
                )

        button_row = Adw.PreferencesRow()
        button_row.set_activatable(False)
        button_row.set_child(buttons)
        group.add(button_row)

        return group

    def _build_firewall_group(self, data: dict) -> Adw.PreferencesGroup:
        firewall = data.get("firewall", {})
        group = Adw.PreferencesGroup(title=_("Ports HTTP et HTTPS"))

        if firewall.get("readable") is False:
            group.add(make_info_row(_("Pare-feu"), _("État inconnu (lecture impossible).")))
            return group

        if not firewall.get("installed"):
            row = Adw.ActionRow(title=_("firewalld"), subtitle=_("Non installé : les ports ne sont pas filtrés par HostDeck."))
            row.add_suffix(make_pill(_("Non installé"), "dim-label"))
            row.set_activatable(False)
            group.add(row)
            return group

        if not firewall.get("running"):
            row = Adw.ActionRow(title=_("firewalld"), subtitle=_("Arrêté : les ports ne sont pas filtrés tant que firewalld ne tourne pas."))
            row.add_suffix(make_pill(_("Arrêté"), "dim-label"))
            row.set_activatable(False)
            group.add(row)
            return group

        for key, label in (("http", _("HTTP (port 80)")), ("https", _("HTTPS (port 443)"))):
            value = firewall.get(key)
            if value is True:
                text, style = _("Ouvert"), "success"
            elif value is False:
                text, style = _("Fermé"), "dim-label"
            else:
                text, style = _("Inconnu"), "dim-label"
            row = Adw.ActionRow(title=esc(label))
            row.add_suffix(make_pill(text, style))
            row.set_activatable(False)
            group.add(row)

        if firewall.get("http") is True and firewall.get("https") is True:
            group.add(make_info_row(_("Pare-feu"), _("Les ports 80 et 443 sont déjà ouverts.")))
        else:
            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            buttons.set_halign(Gtk.Align.END)
            buttons.set_margin_top(9)
            buttons.set_margin_bottom(9)
            buttons.set_margin_start(12)
            buttons.set_margin_end(12)
            buttons.append(
                self._make_button(
                    _("Ouvrir les ports 80 et 443"),
                    "suggested-action",
                    self._on_firewall_open,
                    kind="firewall",
                )
            )
            button_row = Adw.PreferencesRow()
            button_row.set_activatable(False)
            button_row.set_child(buttons)
            group.add(button_row)
        return group

    def _build_backups_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Sauvegardes de configuration"))
        group.set_description(
            _("Une sauvegarde est créée dans {path} avant chaque bascule de serveur (10 dernières conservées).").format(
                path=str(self._window.paths.backups_dir)
            )
        )
        backups = data.get("backups", [])
        if not backups:
            group.add(make_info_row(_("Aucune sauvegarde"), _("Aucune bascule de serveur n'a encore été faite.")))
            return group
        for backup in backups:
            name = str(backup.get("name") or "")
            created = str(backup.get("created_at") or "")
            parts = []
            if created:
                parts.append(format_timestamp(created))
            items = backup.get("items") or []
            parts.append(_("{count} éléments sauvegardés").format(count=len(items)))
            row = Adw.ActionRow(title=esc(name), subtitle=esc(" · ".join(parts)))
            row.set_activatable(False)
            group.add(row)
        return group

    # -- actions ----------------------------------------------------------
    def _run_action(self, busy_text: str, work, *, refresh: bool = True, on_done=None) -> None:
        if self._busy:
            return
        self._busy = True
        self._banner.set_title(busy_text)
        self._banner.set_revealed(True)
        self._update_buttons()

        def thread_main() -> None:
            try:
                result, message = work()
            except Exception as exc:  # défensif
                result, message = Result(False, code="internal_error", message=str(exc)), None
            GLib.idle_add(self._action_finished, result, message, refresh, on_done)

        threading.Thread(target=thread_main, daemon=True).start()

    def _action_finished(self, result: Result, message: str | None, refresh: bool, on_done=None) -> bool:
        self._busy = False
        if result.ok:
            if on_done is not None:
                on_done(result)
            elif message:
                self._window.toast(message)
        else:
            show_message(self._window, heading=error_title(result.code), body=esc(result.message))
        if refresh:
            self.refresh()
        else:
            self._update_buttons()
        return False

    def _on_install(self, server_id: str) -> None:
        spec = WEB_SERVERS[server_id]
        packages = " ".join(spec["packages"])
        body = _(
            "HostDeck va exécuter :\n\n"
            "• dnf install -y {packages}\n\n"
            "{packages} seront téléchargés depuis les dépôts Fedora, puis la configuration sera testée.\n\n"
            "Si aucun autre serveur web n'est actif ou activé au démarrage, {server} sera activé et démarré. "
            "Sinon, il sera seulement installé."
        ).format(packages=packages, server=spec["short"])
        confirm_action(
            self._window,
            heading=_("Installer {server} ?").format(server=spec["short"]),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=lambda: self._do_install(server_id),
        )

    def _do_install(self, server_id: str) -> None:
        spec = WEB_SERVERS[server_id]
        short = spec["short"]

        def work():
            result = self._window.runner.call("webserver.install", {"server": server_id}, timeout=960)
            if not result.ok:
                return result, None
            if result.data.get("started"):
                message = _("{server} est installé et démarré.").format(server=short)
            else:
                message = _("{server} est installé, mais pas démarré : un autre serveur web est actif ou activé au démarrage.").format(
                    server=short
                )
            return result, message

        self._run_action(_("Installation de {server}…").format(server=short), work)

    def _on_simple(self, server_id: str, verb: str) -> None:
        spec = WEB_SERVERS[server_id]
        short = spec["short"]
        unit = spec["unit"]
        verb_label = _(VERB_LABELS[verb][0])
        headings = {
            "start": _("Démarrer {server} ?"),
            "stop": _("Arrêter {server} ?"),
            "restart": _("Redémarrer {server} ?"),
        }
        body = _("HostDeck va exécuter : systemctl {verb} {unit}.service.").format(verb=verb, unit=unit)
        if verb == "stop":
            body += "\n\n" + _("Les sites hébergés par {server} ne répondront plus tant qu'il est arrêté.").format(
                server=short
            )
        confirm_action(
            self._window,
            heading=headings[verb].format(server=short),
            body=body,
            confirm_label=verb_label,
            destructive=(verb == "stop"),
            on_confirm=lambda: self._do_simple(server_id, verb),
        )

    def _do_simple(self, server_id: str, verb: str) -> None:
        spec = WEB_SERVERS[server_id]
        short = spec["short"]
        messages = {
            "start": _("{server} est démarré."),
            "stop": _("{server} est arrêté."),
            "restart": _("{server} a redémarré."),
        }

        def work():
            result = self._window.runner.call("systemd.control", {"verb": verb, "unit": spec["unit"]}, timeout=120)
            return result, (messages[verb].format(server=short) if result.ok else None)

        self._run_action(_("Action en cours : {verb} {server}…").format(verb=_(VERB_LABELS[verb][0]).lower(), server=short), work)

    def _on_test(self, server_id: str) -> None:
        spec = WEB_SERVERS[server_id]
        short = spec["short"]

        def work():
            return self._window.runner.call("webserver.test", {"server": server_id}, timeout=60), None

        def done(result: Result) -> None:
            passed = bool(result.data.get("passed"))
            output = str(result.data.get("output") or "").strip()
            if passed:
                heading = _("Configuration valide")
                body = _("{server} a passé le test de configuration.").format(server=short)
            else:
                heading = _("Test de configuration échoué")
                body = _("{server} n'a pas passé le test de configuration.").format(server=short)
            if output:
                body = f"{body}\n\n{output}"
            show_message(self._window, heading=heading, body=body)

        self._run_action(
            _("Test de la configuration de {server}…").format(server=short),
            work,
            refresh=False,
            on_done=done,
        )

    def _on_switch(self, server_id: str) -> None:
        spec = WEB_SERVERS[server_id]
        short = spec["short"]
        data = self._data or {}
        active = data.get("active", [])
        other_id = "nginx" if server_id == "apache" else "apache"
        other = WEB_SERVERS[other_id]

        if active:
            from_id = active[0]
            heading = _("Basculer vers {server} ?").format(server=short)
            body = _(
                "HostDeck va :\n\n"
                "• sauvegarder la configuration actuelle dans {backups}\n"
                "• tester la configuration de {server}\n"
                "• arrêter et désactiver {other} ({other_unit}.service)\n"
                "• activer et démarrer {server} ({unit}.service)\n\n"
                "En cas d'échec du démarrage, {other} est remis en service automatiquement.\n"
                "Les sites et leurs fichiers ne sont pas convertis à cette étape."
            ).format(
                backups=str(self._window.paths.backups_dir),
                server=short,
                other=other["short"],
                other_unit=other["unit"],
                unit=spec["unit"],
            )
            confirm_label = _("Basculer")
        else:
            from_id = other_id
            heading = _("Activer {server} ?").format(server=short)
            body = _(
                "Aucun serveur web n'est actif.\n\n"
                "HostDeck va :\n\n"
                "• sauvegarder la configuration actuelle dans {backups}\n"
                "• tester la configuration de {server}\n"
                "• activer et démarrer {server} ({unit}.service)\n\n"
                "En cas d'échec du démarrage, rien ne reste actif."
            ).format(
                backups=str(self._window.paths.backups_dir),
                server=short,
                unit=spec["unit"],
            )
            confirm_label = _("Activer")
        confirm_action(
            self._window,
            heading=heading,
            body=body,
            confirm_label=confirm_label,
            on_confirm=lambda: self._do_switch(from_id, server_id),
        )

    def _do_switch(self, from_id: str, to_id: str) -> None:
        dst = WEB_SERVERS[to_id]

        def work():
            result = self._window.runner.call(
                "webserver.switch", {"from": from_id, "to": to_id}, timeout=300
            )
            if not result.ok:
                return result, None
            backup = result.data.get("backup")
            if backup:
                message = _("{server} est actif. Sauvegarde : {backup}.").format(
                    server=dst["short"], backup=backup
                )
            else:
                message = _("{server} est actif.").format(server=dst["short"])
            return result, message

        self._run_action(
            _("Bascule vers {server}…").format(server=dst["short"]),
            work,
        )

    def _on_firewall_open(self) -> None:
        body = _(
            "HostDeck va exécuter :\n\n"
            "• firewall-cmd --permanent --add-service http\n"
            "• firewall-cmd --permanent --add-service https\n"
            "• firewall-cmd --reload\n\n"
            "Ces règles ouvrent HTTP (80) et HTTPS (443) dans le pare-feu Fedora (firewalld)."
        )
        confirm_action(
            self._window,
            heading=_("Ouvrir les ports 80 et 443 ?"),
            body=body,
            confirm_label=_("Ouvrir les ports"),
            on_confirm=self._do_firewall_open,
        )

    def _do_firewall_open(self) -> None:
        def work():
            result = self._window.runner.call("firewall.open_web", {}, timeout=90)
            message = _("Les ports 80 et 443 sont ouverts.") if result.ok else None
            return result, message

        self._run_action(_("Ouverture des ports 80 et 443…"), work)
