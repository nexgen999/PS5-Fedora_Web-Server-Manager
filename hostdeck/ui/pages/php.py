"""Page PHP : versions détectées, installation Remi à côté, extensions et réglages."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from hostdeck.engine.demo import DEMO_WARNING  # noqa: E402
from hostdeck.engine.php import (  # noqa: E402
    DEFAULT_SETTINGS,
    EXTENSIONS,
    collect_php,
    demo_php,
    estimate_pool_mb,
    format_mb,
)
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    make_info_row,
    make_pill,
    show_message,
)

SETTING_ROWS = (
    ("memory_limit", "memory_limit"),
    ("upload_max_filesize", "upload_max_filesize"),
    ("post_max_size", "post_max_size"),
    ("max_execution_time", "max_execution_time"),
    ("max_input_time", "max_input_time"),
)


class PhpPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons: list[Gtk.Button] = []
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
            self._apply(demo_php(self._window.paths))
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_php(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les versions de PHP : {error}").format(error=error or "?"))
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
        self._add_group(self._build_top_group(data))
        for version in data.get("versions", []):
            self._add_group(self._build_version_group(version, data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        texts: list[str] = []
        if "php_list_failed" in warnings:
            texts.append(_("Impossible de lire les versions de PHP."))
        if "systemd_status_failed" in warnings:
            texts.append(_("Impossible de lire l'état des services."))
        if not data.get("systemd", False):
            texts.append(_("systemd est indisponible : les actions sur PHP sont désactivées."))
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
        for button in self._buttons:
            button.set_sensitive(self._can_act(self._data))

    def _make_button(self, label: str, style: str | None, callback) -> Gtk.Button:
        button = Gtk.Button(label=label)
        if style:
            button.add_css_class(style)
        button.connect("clicked", lambda *_args: callback())
        self._buttons.append(button)
        return button

    # -- groupes ----------------------------------------------------------
    def _build_top_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("PHP multi-versions"))
        group.set_description(
            _(
                "PHP 8.5 est le PHP système de Fedora. Les versions 8.3, 8.4 et 8.6 s'installent à côté "
                "depuis les paquets Remi (phpXX-php-*) sans jamais remplacer le PHP système."
            )
        )
        group.add(make_info_row(_("PHP système"), "PHP 8.5 (Fedora)"))
        selinux = data.get("selinux")
        if selinux == "disabled":
            group.add(
                make_info_row(
                    _("SELinux"),
                    _("SELinux est désactivé : l'étiquetage des dossiers est ignoré (aucun paquet supplémentaire n'est requis)."),
                )
            )
        elif selinux:
            group.add(make_info_row(_("SELinux"), _("SELinux est actif : les dossiers des sites sont étiquetés.")))
        return group

    def _status_pills(self, version: dict, units: dict) -> Gtk.Box:
        pills = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pills.set_valign(Gtk.Align.CENTER)
        installed = bool(version.get("installed"))
        state = units.get(version.get("unit", ""), {})
        if installed:
            pills.append(make_pill(_("Installé"), "success"))
        else:
            pills.append(make_pill(_("Non installé"), "dim-label"))
        if installed:
            active = state.get("active")
            if active == "active":
                pills.append(make_pill(_("Actif"), "success"))
            elif active == "inactive":
                pills.append(make_pill(_("Arrêté"), "warning"))
        return pills

    def _build_version_group(self, version: dict, data: dict) -> Adw.PreferencesGroup:
        ver = str(version.get("version") or "")
        installed = bool(version.get("installed"))
        units = data.get("units", {})
        group = Adw.PreferencesGroup(title=str(version.get("label") or f"PHP {ver}"))
        group.set_description(
            _("Unité : {unit} · binaire : {binary}").format(
                unit=version.get("unit", ""), binary=version.get("binary", "")
            )
        )

        status_row = Adw.ActionRow(
            title=esc(f"PHP {ver}"),
            subtitle=esc(
                _("Réglages : {path}").format(path=version.get("ini_dropin", ""))
            ),
        )
        status_row.add_suffix(self._status_pills(version, units))
        status_row.set_activatable(False)
        group.add(status_row)

        if version.get("parallel") and not installed:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.set_halign(Gtk.Align.END)
            box.set_margin_top(9)
            box.set_margin_bottom(9)
            box.set_margin_start(12)
            box.set_margin_end(12)
            box.append(
                self._make_button(
                    _("Installer à côté"),
                    "suggested-action",
                    lambda v=ver: self._on_install(v),
                )
            )
            row = Adw.PreferencesRow()
            row.set_activatable(False)
            row.set_child(box)
            group.add(row)
            return group

        # -- extensions ----------------------------------------------------
        ext_row = Adw.ActionRow(title=esc(_("Extensions de PHP {version}").format(version=ver)))
        ext_row.set_activatable(False)
        group.add(ext_row)
        selected = set(version.get("extensions") or [])
        checks: dict[str, Gtk.CheckButton] = {}
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(4)
        flow.set_row_spacing(6)
        flow.set_column_spacing(12)
        flow.set_margin_top(6)
        flow.set_margin_bottom(6)
        flow.set_margin_start(12)
        flow.set_margin_end(12)
        for ext in EXTENSIONS:
            check = Gtk.CheckButton(label=ext)
            check.set_active(ext in selected)
            checks[ext] = check
            flow.append(check)
        ext_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ext_box.append(flow)
        ext_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ext_buttons.set_halign(Gtk.Align.END)
        ext_buttons.set_margin_end(12)
        ext_buttons.set_margin_bottom(9)
        ext_buttons.append(
            self._make_button(
                _("Installer les extensions cochées"),
                None,
                lambda v=ver, c=checks: self._on_extensions(v, c),
            )
        )
        ext_box.append(ext_buttons)
        ext_pref = Adw.PreferencesRow()
        ext_pref.set_activatable(False)
        ext_pref.set_child(ext_box)
        group.add(ext_pref)

        # -- réglages ------------------------------------------------------
        group.add(make_info_row(_("Réglages PHP {version}").format(version=ver), str(version.get("ini_dropin", ""))))
        entries: dict[str, Adw.EntryRow] = {}
        settings = version.get("settings") or DEFAULT_SETTINGS
        for key, _label in SETTING_ROWS:
            entry = Adw.EntryRow(title=key)
            entry.set_text(str(settings.get(key, DEFAULT_SETTINGS[key])))
            entry.set_show_apply_button(False)
            entries[key] = entry
            group.add(entry)

        children_value = int(version.get("max_children") or 2)
        children_row = Adw.SpinRow.new_with_range(1, 32, 1)
        children_row.set_title(_("Processus PHP-FPM (max_children)"))
        children_row.set_subtitle(_("Petites valeurs par défaut : la machine a 12/14 Go et tourne sur CPU."))
        children_row.set_value(children_value)
        group.add(children_row)

        estimate_label = Gtk.Label()
        estimate_label.set_xalign(0)
        estimate_label.set_wrap(True)
        estimate_label.add_css_class("dim-label")
        estimate_label.set_margin_top(6)
        estimate_label.set_margin_bottom(6)
        estimate_label.set_margin_start(12)
        estimate_label.set_margin_end(12)
        estimate_pref = Adw.PreferencesRow()
        estimate_pref.set_activatable(False)
        estimate_pref.set_child(estimate_label)
        group.add(estimate_pref)

        def refresh_estimate(*_args) -> None:
            limit = entries["memory_limit"].get_text().strip() or DEFAULT_SETTINGS["memory_limit"]
            children = int(children_row.get_value())
            estimate = estimate_pool_mb(children, {"memory_limit": limit})
            estimate_label.set_text(
                _("Estimation de RAM du pool : {memory} pour {children} processus (memory_limit {limit}).").format(
                    memory=format_mb(estimate), children=children, limit=limit
                )
            )

        entries["memory_limit"].connect("notify::text", refresh_estimate)
        children_row.connect("notify::value", refresh_estimate)
        refresh_estimate()

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_top(9)
        actions.set_margin_bottom(9)
        actions.set_margin_start(12)
        actions.set_margin_end(12)
        actions.append(
            self._make_button(
                _("Tester la configuration"),
                None,
                lambda v=ver: self._on_test(v),
            )
        )
        actions.append(
            self._make_button(
                _("Enregistrer les réglages"),
                "suggested-action",
                lambda v=ver, e=entries, c=children_row: self._on_save(v, e, c),
            )
        )
        actions_row = Adw.PreferencesRow()
        actions_row.set_activatable(False)
        actions_row.set_child(actions)
        group.add(actions_row)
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

    def _version_info(self, version: str) -> dict:
        for item in (self._data or {}).get("versions", []):
            if item.get("version") == version:
                return item
        return {}

    # -- installer à côté ------------------------------------------------
    def _on_install(self, version: str) -> None:
        info = self._version_info(version)
        packages = " ".join(info.get("packages") or [])
        body = _(
            "HostDeck va d'abord installer le dépôt Remi si besoin, puis exécuter :\n\n"
            "• dnf install -y {packages}\n\n"
            "Les paquets parallèles phpXX-php-* s'installent sous /opt/remi : le PHP système "
            "(php-cli, php-fpm, PHP 8.5) n'est pas modifié. Ensuite php-fpm -t est lancé et "
            "l'unité {unit} est activée et démarrée."
        ).format(packages=packages, unit=info.get("unit", f"php{version.replace('.', '')}-php-fpm"))
        confirm_action(
            self._window,
            heading=_("Installer PHP {version} à côté ?").format(version=version),
            body=body,
            confirm_label=_("Installer à côté"),
            on_confirm=lambda: self._do_install(version),
        )

    def _do_install(self, version: str) -> None:
        def work():
            result = self._window.runner.call("php.install", {"version": version}, timeout=960)
            if not result.ok:
                return result, None
            if result.data.get("note") == "already_installed":
                message = _("PHP {version} est déjà installé.").format(version=version)
            else:
                message = _("PHP {version} installé à côté et démarré.").format(version=version)
            return result, message

        self._run_action(_("Installation de PHP {version}…").format(version=version), work)

    # -- extensions ------------------------------------------------------
    def _on_extensions(self, version: str, checks: dict) -> None:
        chosen = [ext for ext in EXTENSIONS if checks[ext].get_active()]
        if not chosen:
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=_("Choisis au moins une extension à installer."),
            )
            return
        packages = []
        for ext in chosen:
            if version == "8.5":
                packages.append(f"php-{ext}")
            else:
                packages.append(f"php{version.replace('.', '')}-php-{ext}")
        confirm_action(
            self._window,
            heading=_("Installer les extensions de PHP {version} ?").format(version=version),
            body=_(
                "HostDeck va exécuter :\n\n"
                "• dnf install -y {packages}\n\n"
                "Puis tester la configuration et recharger l'unité si elle tourne."
            ).format(packages=" ".join(packages)),
            confirm_label=_("Installer"),
            on_confirm=lambda: self._do_extensions(version, chosen),
        )

    def _do_extensions(self, version: str, chosen: list[str]) -> None:
        def work():
            result = self._window.runner.call(
                "php.extensions.install", {"version": version, "extensions": chosen}, timeout=600
            )
            if not result.ok:
                return result, None
            return result, _("Extensions installées pour PHP {version}.").format(version=version)

        self._run_action(_("Installation des extensions de PHP {version}…").format(version=version), work)

    # -- réglages --------------------------------------------------------
    def _on_save(self, version: str, entries: dict, children_row) -> None:
        settings = {key: entries[key].get_text().strip() for key, _label in SETTING_ROWS}
        children = int(children_row.get_value())
        estimate = format_mb(estimate_pool_mb(children, settings))
        info = self._version_info(version)
        body = _(
            "HostDeck va sauvegarder la configuration PHP, écrire les réglages dans {path}, "
            "tester la configuration (php-fpm -t), puis recharger l'unité {unit} si elle tourne.\n\n"
            "Si le test ou le rechargement échoue, les réglages précédents sont remis.\n\n"
            "• memory_limit : {memory_limit}\n"
            "• upload_max_filesize : {upload_max_filesize}\n"
            "• post_max_size : {post_max_size}\n"
            "• max_execution_time : {max_execution_time} s\n"
            "• max_input_time : {max_input_time} s\n"
            "• max_children : {children} processus (estimation {estimate} de RAM pour ce pool)"
        ).format(
            path=info.get("ini_dropin", ""),
            unit=info.get("unit", "php-fpm"),
            estimate=estimate,
            children=children,
            **settings,
        )
        confirm_action(
            self._window,
            heading=_("Enregistrer les réglages de PHP {version} ?").format(version=version),
            body=body,
            confirm_label=_("Enregistrer"),
            on_confirm=lambda: self._do_save(version, settings, children),
        )

    def _do_save(self, version: str, settings: dict, children: int) -> None:
        def work():
            result = self._window.runner.call(
                "php.configure",
                {"version": version, "settings": settings, "max_children": children},
                timeout=120,
            )
            if not result.ok:
                return result, None
            return result, _("Réglages enregistrés pour PHP {version}.").format(version=version)

        self._run_action(_("Enregistrement des réglages de PHP {version}…").format(version=version), work)

    # -- test ------------------------------------------------------------
    def _on_test(self, version: str) -> None:
        def work():
            return self._window.runner.call("php.test", {"version": version}, timeout=60), None

        def done(result: Result) -> None:
            passed = bool(result.data.get("passed"))
            output = str(result.data.get("output") or "").strip()
            if passed:
                heading = _("Configuration valide")
                body = _("PHP {version} a passé le test de configuration.").format(version=version)
            else:
                heading = _("Test de configuration échoué")
                body = _("PHP {version} n'a pas passé le test de configuration.").format(version=version)
            if output:
                body = f"{body}\n\n{output}"
            show_message(self._window, heading=heading, body=body)

        self._run_action(
            _("Test de la configuration de PHP {version}…").format(version=version),
            work,
            refresh=False,
            on_done=done,
        )
