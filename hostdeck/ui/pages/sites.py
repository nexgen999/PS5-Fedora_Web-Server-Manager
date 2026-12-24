"""Page Sites : liste, création guidée avec aperçu, actions et PHP-FPM 8.5."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from hostdeck.engine.databases import config_block, demo_databases  # noqa: E402
from hostdeck.engine.demo import DEMO_WARNING, demo_sites  # noqa: E402
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.engine.sites import (  # noqa: E402
    PHP_PACKAGES,
    SiteValidationError,
    collect_sites,
    normalize_site,
    pool_file,
    render_pool,
    render_vhost,
    site_url,
    vhost_paths,
)
from hostdeck.engine.webserver import WEB_SERVER_IDS, WEB_SERVERS  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    make_info_row,
    make_pill,
    show_message,
)

SERVER_LABELS = {
    "apache": "Apache (httpd)",
    "nginx": "nginx",
}


class SitesPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons: list[Gtk.Button] = []
        self._groups: list[Adw.PreferencesGroup] = []
        self.editor: "SiteEditor | None" = None
        self.db_link: "DbLinkWindow | None" = None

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
            data = demo_sites(self._window.paths)
            data["databases"] = demo_databases(self._window.paths)["databases"]
            self._apply(data)
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_sites(self._window.paths, self._window.runner)
            if data is not None:
                db_result = self._window.runner.call("db.list")
                if db_result.ok:
                    data["databases"] = db_result.data.get("databases", [])
                else:
                    data["databases"] = []
                    data.setdefault("warnings", []).append("db_list_failed")
        except Exception as exc:  # défensif : la page ne doit jamais planter
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les sites : {error}").format(error=error or "?"))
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
        for site in data.get("sites", []):
            self._add_group(self._build_site_group(site, data))
        self._add_group(self._build_php_group(data))
        self._update_buttons()

    def _warning_texts(self, data: dict) -> list[str]:
        warnings = list(data.get("warnings", []))
        texts: list[str] = []
        if DEMO_WARNING in warnings:
            return [
                _("Mode démo : données d'exemple, aucune commande réelle n'est exécutée.")
            ]
        for code in warnings:
            if code == "sites_unreadable":
                texts.append(_("Le dossier des sites n'est pas lisible."))
            elif code == "sites_list_failed":
                texts.append(_("Impossible de lire la liste des sites."))
            elif code == "systemd_status_failed":
                texts.append(_("Impossible de lire l'état des services."))
            elif code == "db_list_failed":
                texts.append(_("Impossible de lire les bases de données."))
        if not data.get("systemd", False):
            texts.append(_("systemd est indisponible : les actions sur les sites sont désactivées."))
        if not data.get("active"):
            texts.append(_("Aucun serveur web actif : ouvrez la page Serveur web pour en démarrer un."))
        return texts

    def _update_banner(self, data: dict) -> None:
        texts = self._warning_texts(data)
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
        for button in self._buttons:
            button.set_sensitive(can_act)

    def _make_button(self, label: str, style: str | None, callback) -> Gtk.Button:
        button = Gtk.Button(label=label)
        if style:
            button.add_css_class(style)
        button.connect("clicked", lambda *_args: callback())
        self._buttons.append(button)
        return button

    def _active_server_text(self, data: dict) -> str:
        active = data.get("active", [])
        if not active:
            return _("Aucun serveur web actif")
        names = ", ".join(WEB_SERVERS[sid]["short"] for sid in active)
        return _("Serveur actif : {servers}").format(servers=names)

    # -- groupes ----------------------------------------------------------
    def _build_top_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Sites"))
        group.set_description(
            _(
                "Chaque site reçoit son propre fichier de configuration Apache ou nginx, "
                "généré par HostDeck. Les fichiers sans l'en-tête « Généré par HostDeck » ne sont jamais écrasés."
            )
        )
        active_text = self._active_server_text(data)
        group.add(make_info_row(_("Serveur cible"), active_text))
        if data.get("selinux") == "disabled":
            group.add(
                make_info_row(
                    _("SELinux"),
                    _("SELinux est désactivé : l'étiquetage des dossiers est ignoré (aucun paquet supplémentaire n'est requis)."),
                )
            )
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(
            self._make_button(_("Nouveau site"), "suggested-action", self._on_new)
        )
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        if not data.get("sites"):
            group.add(
                make_info_row(
                    _("Aucun site"),
                    _("Crée un premier site avec le bouton « Nouveau site »."),
                )
            )
        return group

    def _build_php_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("PHP-FPM 8.5"))
        installed = bool(data.get("php85_installed"))
        active = bool(data.get("php_fpm_active"))
        packages = " ".join(PHP_PACKAGES["8.5"])
        group.set_description(
            _("Le pool PHP-FPM est créé par site (socket dédié) ou partagé. Les paquets sont : {packages}.").format(
                packages=packages
            )
        )
        if installed:
            if active:
                text, style = _("Actif"), "success"
            else:
                text, style = _("Installé, arrêté"), "warning"
        else:
            text, style = _("Non installé"), "dim-label"
        row = Adw.ActionRow(title="PHP-FPM 8.5", subtitle=_("Unités : php-fpm.service · socket /run/php-fpm/"))
        row.add_suffix(make_pill(text, style))
        row.set_activatable(False)
        group.add(row)
        if not installed:
            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            buttons.set_halign(Gtk.Align.END)
            buttons.set_margin_top(9)
            buttons.set_margin_bottom(9)
            buttons.set_margin_start(12)
            buttons.set_margin_end(12)
            buttons.append(
                self._make_button(
                    _("Installer PHP 8.5"),
                    "suggested-action",
                    self._on_install_php,
                )
            )
            button_row = Adw.PreferencesRow()
            button_row.set_activatable(False)
            button_row.set_child(buttons)
            group.add(button_row)
        return group

    def _build_site_group(self, site: dict, data: dict | None = None) -> Adw.PreferencesGroup:
        data = data or self._data or {}
        server = site.get("server") if site.get("server") in WEB_SERVERS else "apache"
        server_label = SERVER_LABELS[server]
        enabled = bool(site.get("enabled"))
        php = str(site.get("php") or "none")
        cert = str(site.get("cert") or "none")
        domains = site.get("domains") or []
        group = Adw.PreferencesGroup(title=site.get("name", ""))
        group.set_description(", ".join(domains))

        status_row = Adw.ActionRow(
            title=esc(f"{server_label} · {site.get('docroot', '')}"),
            subtitle=esc(str(site.get("conf_path") or "")),
        )
        icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        icon.set_pixel_size(20)
        status_row.add_prefix(icon)
        pills = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pills.set_valign(Gtk.Align.CENTER)
        if enabled:
            pills.append(make_pill(_("Actif"), "success"))
        else:
            pills.append(make_pill(_("Inactif"), "dim-label"))
        if cert != "none":
            pills.append(make_pill(_("HTTPS"), "success"))
        else:
            pills.append(make_pill(_("HTTP"), "dim-label"))
        if php != "none":
            pills.append(make_pill(f"PHP {php}", "warning"))
        status_row.add_suffix(pills)
        status_row.set_activatable(False)
        group.add(status_row)

        group.add(make_info_row(_("Domaines et alias"), ", ".join(domains)))
        group.add(make_info_row(_("Dossier racine"), str(site.get("docroot") or "")))
        group.add(make_info_row(_("Serveur cible"), server_label))

        if php == "none":
            php_text = _("Aucun")
            pool_text = ""
        else:
            pool = str(site.get("php_pool") or "site")
            socket = str(site.get("socket") or "")
            if pool == "shared":
                php_text = _("PHP {version} — pool partagé").format(version=php)
            else:
                php_text = _("PHP {version} — pool du site").format(version=php)
            pool_text = _("Socket : {socket}").format(socket=socket)
        php_row = Adw.ActionRow(title=esc(_("Version de PHP")), subtitle=esc(php_text))
        if pool_text:
            php_row.set_subtitle(esc(f"{php_text} · {pool_text}"))
        php_row.set_activatable(False)
        group.add(php_row)

        if cert == "none":
            https_text = _("Aucun certificat")
        elif site.get("redirect_https"):
            https_text = _("Certificat auto-signé · redirection HTTP → HTTPS activée")
        else:
            https_text = _("Certificat auto-signé · redirection HTTP → HTTPS désactivée")
        group.add(make_info_row(_("HTTPS"), https_text))

        databases = [item for item in data.get("databases", []) if isinstance(item, dict)]
        linked = next((item for item in databases if item.get("site") == site.get("name")), None)
        if linked is not None:
            db_name = str(linked.get("database") or "")
            db_user = str(linked.get("user") or "")
            group.add(
                make_info_row(
                    _("Base de données liée"),
                    _("Base « {database} » · utilisateur {user} · hôte localhost").format(
                        database=db_name, user=db_user
                    ),
                )
            )
            block = config_block(db_name, db_user)
            preview = Gtk.TextView()
            preview.set_editable(False)
            preview.set_cursor_visible(False)
            preview.set_monospace(True)
            preview.set_wrap_mode(Gtk.WrapMode.NONE)
            preview.set_left_margin(10)
            preview.set_right_margin(10)
            preview.set_top_margin(8)
            preview.set_bottom_margin(8)
            preview.get_buffer().set_text(block)
            preview.add_css_class("hd-preview")
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            scroll.set_min_content_height(120)
            scroll.set_child(preview)
            block_row = Adw.PreferencesRow()
            block_row.set_activatable(False)
            block_row.set_child(scroll)
            group.add(block_row)
            db_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            db_buttons.set_halign(Gtk.Align.END)
            db_buttons.set_margin_top(9)
            db_buttons.set_margin_bottom(9)
            db_buttons.set_margin_start(12)
            db_buttons.set_margin_end(12)
            db_buttons.append(
                self._make_button(
                    _("Copier le bloc de configuration"),
                    None,
                    lambda text=block: self._on_copy_text(text),
                )
            )
            db_buttons.append(
                self._make_button(
                    _("Délier la base"),
                    None,
                    lambda s=site: self._apply_db_link(str(s.get("name") or ""), "none"),
                )
            )
            db_pref = Adw.PreferencesRow()
            db_pref.set_activatable(False)
            db_pref.set_child(db_buttons)
            group.add(db_pref)
        else:
            group.add(make_info_row(_("Base de données liée"), _("Aucune")))
            if databases:
                db_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                db_buttons.set_halign(Gtk.Align.END)
                db_buttons.set_margin_top(9)
                db_buttons.set_margin_bottom(9)
                db_buttons.set_margin_start(12)
                db_buttons.set_margin_end(12)
                db_buttons.append(
                    self._make_button(
                        _("Lier une base de données"),
                        None,
                        lambda s=site, d=databases: self._on_link_database(s, d),
                    )
                )
                db_pref = Adw.PreferencesRow()
                db_pref.set_activatable(False)
                db_pref.set_child(db_buttons)
                group.add(db_pref)

        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        labels.set_halign(Gtk.Align.END)
        labels.set_margin_top(9)
        labels.set_margin_bottom(9)
        labels.set_margin_start(12)
        labels.set_margin_end(12)
        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row1.set_halign(Gtk.Align.END)
        row1.append(
            self._make_button(
                _("Modifier"), None, lambda s=site: self._on_edit(s)
            )
        )
        if enabled:
            row1.append(
                self._make_button(
                    _("Désactiver"),
                    None,
                    lambda s=site: self._on_toggle(s),
                )
            )
        else:
            row1.append(
                self._make_button(
                    _("Activer"),
                    "suggested-action",
                    lambda s=site: self._on_toggle(s),
                )
            )
        row1.append(
            self._make_button(
                _("Tester la configuration"), None, lambda s=site: self._on_test(s)
            )
        )
        labels.append(row1)
        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row2.set_halign(Gtk.Align.END)
        row2.append(
            self._make_button(
                _("Ouvrir dans le navigateur"), None, lambda s=site: self._on_open(s)
            )
        )
        row2.append(
            self._make_button(
                _("Copier l'URL"), None, lambda s=site: self._on_copy(s)
            )
        )
        row2.append(
            self._make_button(
                _("Supprimer"),
                "destructive-action",
                lambda s=site: self._on_remove(s),
            )
        )
        labels.append(row2)
        button_row = Adw.PreferencesRow()
        button_row.set_activatable(False)
        button_row.set_child(labels)
        group.add(button_row)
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

    def _default_server(self, site: dict | None = None) -> str:
        if site is not None and site.get("server") in WEB_SERVER_IDS:
            return str(site["server"])
        data = self._data or {}
        active = data.get("active") or []
        if active and active[0] in WEB_SERVER_IDS:
            return str(active[0])
        for server_id in WEB_SERVER_IDS:
            state = data.get("units", {}).get(WEB_SERVERS[server_id]["unit"], {})
            if state.get("installed"):
                return server_id
        return "apache"

    def open_editor(self, site: dict | None = None) -> None:
        data = self._data or {}
        self.editor = SiteEditor(
            self,
            site=site,
            default_server=self._default_server(site),
            demo=self._window.demo,
            php_installed=bool(data.get("php85_installed")),
            php_versions=dict(data.get("php_versions") or {"8.5": True}),
        )
        self.editor.present()

    def _on_new(self) -> None:
        self.open_editor()

    def _on_edit(self, site: dict) -> None:
        self.open_editor(site)

    # -- création / modification ------------------------------------------
    def apply_from_editor(self, params: dict, editor: "SiteEditor") -> None:
        name = str(params.get("name") or "").strip().lower()
        server = WEB_SERVERS[str(params.get("server"))]["short"]

        def work():
            result = self._window.runner.call("sites.apply", params, timeout=180)
            return result, None

        def done(result: Result) -> None:
            try:
                editor.close()
            except Exception:
                pass
            warnings = list(result.data.get("warnings") or [])
            if "server_inactive" in warnings:
                message = _(
                    "Site « {name} » enregistré. {server} n'était pas actif : le rechargement est ignoré."
                ).format(name=name, server=server)
            else:
                message = _("Site « {name} » enregistré et {server} rechargé.").format(
                    name=name, server=server
                )
            self._window.toast(message)

        self._run_action(_("Enregistrement du site {name}…").format(name=name), work, on_done=done)

    # -- activer / désactiver ---------------------------------------------
    def _site_params(self, site: dict, *, enabled: bool) -> dict:
        return {
            "name": site.get("name"),
            "domains": list(site.get("domains") or []),
            "docroot": site.get("docroot"),
            "server": site.get("server"),
            "php": site.get("php") or "none",
            "php_pool": site.get("php_pool") or "site",
            "redirect_https": bool(site.get("redirect_https")),
            "cert": site.get("cert") or "none",
            "enabled": enabled,
        }

    def _on_toggle(self, site: dict) -> None:
        name = str(site.get("name") or "")
        target = not bool(site.get("enabled"))
        server = WEB_SERVERS[str(site.get("server"))]["short"]
        if target:
            heading = _("Activer le site « {name} » ?").format(name=name)
            confirm_label = _("Activer")
            body = _(
                "HostDeck va sauvegarder la configuration, réactiver le fichier de {server}, "
                "tester la configuration puis recharger le serveur."
            ).format(server=server)
        else:
            heading = _("Désactiver le site « {name} » ?").format(name=name)
            confirm_label = _("Désactiver")
            body = _(
                "HostDeck va sauvegarder la configuration, renommer le fichier de {server} "
                "en « .disabled », tester la configuration puis recharger le serveur. "
                "Les fichiers du site ne sont pas touchés."
            ).format(server=server)
        confirm_action(
            self._window,
            heading=heading,
            body=body,
            confirm_label=confirm_label,
            destructive=not target,
            on_confirm=lambda: self._do_toggle(site, target),
        )

    def _do_toggle(self, site: dict, target: bool) -> None:
        name = str(site.get("name") or "")
        server = WEB_SERVERS[str(site.get("server"))]["short"]
        params = self._site_params(site, enabled=target)

        def work():
            result = self._window.runner.call("sites.apply", params, timeout=180)
            if not result.ok:
                return result, None
            if target:
                message = _("Site « {name} » activé.").format(name=name)
            else:
                message = _("Site « {name} » désactivé.").format(name=name)
            return result, message

        self._run_action(_("Mise à jour du site {name}…").format(name=name), work)

    # -- suppression ------------------------------------------------------
    def _on_remove(self, site: dict) -> None:
        name = str(site.get("name") or "")
        docroot = str(site.get("docroot") or "")
        body = _(
            "HostDeck va sauvegarder la configuration, supprimer le fichier de site, "
            "le pool PHP-FPM associé et les métadonnées du site, puis tester la configuration "
            "et recharger le serveur.\n\nLe dossier {docroot} et vos fichiers ne sont pas supprimés."
        ).format(docroot=docroot)
        confirm_action(
            self._window,
            heading=_("Supprimer le site « {name} » ?").format(name=name),
            body=body,
            confirm_label=_("Supprimer"),
            destructive=True,
            on_confirm=lambda: self._do_remove(site),
        )

    def _do_remove(self, site: dict) -> None:
        name = str(site.get("name") or "")
        docroot = str(site.get("docroot") or "")

        def work():
            result = self._window.runner.call("sites.remove", {"name": name}, timeout=120)
            if not result.ok:
                return result, None
            message = _("Site « {name} » supprimé. Ses fichiers restent dans {docroot}.").format(
                name=name, docroot=docroot
            )
            return result, message

        self._run_action(_("Suppression du site {name}…").format(name=name), work)

    # -- test / ouvrir / copier -------------------------------------------
    def _on_test(self, site: dict) -> None:
        name = str(site.get("name") or "")
        server_id = site.get("server") if site.get("server") in WEB_SERVERS else "apache"
        short = WEB_SERVERS[server_id]["short"]

        def work():
            return self._window.runner.call("site.test", {"name": name}, timeout=60), None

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

    def _on_open(self, site: dict) -> None:
        url = site_url(site)
        if self._window.demo:
            self._window.toast(_("Mode démo : URL du site : {url}").format(url=url))
            return
        try:
            launcher = Gtk.UriLauncher.new(url)
            launcher.launch(self._window, None, None)
        except Exception:
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except Exception as exc:
                show_message(
                    self._window,
                    heading=error_title("command_failed"),
                    body=_("Impossible d'ouvrir le navigateur : {error}").format(error=exc),
                )

    def _on_copy(self, site: dict) -> None:
        url = site_url(site)
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(url)
            self._window.toast(_("URL copiée : {url}").format(url=url))
        except Exception as exc:
            show_message(
                self._window,
                heading=error_title("internal_error"),
                body=_("Copie impossible : {error}").format(error=exc),
            )

    # -- base de données liée ---------------------------------------------
    def _on_copy_text(self, text: str) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
            self._window.toast(_("Bloc de configuration copié dans le presse-papiers."))
        except Exception as exc:
            show_message(
                self._window,
                heading=error_title("internal_error"),
                body=_("Copie impossible : {error}").format(error=exc),
            )

    def _on_link_database(self, site: dict, databases: list[dict]) -> None:
        self.db_link = DbLinkWindow(self, site=site, databases=databases)
        self.db_link.present()

    def _apply_db_link(self, site_name: str, database: str) -> None:
        def work():
            result = self._window.runner.call(
                "db.link", {"site": site_name, "database": database}, timeout=120
            )
            if not result.ok:
                return result, None
            if database == "none":
                message = _("Base déliée du site « {name} ».").format(name=site_name)
            else:
                message = _("Base « {database} » liée au site « {name} ».").format(
                    database=database, name=site_name
                )
            return result, message

        self._run_action(_("Mise à jour du lien base-site…"), work)

    # -- PHP 8.5 ----------------------------------------------------------
    def _on_install_php(self) -> None:
        packages = " ".join(PHP_PACKAGES["8.5"])
        body = _(
            "HostDeck va exécuter :\n\n"
            "• dnf install -y {packages}\n\n"
            "Puis la configuration de PHP-FPM sera testée (php-fpm -t) et le service php-fpm "
            "sera activé et démarré s'il ne tourne pas déjà."
        ).format(packages=packages)
        confirm_action(
            self._window,
            heading=_("Installer PHP 8.5 ?"),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=self._do_install_php,
        )

    def _do_install_php(self) -> None:
        def work():
            result = self._window.runner.call("php85.install", {}, timeout=960)
            if not result.ok:
                return result, None
            if result.data.get("note") == "already_active":
                message = _("PHP-FPM 8.5 est installé et déjà actif.")
            else:
                message = _("PHP-FPM 8.5 est installé et démarré.")
            return result, message

        self._run_action(_("Installation de PHP 8.5…"), work)


class SiteEditor(Adw.Window):
    """Formulaire guidé de création ou de modification d'un site, avec aperçu."""

    def __init__(
        self,
        page: SitesPage,
        *,
        site: dict | None,
        default_server: str,
        demo: bool,
        php_installed: bool,
        php_versions: dict | None = None,
    ) -> None:
        super().__init__()
        self._page = page
        self._window = page._window
        self._site = site
        self._demo = demo
        self._php_installed = php_installed
        self._enabled = bool(site.get("enabled", True)) if site else True
        self._valid = False
        self._updating_redirect = False
        self._servers = list(WEB_SERVER_IDS)
        versions = php_versions if isinstance(php_versions, dict) else {"8.5": php_installed}
        choices = ["none"]
        for version in ("8.3", "8.4", "8.5", "8.6"):
            if versions.get(version):
                choices.append(version)
        current = str(site.get("php") or "none") if site else "none"
        if current != "none" and current not in choices:
            choices.append(current)
        self._php_choices = tuple(choices)
        self._php_installed = len(choices) > 1

        editing = site is not None
        self.set_title(_("Modifier le site") if editing else _("Nouveau site"))
        self.set_transient_for(self._window)
        self.set_modal(True)
        self.set_default_size(780, 920)
        try:
            self.set_size_request(560, 520)
        except Exception:
            pass

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)

        cancel_button = Gtk.Button(label=_("Annuler"))
        cancel_button.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_button)

        self._save_button = Gtk.Button(
            label=_("Enregistrer") if editing else _("Créer le site")
        )
        self._save_button.add_css_class("suggested-action")
        self._save_button.connect("clicked", lambda *_: self._on_save())
        header.pack_end(self._save_button)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if self._demo:
            demo_banner = Adw.Banner(
                title=_("Mode démo : aperçu seulement, aucun fichier n'est écrit.")
            )
            demo_banner.set_revealed(True)
            content.append(demo_banner)

        page_prefs = Adw.PreferencesPage()
        page_prefs.set_vexpand(True)
        page_prefs.set_hexpand(True)

        # -- identité ------------------------------------------------------
        identity = Adw.PreferencesGroup(
            title=_("Identité du site"),
            description=_(
                "Le nom sert au fichier de configuration et au dossier par défaut. "
                "Les domaines et alias sont séparés par des virgules."
            ),
        )
        self._name = Adw.EntryRow(title=_("Nom du site"))
        self._name.set_text(str(site.get("name") or "") if site else "")
        self._name.set_show_apply_button(False)
        self._name.connect("notify::text", lambda *_: self._update_preview())
        identity.add(self._name)

        self._domains = Adw.EntryRow(title=_("Domaines et alias"))
        self._domains.set_text(", ".join(site.get("domains") or []) if site else "")
        self._domains.set_show_apply_button(False)
        self._domains.connect("notify::text", lambda *_: self._update_preview())
        identity.add(self._domains)

        self._docroot = Adw.EntryRow(title=_("Dossier racine"))
        self._docroot.set_text(str(site.get("docroot") or "") if site else "")
        self._docroot.set_show_apply_button(False)
        self._docroot.connect("notify::text", lambda *_: self._update_preview())
        browse = Gtk.Button(label=_("Parcourir…"))
        browse.set_valign(Gtk.Align.CENTER)
        browse.connect("clicked", lambda *_: self._on_browse())
        self._docroot.add_suffix(browse)
        identity.add(self._docroot)
        page_prefs.add(identity)

        # -- serveur et PHP ------------------------------------------------
        runtime = Adw.PreferencesGroup(
            title=_("Serveur et PHP"),
            description=_(
                "Le serveur cible suit le serveur actif. PHP 8.5 utilise php-cli, php-fpm et les extensions utiles."
            ),
        )
        server_row = Adw.ActionRow(
            title=_("Serveur cible"),
            subtitle=_("Apache (httpd) ou nginx"),
        )
        server_labels = [_("Apache (httpd)"), "nginx"]
        self._server = Gtk.DropDown.new_from_strings(server_labels)
        self._server.set_valign(Gtk.Align.CENTER)
        if default_server in self._servers:
            self._server.set_selected(self._servers.index(default_server))
        self._server.connect("notify::selected", lambda *_: self._update_preview())
        server_row.add_suffix(self._server)
        server_row.set_activatable(False)
        runtime.add(server_row)

        available_text = ", ".join(f"PHP {v}" for v in self._php_choices if v != "none")
        php_row = Adw.ActionRow(
            title=_("Version de PHP"),
            subtitle=_("Aucun") if not self._php_installed else _("Aucun, ou {versions}").format(versions=available_text),
        )
        php_labels = [_("Aucun")] + [f"PHP {v}" for v in self._php_choices if v != "none"]
        self._php = Gtk.DropDown.new_from_strings(php_labels)
        self._php.set_valign(Gtk.Align.CENTER)
        current_php = str(site.get("php") or "none") if site else "none"
        self._php.set_selected(self._php_choices.index(current_php) if current_php in self._php_choices else 0)
        self._php.connect("notify::selected", lambda *_: self._on_php_changed())
        php_row.add_suffix(self._php)
        php_row.set_activatable(False)
        runtime.add(php_row)

        pool_row = Adw.ActionRow(
            title=_("Pool PHP-FPM"),
            subtitle=_("Pool du site : socket dédié dans le dossier de la version choisie. Pool partagé : un socket commun par version."),
        )
        self._pool = Gtk.DropDown.new_from_strings(
            [_("Pool du site (socket dédié)"), _("Pool partagé")]
        )
        self._pool.set_valign(Gtk.Align.CENTER)
        if site and site.get("php_pool") == "shared":
            self._pool.set_selected(1)
        self._pool.connect("notify::selected", lambda *_: self._update_preview())
        pool_row.add_suffix(self._pool)
        pool_row.set_activatable(False)
        runtime.add(pool_row)
        page_prefs.add(runtime)

        # -- HTTPS ---------------------------------------------------------
        https = Adw.PreferencesGroup(
            title=_("HTTPS"),
            description=_(
                "Le certificat auto-signé convient aux tests locaux. La redirection HTTP vers HTTPS "
                "demande un certificat."
            ),
        )
        cert_row = Adw.ActionRow(title=_("Certificat"))
        self._cert = Gtk.DropDown.new_from_strings(
            [_("Aucun"), _("Auto-signé (tests locaux)")]
        )
        self._cert.set_valign(Gtk.Align.CENTER)
        if site and site.get("cert") == "selfsigned":
            self._cert.set_selected(1)
        self._cert.connect("notify::selected", lambda *_: self._on_cert_changed())
        cert_row.add_suffix(self._cert)
        cert_row.set_activatable(False)
        https.add(cert_row)

        self._redirect = Adw.SwitchRow(
            title=_("Redirection HTTP → HTTPS"),
            subtitle=_("Rediriger tout le trafic HTTP (port 80) vers HTTPS (port 443)."),
        )
        if site and site.get("redirect_https"):
            self._redirect.set_active(True)
        self._redirect.connect("notify::active", lambda *_: self._on_redirect_changed())
        https.add(self._redirect)
        page_prefs.add(https)

        # -- aperçu --------------------------------------------------------
        preview_group = Adw.PreferencesGroup(
            title=_("Aperçu du fichier de configuration"),
            description=_(
                "Vérifie le fichier avant de créer le site. HostDeck sauvegarde la configuration, "
                "écrit le fichier, teste la configuration, recharge le serveur et annule si le test échoue."
            ),
        )
        self._preview = Gtk.TextView()
        self._preview.set_editable(False)
        self._preview.set_cursor_visible(False)
        self._preview.set_monospace(True)
        self._preview.set_wrap_mode(Gtk.WrapMode.NONE)
        self._preview.set_left_margin(12)
        self._preview.set_right_margin(12)
        self._preview.set_top_margin(10)
        self._preview.set_bottom_margin(10)
        self._preview.add_css_class("hd-preview")
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(280)
        scroll.set_child(self._preview)
        preview_row = Adw.PreferencesRow()
        preview_row.set_activatable(False)
        preview_row.set_child(scroll)
        preview_group.add(preview_row)
        page_prefs.add(preview_group)

        content.append(page_prefs)
        toolbar.set_content(content)
        self.set_content(toolbar)

        self._on_php_changed()

    # -- logique du formulaire --------------------------------------------
    def _params(self) -> dict:
        server_index = self._server.get_selected()
        php_index = self._php.get_selected()
        pool_index = self._pool.get_selected()
        cert_index = self._cert.get_selected()
        return {
            "name": self._name.get_text(),
            "domains": self._domains.get_text(),
            "docroot": self._docroot.get_text(),
            "server": self._servers[server_index] if 0 <= server_index < len(self._servers) else "apache",
            "php": self._php_choices[php_index] if 0 <= php_index < len(self._php_choices) else "none",
            "php_pool": "site" if pool_index <= 0 else "shared",
            "redirect_https": bool(self._redirect.get_active()),
            "cert": "none" if cert_index <= 0 else "selfsigned",
            "enabled": self._enabled,
        }

    def _on_php_changed(self) -> None:
        php = self._params()["php"]
        self._pool.set_sensitive(php != "none" and self._php_installed)
        self._update_preview()

    def _on_cert_changed(self) -> None:
        cert = self._cert.get_selected()
        has_cert = cert >= 1
        self._redirect.set_sensitive(has_cert)
        if not has_cert and self._redirect.get_active():
            self._updating_redirect = True
            try:
                self._redirect.set_active(False)
            finally:
                self._updating_redirect = False
        self._update_preview()

    def _on_redirect_changed(self) -> None:
        if not self._updating_redirect:
            self._update_preview()

    def _update_preview(self) -> None:
        params = self._params()
        buf = self._preview.get_buffer()
        try:
            site = normalize_site(params)
        except SiteValidationError as exc:
            self._valid = False
            buf.set_text(_("Aperçu indisponible : {error}").format(error=exc))
            self._save_button.set_sensitive(False)
            return
        conf_state = "enabled" if site["enabled"] else "disabled"
        conf_rel = vhost_paths(site["name"])[site["server"]][conf_state]
        parts = [f"# Fichier : {conf_rel}", ""]
        parts.append(render_vhost(site))
        if site["php"] != "none":
            shared = site["php_pool"] == "shared"
            pool_rel = pool_file(site["name"], shared=shared)
            parts.append("")
            parts.append(f"; Fichier : {pool_rel}")
            parts.append(render_pool(site, shared=shared))
        buf.set_text("\n".join(parts))
        self._valid = True
        self._save_button.set_sensitive(not self._demo)

    def _on_browse(self) -> None:
        try:
            dialog = Gtk.FileDialog()
            dialog.set_title(_("Choisir le dossier racine"))

            def done(dlg, result):
                try:
                    folder = dlg.select_folder_finish(result)
                except GLib.Error:
                    return
                if folder is not None:
                    path = folder.get_path()
                    if path:
                        self._docroot.set_text(path)
                        self._update_preview()

            dialog.select_folder(self, None, done)
        except Exception as exc:
            show_message(
                self._window,
                heading=_("Sélection impossible"),
                body=str(exc),
            )

    def _on_save(self) -> None:
        if self._demo or not self._valid:
            return
        params = self._params()
        try:
            site = normalize_site(params)
        except SiteValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=str(exc))
            return
        editing = self._site is not None
        if editing:
            heading = _("Enregistrer les modifications de « {name} » ?").format(name=site["name"])
            confirm_label = _("Enregistrer")
        else:
            heading = _("Créer le site « {name} » ?").format(name=site["name"])
            confirm_label = _("Créer le site")
        conf_rel = vhost_paths(site["name"])[site["server"]]["enabled" if site["enabled"] else "disabled"]
        server_short = WEB_SERVERS[site["server"]]["short"]
        body = _(
            "HostDeck va :\n\n"
            "• sauvegarder la configuration dans {backups}\n"
            "• préparer le dossier {docroot} (propriétaire et permissions 0755, jamais 0777) et son étiquetage SELinux si actif\n"
            "• écrire de façon atomique {conf}\n"
            "• tester la configuration ({server} -t, php-fpm -t si PHP est choisi)\n"
            "• recharger {server} s'il est actif\n\n"
            "Si le test échoue, la configuration précédente est remise et rien n'est rechargé."
        ).format(
            backups=str(self._window.paths.backups_dir),
            docroot=site["docroot"],
            conf=conf_rel,
            server=server_short,
        )
        confirm_action(
            self._window,
            heading=heading,
            body=body,
            confirm_label=confirm_label,
            on_confirm=lambda: self._page.apply_from_editor(params, self),
        )


