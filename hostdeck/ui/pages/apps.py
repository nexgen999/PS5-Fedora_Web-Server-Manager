"""Page Applications : catalogue WordPress et h5ai, installation et liens."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from hostdeck.engine.apps import (  # noqa: E402
    AppValidationError,
    H5AI_VIEW_MODES,
    demo_apps,
    normalize_h5ai,
    normalize_wordpress,
)
from hostdeck.engine.demo import DEMO_WARNING  # noqa: E402
from hostdeck.engine.runner import Result, Runner  # noqa: E402
from hostdeck.i18n import N_, _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    make_info_row,
    make_pill,
    show_message,
)

VIEW_LABELS = {
    "details": N_("Liste détaillée"),
    "grid": N_("Grille"),
    "icons": N_("Icônes"),
}
NEW_SITE = "new"


class AppsPage(Gtk.Box):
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
            self._apply(demo_apps(self._window.paths))
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        from hostdeck.engine.apps import collect_apps

        data = None
        error = None
        try:
            data = collect_apps(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les applications : {error}").format(error=error or "?"))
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
        self._add_group(self._build_catalog_group(data))
        self._add_group(self._build_wordpress_group(data))
        self._add_group(self._build_h5ai_group(data))
        for app in data.get("apps", []):
            self._add_group(self._build_app_group(app))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        texts: list[str] = []
        for code, text in (
            ("apps_unreadable", _("Le fichier des applications gérées n'est pas lisible.")),
            ("apps_list_failed", _("Impossible de lire les applications.")),
            ("systemd_status_failed", _("Impossible de lire l'état des services.")),
        ):
            if code in warnings:
                texts.append(text)
        if not data.get("systemd", False):
            texts.append(_("systemd est indisponible : les installations sont désactivées."))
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

    def _site_choices(self, data: dict) -> list[tuple[str, str]]:
        choices: list[tuple[str, str]] = [(NEW_SITE, _("Nouveau site"))]
        for site in data.get("sites", []):
            name = str(site.get("name") or "")
            if name:
                choices.append((name, name))
        return choices

    def _combo_row(self, title: str, labels: list[str]) -> Adw.ComboRow:
        row = Adw.ComboRow(title=title)
        row.set_model(Gtk.StringList.new(labels))
        row.set_selected(0)
        return row

    # -- groupes ----------------------------------------------------------
    def _build_catalog_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Catalogue"))
        group.set_description(
            _(
                "Deux applications prêtes à installer : WordPress (blog et site) et h5ai "
                "(index de fichiers téléchargeables). Les téléchargements passent par curl, sans shell."
            )
        )
        group.add(
            make_info_row(
                "WordPress",
                _("Archive officielle https://wordpress.org/latest.tar.gz, wp-config.php avec clés de sécurité et base MariaDB liée."),
            )
        )
        group.add(
            make_info_row(
                "h5ai",
                _("Dernière version publiée sur GitHub, dossier téléchargeable en lecture seule par défaut."),
            )
        )
        return group

    def _build_wordpress_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Installer WordPress"))
        group.set_description(
            _(
                "Le dossier racine du site doit être vide, sauf si tu confirmes l'écrasement : "
                "son contenu est alors sauvegardé avant remplacement. Le site passe en HTTPS avec "
                "redirection si un certificat existe (ou si le nouveau site en reçoit un)."
            )
        )
        self._wp_choices = self._site_choices(data)
        self._wp_site = self._combo_row(_("Site cible"), [label for _value, label in self._wp_choices])
        self._wp_site.connect("notify::selected", self._on_wp_target_changed)
        group.add(self._wp_site)

        self._wp_name = Adw.EntryRow(title=_("Nom du nouveau site"))
        self._wp_name.set_show_apply_button(False)
        group.add(self._wp_name)
        self._wp_domains = Adw.EntryRow(title=_("Domaines du nouveau site (séparés par des virgules)"))
        self._wp_domains.set_show_apply_button(False)
        group.add(self._wp_domains)
        self._wp_docroot = Adw.EntryRow(title=_("Dossier racine (vide = /srv/www/hostdeck/nom)"))
        self._wp_docroot.set_show_apply_button(False)
        group.add(self._wp_docroot)

        self._wp_title = Adw.EntryRow(title=_("Titre du site (vide = nom du site)"))
        self._wp_title.set_show_apply_button(False)
        group.add(self._wp_title)
        self._wp_email = Adw.EntryRow(title=_("E-mail administrateur (vide = admin@domaine)"))
        self._wp_email.set_show_apply_button(False)
        group.add(self._wp_email)
        self._wp_overwrite = Adw.SwitchRow(title=_("Autoriser l'écrasement du dossier non vide"))
        self._wp_overwrite.set_subtitle(_("Sauvegarde préalable du contenu dans /etc/hostdeck/backups/"))
        group.add(self._wp_overwrite)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(self._make_button(_("Installer WordPress"), "suggested-action", self._on_wordpress))
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        self._on_wp_target_changed()
        return group

    def _build_h5ai_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Installer h5ai"))
        group.set_description(
            _(
                "h5ai est installé dans un sous-dossier téléchargeable du site choisi. "
                "Le dossier est protégé en écriture (0444/0555) sauf si tu autorises l'écriture."
            )
        )
        self._h5_choices = self._site_choices(data)
        self._h5_site = self._combo_row(_("Site cible"), [label for _value, label in self._h5_choices])
        self._h5_site.connect("notify::selected", self._on_h5_target_changed)
        group.add(self._h5_site)

        self._h5_name = Adw.EntryRow(title=_("Nom du nouveau site"))
        self._h5_name.set_show_apply_button(False)
        group.add(self._h5_name)
        self._h5_domains = Adw.EntryRow(title=_("Domaines du nouveau site (séparés par des virgules)"))
        self._h5_domains.set_show_apply_button(False)
        group.add(self._h5_domains)

        self._h5_folder = Adw.EntryRow(title=_("Dossier téléchargeable"))
        self._h5_folder.set_text("files")
        self._h5_folder.set_show_apply_button(False)
        group.add(self._h5_folder)
        self._h5_title = Adw.EntryRow(title=_("Titre affiché"))
        self._h5_title.set_show_apply_button(False)
        group.add(self._h5_title)
        self._h5_view = self._combo_row(
            _("Affichage des fichiers"),
            [_(VIEW_LABELS[mode]) for mode in H5AI_VIEW_MODES],
        )
        group.add(self._h5_view)
        self._h5_overwrite = Adw.SwitchRow(title=_("Autoriser l'écrasement du dossier non vide"))
        self._h5_overwrite.set_subtitle(_("Sauvegarde préalable du contenu dans /etc/hostdeck/backups/"))
        group.add(self._h5_overwrite)
        self._h5_writable = Adw.SwitchRow(title=_("Autoriser l'écriture dans le dossier"))
        self._h5_writable.set_subtitle(_("Désactivé : fichiers 0444 et dossiers 0555"))
        group.add(self._h5_writable)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(self._make_button(_("Installer h5ai"), "suggested-action", self._on_h5ai))
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        self._on_h5_target_changed()
        return group

    def _build_app_group(self, app: dict) -> Adw.PreferencesGroup:
        kind = str(app.get("app") or "")
        site = str(app.get("site") or "")
        title = f"WordPress · {site}" if kind == "wordpress" else f"h5ai · {site}/{app.get('folder', '')}"
        group = Adw.PreferencesGroup(title=title)
        group.set_description(
            _("Installé le {date} · version {version}").format(
                date=app.get("created_at") or "—", version=app.get("version") or "—"
            )
        )
        url = str(app.get("url") or "")
        group.add(make_info_row(_("Lien"), url))
        if kind == "wordpress":
            admin_url = str(app.get("admin_url") or "")
            group.add(make_info_row(_("Administration"), admin_url))
            group.add(
                make_info_row(
                    _("Base de données"),
                    _("Base « {database} » · utilisateur {user} · préfixe {prefix}").format(
                        database=app.get("database") or "—",
                        user=app.get("db_user") or "—",
                        prefix=app.get("table_prefix") or "—",
                    ),
                )
            )
            group.add(
                make_info_row(
                    _("Mot de passe admin"),
                    _("Affiché une seule fois · secret root en 0600 : {path}").format(
                        path=app.get("secret_path") or "—"
                    ),
                )
            )
            if not app.get("admin_created"):
                group.add(
                    make_info_row(
                        _("Administration à terminer"),
                        _("Le compte admin n'a pas pu être créé automatiquement : termine l'installation depuis le lien d'administration."),
                    )
                )
            pill_text, pill_style = _("Installé"), "success"
        else:
            group.add(make_info_row(_("Dossier"), str(app.get("path") or "")))
            read_only = not bool(app.get("writable"))
            pill_text = _("Lecture seule") if read_only else _("Écriture autorisée")
            pill_style = "dim-label" if read_only else "warning"
        pill = make_pill(pill_text, pill_style)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(
            self._make_button(_("Copier le lien"), None, lambda text=url: self._copy(text, _("Lien copié dans le presse-papiers.")))
        )
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        pill.set_halign(Gtk.Align.START)
        group.add(pill)
        return group

    # -- formulaire -------------------------------------------------------
    def _selected_value(self, combo, choices: list[tuple[str, str]]) -> str:
        index = combo.get_selected()
        if index is None or index < 0 or index >= len(choices):
            return choices[0][0] if choices else NEW_SITE
        return choices[index][0]

    def _on_wp_target_changed(self, *_args) -> None:
        if not hasattr(self, "_wp_name"):
            return
        is_new = self._selected_value(self._wp_site, self._wp_choices) == NEW_SITE
        for widget in (self._wp_name, self._wp_domains, self._wp_docroot):
            widget.set_visible(is_new)

    def _on_h5_target_changed(self, *_args) -> None:
        if not hasattr(self, "_h5_name"):
            return
        is_new = self._selected_value(self._h5_site, self._h5_choices) == NEW_SITE
        for widget in (self._h5_name, self._h5_domains):
            widget.set_visible(is_new)

    def _copy(self, text: str, message: str) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
            self._window.toast(message)
        except Exception as exc:
            show_message(
                self._window,
                heading=error_title("internal_error"),
                body=_("Copie impossible : {error}").format(error=exc),
            )

    # -- actions ----------------------------------------------------------
    def _run_action(self, busy_text: str, work, on_done=None) -> None:
        if self._busy:
            return
        self._busy = True
        self._banner.set_title(busy_text)
        self._banner.set_revealed(True)
        self._update_buttons()

        def thread_main() -> None:
            try:
                result = work()
            except Exception as exc:  # défensif
                result = Result(False, code="internal_error", message=str(exc))
            GLib.idle_add(self._action_finished, result, on_done)

        threading.Thread(target=thread_main, daemon=True).start()

    def _action_finished(self, result: Result, on_done=None) -> bool:
        self._busy = False
        if result.ok:
            if on_done is not None:
                on_done(result)
        else:
            show_message(self._window, heading=error_title(result.code), body=esc(result.message))
        self.refresh()
        return False

    def _build_wp_params(self) -> dict | None:
        value = self._selected_value(self._wp_site, self._wp_choices)
        params = {
            "site": self._wp_name.get_text().strip() if value == NEW_SITE else value,
            "create": value == NEW_SITE,
            "domains": self._wp_domains.get_text(),
            "docroot": self._wp_docroot.get_text().strip(),
            "title": self._wp_title.get_text().strip(),
            "admin_email": self._wp_email.get_text().strip(),
            "allow_overwrite": self._wp_overwrite.get_active(),
        }
        try:
            clean = normalize_wordpress(params)
        except AppValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return None
        params["site"] = clean["site"]
        params["allow_overwrite"] = clean["allow_overwrite"]
        return params

    def _on_wordpress(self) -> None:
        params = self._build_wp_params()
        if params is None:
            return
        target = params["site"]
        body = _(
            "HostDeck va créer ou mettre à jour le site « {site} » (PHP actif), télécharger "
            "https://wordpress.org/latest.tar.gz avec curl, vérifier l'archive, l'extraire dans le "
            "dossier racine, créer ou réutiliser la base MariaDB liée, générer wp-config.php avec "
            "des clés de sécurité et un préfixe de table aléatoire, puis appliquer les permissions "
            "0644/0755 et le propriétaire apache."
        ).format(site=target)
        if params["allow_overwrite"]:
            body += " " + _("Le contenu actuel du dossier sera sauvegardé avant remplacement.")
        confirm_action(
            self._window,
            heading=_("Installer WordPress ?"),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=lambda p=params: self._do_wordpress(p),
            destructive=bool(params["allow_overwrite"]),
        )

    def _do_wordpress(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("apps.install_wordpress", params, timeout=320)

        def done(result: Result) -> None:
            data = result.data
            lines = [
                _("Site : {url}").format(url=data.get("url") or ""),
                _("Administration : {url}").format(url=data.get("admin_url") or ""),
                _("Utilisateur : {user}").format(user=data.get("admin_user") or ""),
                _("Mot de passe : {password}").format(password=data.get("admin_password") or ""),
            ]
            if data.get("database"):
                lines.append(
                    _("Base : {database} · utilisateur {user}").format(
                        database=data.get("database") or "", user=data.get("db_user") or ""
                    )
                )
            if data.get("content_backup"):
                lines.append(_("Sauvegarde du dossier : {name}").format(name=data.get("content_backup") or ""))
            if "web_user_missing" in (data.get("warnings") or []):
                lines.append(_("Avertissement : le compte apache est absent, le propriétaire n'a pas été changé."))
            if not data.get("admin_created"):
                lines.append(
                    _("Le compte admin n'a pas été créé automatiquement : termine l'installation depuis le lien d'administration.")
                )
            lines.append(_("Ce mot de passe est affiché une seule fois. Il est enregistré en 0600 dans /etc/hostdeck/secrets/."))
            dialog = Adw.AlertDialog(
                heading=_("WordPress est installé"),
                body="\n".join(lines),
            )
            password = str(data.get("admin_password") or "")
            dialog.add_response("close", _("Fermer"))
            dialog.add_response("copy", _("Copier le mot de passe"))
            dialog.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("copy")
            dialog.set_close_response("close")
            dialog.connect(
                "response",
                lambda _d, response: self._copy(password, _("Mot de passe copié dans le presse-papiers."))
                if response == "copy"
                else None,
            )
            dialog.present(self._window)

        self._run_action(_("Installation de WordPress…"), work, done)

    def _build_h5_params(self) -> dict | None:
        value = self._selected_value(self._h5_site, self._h5_choices)
        view_index = self._h5_view.get_selected()
        view = H5AI_VIEW_MODES[view_index] if view_index is not None and 0 <= view_index < len(H5AI_VIEW_MODES) else H5AI_VIEW_MODES[0]
        params = {
            "site": self._h5_name.get_text().strip() if value == NEW_SITE else value,
            "create": value == NEW_SITE,
            "domains": self._h5_domains.get_text(),
            "folder": self._h5_folder.get_text().strip(),
            "title": self._h5_title.get_text().strip(),
            "view": view,
            "allow_overwrite": self._h5_overwrite.get_active(),
            "writable": self._h5_writable.get_active(),
        }
        try:
            clean = normalize_h5ai(params)
        except AppValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return None
        params["site"] = clean["site"]
        params["folder"] = clean["folder"]
        params["allow_overwrite"] = clean["allow_overwrite"]
        params["writable"] = clean["writable"]
        return params

    def _on_h5ai(self) -> None:
        params = self._build_h5_params()
        if params is None:
            return
        body = _(
            "HostDeck va créer ou mettre à jour le site « {site} » (PHP actif), télécharger la "
            "dernière version de h5ai avec curl, vérifier l'archive zip, l'installer dans le dossier "
            "« {folder} », écrire la configuration minimale (titre et affichage des fichiers), puis "
            "protéger le dossier en écriture sauf si tu l'autorises."
        ).format(site=params["site"], folder=params["folder"])
        if params["allow_overwrite"]:
            body += " " + _("Le contenu actuel du dossier sera sauvegardé avant remplacement.")
        confirm_action(
            self._window,
            heading=_("Installer h5ai ?"),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=lambda p=params: self._do_h5ai(p),
            destructive=bool(params["allow_overwrite"]),
        )

    def _do_h5ai(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("apps.install_h5ai", params, timeout=320)

        def done(result: Result) -> None:
            data = result.data
            lines = [
                _("Lien : {url}").format(url=data.get("url") or ""),
                _("Version : {version}").format(version=data.get("version") or ""),
                _("Dossier : {path}").format(path=data.get("path") or ""),
                _("Lecture seule") if not data.get("writable") else _("Écriture autorisée"),
            ]
            if data.get("content_backup"):
                lines.append(_("Sauvegarde du dossier : {name}").format(name=data.get("content_backup") or ""))
            if "web_user_missing" in (data.get("warnings") or []):
                lines.append(_("Avertissement : le compte apache est absent, le propriétaire n'a pas été changé."))
            show_message(self._window, heading=_("h5ai est installé"), body="\n".join(lines))

        self._run_action(_("Installation de h5ai…"), work, done)
