"""Page Bases de données : MariaDB, bases, utilisateurs, sauvegardes et secrets."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from hostdeck.engine.databases import (  # noqa: E402
    MARIADB_PACKAGES,
    DbValidationError,
    collect_databases,
    config_block,
    demo_databases,
    format_bytes,
    normalize_database,
)
from hostdeck.engine.demo import DEMO_WARNING  # noqa: E402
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


class DatabasesPage(Gtk.Box):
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
            self._apply(demo_databases(self._window.paths))
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_databases(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les bases de données : {error}").format(error=error or "?"))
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
        self._add_group(self._build_create_group(data))
        for record in data.get("databases", []):
            self._add_group(self._build_database_group(record, data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        texts: list[str] = []
        for code, text in (
            ("db_unreadable", _("Le fichier des bases gérées n'est pas lisible.")),
            ("db_list_failed", _("Impossible de lire les bases de données.")),
            ("systemd_status_failed", _("Impossible de lire l'état des services.")),
        ):
            if code in warnings:
                texts.append(text)
        if not data.get("systemd", False):
            texts.append(_("systemd est indisponible : les actions sur MariaDB sont désactivées."))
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
        group = Adw.PreferencesGroup(title=_("MariaDB"))
        group.set_description(
            _("L'accès root passe uniquement par le socket Unix, sans mot de passe root enregistré. Les mots de passe des bases sont générés par HostDeck et stockés en 0600 dans /etc/hostdeck/secrets/.")
        )
        installed = bool(data.get("installed"))
        active = bool(data.get("active"))
        status_row = Adw.ActionRow(
            title="MariaDB",
            subtitle=esc(_("Unité : mariadb.service · paquets : {packages}").format(packages=" ".join(MARIADB_PACKAGES))),
        )
        if not installed:
            text, style = _("Non installé"), "dim-label"
        elif active:
            text, style = _("Actif"), "success"
        else:
            text, style = _("Installé, arrêté"), "warning"
        status_row.add_suffix(make_pill(text, style))
        status_row.set_activatable(False)
        group.add(status_row)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_top(9)
        actions.set_margin_bottom(9)
        actions.set_margin_start(12)
        actions.set_margin_end(12)
        if not installed:
            actions.append(
                self._make_button(_("Installer MariaDB"), "suggested-action", self._on_install)
            )
        else:
            if not active:
                actions.append(
                    self._make_button(_("Démarrer MariaDB"), "suggested-action", self._on_start)
                )
            actions.append(
                self._make_button(_("Premier durcissement"), None, self._on_harden)
            )
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(actions)
        group.add(row)
        return group

    def _build_create_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Créer une base de données"))
        group.set_description(
            _("Une base avec un utilisateur dédié et un mot de passe généré (charset utf8mb4). Le mot de passe s'affiche une seule fois et est enregistré dans un fichier root en 0600 sous /etc/hostdeck/secrets/.")
        )
        self._db_entry = Adw.EntryRow(title=_("Nom de la base"))
        self._db_entry.set_show_apply_button(False)
        group.add(self._db_entry)
        self._user_entry = Adw.EntryRow(title=_("Utilisateur dédié"))
        self._user_entry.set_show_apply_button(False)
        self._user_entry.set_text("")
        group.add(self._user_entry)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(
            self._make_button(_("Créer la base"), "suggested-action", self._on_create)
        )
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        return group

    def _build_database_group(self, record: dict, data: dict) -> Adw.PreferencesGroup:
        name = str(record.get("database") or "")
        user = str(record.get("user") or "")
        site = record.get("site")
        group = Adw.PreferencesGroup(title=name)
        group.set_description(
            _("Charset {charset} · créée le {date}").format(
                charset=record.get("charset") or "utf8mb4",
                date=record.get("created_at") or "—",
            )
        )
        group.add(make_info_row(_("Utilisateur dédié"), user))
        group.add(make_info_row(_("Hôte"), "localhost"))
        if site:
            group.add(make_info_row(_("Site lié"), str(site)))
        else:
            group.add(make_info_row(_("Site lié"), _("Aucun")))

        preview = Gtk.TextView()
        preview.set_editable(False)
        preview.set_cursor_visible(False)
        preview.set_monospace(True)
        preview.set_wrap_mode(Gtk.WrapMode.NONE)
        preview.set_left_margin(10)
        preview.set_right_margin(10)
        preview.set_top_margin(8)
        preview.set_bottom_margin(8)
        preview.get_buffer().set_text(config_block(name, user))
        preview.add_css_class("hd-preview")
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroll.set_min_content_height(150)
        scroll.set_child(preview)
        preview_row = Adw.PreferencesRow()
        preview_row.set_activatable(False)
        preview_row.set_child(scroll)
        group.add(preview_row)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(
            self._make_button(
                _("Copier le bloc de configuration"), None, lambda n=name, u=user: self._on_copy(config_block(n, u))
            )
        )
        buttons.append(
            self._make_button(
                _("Sauvegarder"), None, lambda r=record: self._on_dump(r)
            )
        )
        buttons.append(
            self._make_button(
                _("Supprimer"),
                "destructive-action",
                lambda r=record: self._on_drop(r),
            )
        )
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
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

    def _on_copy(self, text: str) -> None:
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

    # -- installation / démarrage ----------------------------------------
    def _on_install(self) -> None:
        packages = " ".join(MARIADB_PACKAGES)
        body = _("HostDeck va sauvegarder la configuration, exécuter dnf install -y {packages}, vérifier le client MariaDB puis activer et démarrer le service mariadb (systemctl enable --now mariadb).").format(packages=packages)
        confirm_action(
            self._window,
            heading=_("Installer MariaDB ?"),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=self._do_install,
        )

    def _do_install(self) -> None:
        def work():
            result = self._window.runner.call("db.install", {}, timeout=960)
            if not result.ok:
                return result, None
            if result.data.get("note") == "already_active":
                message = _("MariaDB est installé et déjà actif.")
            else:
                message = _("MariaDB est installé et démarré.")
            return result, message

        self._run_action(_("Installation de MariaDB…"), work)

    def _on_start(self) -> None:
        body = _("HostDeck va exécuter : systemctl enable --now mariadb.")
        confirm_action(
            self._window,
            heading=_("Démarrer MariaDB ?"),
            body=body,
            confirm_label=_("Démarrer"),
            on_confirm=self._do_start,
        )

    def _do_start(self) -> None:
        def work():
            result = self._window.runner.call("db.start", {}, timeout=120)
            if not result.ok:
                return result, None
            if result.data.get("note") == "already_active":
                message = _("MariaDB est déjà actif.")
            else:
                message = _("MariaDB est démarré.")
            return result, message

        self._run_action(_("Démarrage de MariaDB…"), work)

    # -- durcissement ----------------------------------------------------
    def _on_harden(self) -> None:
        body = _("HostDeck va sauvegarder la configuration puis exécuter une série de requêtes SQL fixes : suppression des comptes anonymes, suppression de la base test, suppression des accès root depuis un autre hôte que localhost et accès root par socket Unix uniquement. Aucun mot de passe root n'est demandé ni enregistré.")
        confirm_action(
            self._window,
            heading=_("Premier durcissement de MariaDB ?"),
            body=body,
            confirm_label=_("Durcir"),
            on_confirm=self._do_harden,
        )

    def _do_harden(self) -> None:
        def work():
            result = self._window.runner.call("db.harden", {}, timeout=120)
            if not result.ok:
                return result, None
            return result, _("MariaDB durci : comptes anonymes et base test supprimés, root limité à localhost.")

        self._run_action(_("Durcissement de MariaDB…"), work)

    # -- création --------------------------------------------------------
    def _on_create(self) -> None:
        params = {"database": self._db_entry.get_text().strip(), "user": self._user_entry.get_text().strip()}
        if not params["user"]:
            params["user"] = params["database"]
        try:
            clean = normalize_database(params)
        except DbValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=str(exc))
            return
        body = _("HostDeck va sauvegarder la configuration puis exécuter des requêtes SQL fixes : CREATE DATABASE {database} CHARACTER SET utf8mb4, CREATE USER ''{user}''@''localhost'' avec un mot de passe généré, GRANT ALL PRIVILEGES ON {database}.*. Le mot de passe sera affiché une seule fois et enregistré dans /etc/hostdeck/secrets/{database}.txt (0600, root).").format(database=clean["database"], user=clean["user"])
        confirm_action(
            self._window,
            heading=_("Créer la base « {database} » ?").format(database=clean["database"]),
            body=body,
            confirm_label=_("Créer la base"),
            on_confirm=lambda: self._do_create(clean),
        )
        self._pending_entries = clean

    def _do_create(self, clean: dict) -> None:
        def work():
            result = self._window.runner.call(
                "db.create",
                {"database": clean["database"], "user": clean["user"]},
                timeout=180,
            )
            return result, None

        def done(result: Result) -> None:
            self._db_entry.set_text("")
            self._user_entry.set_text("")
            self._show_secret(result.data)

        self._run_action(
            _("Création de la base {database}…").format(database=clean["database"]),
            work,
            on_done=done,
        )

    def _show_secret(self, data: dict) -> None:
        database = str(data.get("database") or "")
        user = str(data.get("user") or "")
        password = str(data.get("password") or "")
        secret_path = str(data.get("secret_path") or "/etc/hostdeck/secrets/")
        body = _("Base : {database} — Utilisateur : {user} — Hôte : localhost — Mot de passe : {password} — Ce mot de passe s'affiche une seule fois. Il est aussi enregistré dans {path} (root, 0600).").format(database=database, user=user, password=password, path=secret_path)
        dialog = Adw.AlertDialog(
            heading=_("Mot de passe de la base « {database} »").format(database=database),
            body=body,
        )
        dialog.add_response("copy", _("Copier le mot de passe"))
        dialog.add_response("close", _("Fermer"))
        dialog.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("copy")
        dialog.set_close_response("close")

        def on_response(_dialog, response: str) -> None:
            if response == "copy":
                try:
                    display = Gdk.Display.get_default()
                    if display is not None:
                        display.get_clipboard().set(password)
                    self._window.toast(_("Mot de passe copié dans le presse-papiers."))
                except Exception as exc:
                    show_message(
                        self._window,
                        heading=error_title("internal_error"),
                        body=_("Copie impossible : {error}").format(error=exc),
                    )

        dialog.connect("response", on_response)
        dialog.present(self._window)
        self.refresh()

    # -- sauvegarde / suppression ----------------------------------------
    def _on_dump(self, record: dict) -> None:
        name = str(record.get("database") or "")
        body = _("HostDeck va exécuter mariadb-dump pour la base « {database} » vers /var/backups/hostdeck/ (fichier horodaté en 0600). La taille du fichier sera affichée.").format(database=name)
        confirm_action(
            self._window,
            heading=_("Sauvegarder la base « {database} » ?").format(database=name),
            body=body,
            confirm_label=_("Sauvegarder"),
            on_confirm=lambda: self._do_dump(name),
        )

    def _do_dump(self, name: str) -> None:
        def work():
            result = self._window.runner.call("db.dump", {"database": name}, timeout=620)
            if not result.ok:
                return result, None
            size = format_bytes(int(result.data.get("size") or 0))
            message = _("Base « {database} » sauvegardée : {file} ({size}).").format(
                database=name, file=result.data.get("file") or "", size=size
            )
            return result, message

        self._run_action(_("Sauvegarde de la base {database}…").format(database=name), work)

    def _on_drop(self, record: dict) -> None:
        name = str(record.get("database") or "")
        body = _("HostDeck va d'abord exécuter mariadb-dump vers /var/backups/hostdeck/ (sauvegarde obligatoire), puis supprimer la base « {database} » et son utilisateur « {user} »@localhost. Si la sauvegarde échoue, la base n'est pas supprimée. Le fichier de secret est retiré.").format(database=name, user=record.get("user") or "")
        confirm_action(
            self._window,
            heading=_("Supprimer la base « {database} » ?").format(database=name),
            body=body,
            confirm_label=_("Supprimer"),
            destructive=True,
            on_confirm=lambda: self._do_drop(name),
        )

    def _do_drop(self, name: str) -> None:
        def work():
            result = self._window.runner.call("db.drop", {"database": name}, timeout=620)
            if not result.ok:
                return result, None
            size = format_bytes(int(result.data.get("size") or 0))
            message = _("Base « {database} » supprimée. Sauvegarde : {file} ({size}).").format(
                database=name, file=result.data.get("dump") or "", size=size
            )
            return result, message

        self._run_action(_("Suppression de la base {database}…").format(database=name), work)