class DbLinkWindow(Adw.Window):
    """Choix d'une base existante à lier à un site, avec aperçu du bloc de config."""

    def __init__(self, page: SitesPage, *, site: dict, databases: list[dict]) -> None:
        super().__init__()
        self._page = page
        self._window = page._window
        self._site = site
        self._databases = [item for item in databases if isinstance(item, dict)]
        name = str(site.get("name") or "")
        self.set_title(_("Lier une base de données"))
        self.set_transient_for(self._window)
        self.set_modal(True)
        self.set_default_size(700, 560)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        cancel_button = Gtk.Button(label=_("Annuler"))
        cancel_button.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_button)
        self._link_button = Gtk.Button(label=_("Lier"))
        self._link_button.add_css_class("suggested-action")
        self._link_button.connect("clicked", lambda *_: self._on_link())
        header.pack_end(self._link_button)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        intro = Gtk.Label(label=_("Choisis la base à lier au site « {name} ».").format(name=name))
        intro.set_xalign(0)
        intro.set_wrap(True)
        content.append(intro)
        names = [str(item.get("database") or "") for item in self._databases]
        dropdown_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        dropdown_row.append(Gtk.Label(label=_("Base de données")))
        self._dropdown = Gtk.DropDown.new_from_strings(names)
        self._dropdown.set_hexpand(True)
        self._dropdown.connect("notify::selected", lambda *_: self._update_preview())
        dropdown_row.append(self._dropdown)
        content.append(dropdown_row)
        self._preview = Gtk.TextView()
        self._preview.set_editable(False)
        self._preview.set_cursor_visible(False)
        self._preview.set_monospace(True)
        self._preview.set_wrap_mode(Gtk.WrapMode.NONE)
        self._preview.set_left_margin(10)
        self._preview.set_right_margin(10)
        self._preview.set_top_margin(8)
        self._preview.set_bottom_margin(8)
        self._preview.add_css_class("hd-preview")
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(self._preview)
        content.append(scroll)
        copy_button = Gtk.Button(label=_("Copier le bloc de configuration"))
        copy_button.set_halign(Gtk.Align.END)
        copy_button.connect("clicked", lambda *_: self._page._on_copy_text(self._current_block()))
        content.append(copy_button)
        toolbar.set_content(content)
        self.set_content(toolbar)
        self._update_preview()

    def _current_record(self) -> dict | None:
        index = self._dropdown.get_selected()
        if 0 <= index < len(self._databases):
            return self._databases[index]
        return None

    def _current_block(self) -> str:
        record = self._current_record()
        if record is None:
            return ""
        return config_block(str(record.get("database") or ""), str(record.get("user") or ""))

    def _update_preview(self) -> None:
        record = self._current_record()
        self._link_button.set_sensitive(record is not None)
        self._preview.get_buffer().set_text(self._current_block())

    def _on_link(self) -> None:
        record = self._current_record()
        if record is None:
            return
        name = str(self._site.get("name") or "")
        database = str(record.get("database") or "")
        self.close()
        self._page._apply_db_link(name, database)
