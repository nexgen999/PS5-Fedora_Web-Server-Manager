"""Journal des commandes : lecture, filtre par résultat et par portée, détail et export .txt."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk  # noqa: E402

from hostdeck.engine.demo import demo_journal_entries  # noqa: E402
from hostdeck.engine.journal import (  # noqa: E402
    MAX_JOURNAL_BYTES,
    ROTATE_KEEP,
    JournalEntry,
    action_scope,
    format_size,
)
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import action_label, esc, format_timestamp, make_pill  # noqa: E402

FILTER_ALL = 0
FILTER_OK = 1
FILTER_FAILED = 2
SCOPE_ALL = 0


class JournalPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._entries: list[JournalEntry] = []
        self._filtered: list[JournalEntry] = []
        self._rows: list[Gtk.Widget] = []
        self._scopes: list[str] = []

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toolbar.set_margin_top(12)
        toolbar.set_margin_start(12)
        toolbar.set_margin_end(12)
        toolbar.set_margin_bottom(6)

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text(_("Rechercher une commande…"))
        self._search.set_hexpand(True)
        self._search.connect("search-changed", lambda *_: self._apply_filter())
        toolbar.append(self._search)

        self._filter = Gtk.DropDown.new_from_strings([_("Toutes"), _("Réussies"), _("Échouées")])
        self._filter.set_tooltip_text(_("Filtrer par résultat"))
        self._filter.connect("notify::selected", self._on_filter_changed)
        toolbar.append(self._filter)

        self._scope = Gtk.DropDown.new_from_strings([_("Toutes les portées")])
        self._scope.set_tooltip_text(_("Filtrer par portée"))
        self._scope.connect("notify::selected", self._on_filter_changed)
        toolbar.append(self._scope)

        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text(_("Actualiser"))
        refresh_button.connect("clicked", lambda *_: self.refresh())
        toolbar.append(refresh_button)

        export_button = Gtk.Button.new_from_icon_name("document-save-as-symbolic")
        export_button.set_tooltip_text(_("Exporter le journal"))
        export_button.connect("clicked", self._on_export)
        toolbar.append(export_button)

        self.append(toolbar)

        self._info = Gtk.Label()
        self._info.add_css_class("dim-label")
        self._info.set_halign(Gtk.Align.START)
        self._info.set_margin_start(12)
        self._info.set_margin_end(12)
        self._info.set_margin_bottom(6)
        self.append(self._info)

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)

        self._empty = Adw.StatusPage(
            icon_name="document-open-recent-symbolic",
            title=_("Aucune commande enregistrée"),
            description=_("Les actions système et les lectures apparaîtront ici après leur exécution."),
        )
        self._stack.add_named(self._empty, "empty")

        self._preferences = Adw.PreferencesPage()
        self._group = Adw.PreferencesGroup(title=_("Commandes"))
        self._preferences.add(self._group)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self._preferences)
        self._stack.add_named(scrolled, "list")

        self.append(self._stack)

    # -- données ----------------------------------------------------------
    def refresh(self) -> None:
        if self._window.demo:
            self._entries = demo_journal_entries()
        else:
            self._entries = self._window.journal.read(limit=200)
        self._refresh_scopes()
        self._refresh_info()
        self._apply_filter()

    def _refresh_scopes(self) -> None:
        selected = self._scope.get_selected()
        previous = self._scopes[selected - 1] if 0 < selected <= len(self._scopes) else None
        found = sorted({action_scope(entry.action) for entry in self._entries})
        if found != self._scopes:
            self._scopes = found
            labels = [_("Toutes les portées")] + found
            self._scope.set_model(Gtk.StringList.new(labels))
            index = SCOPE_ALL
            if previous in found:
                index = found.index(previous) + 1
            self._scope.set_selected(index)

    def _refresh_info(self) -> None:
        path: Path | None = self._window.paths.journal_user
        size = None
        try:
            if path is not None and path.exists():
                size = path.stat().st_size
        except OSError:
            size = None
        size_text = format_size(size) if size is not None else "—"
        limit_text = format_size(MAX_JOURNAL_BYTES)
        self._info.set_text(
            _("Taille du journal : {size}").format(size=size_text)
            + " · "
            + _("Rotation : à {limit} Mo, {keep} fichiers conservés").format(limit=limit_text, keep=ROTATE_KEEP)
        )

    def _on_filter_changed(self, *_args) -> None:
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = (self._search.get_text() or "").strip().lower()
        mode = self._filter.get_selected()
        selected = self._scope.get_selected()
        scope = self._scopes[selected - 1] if 0 < selected <= len(self._scopes) else None
        filtered: list[JournalEntry] = []
        for entry in self._entries:
            if mode == FILTER_OK and not entry.ok:
                continue
            if mode == FILTER_FAILED and entry.ok:
                continue
            if scope is not None and action_scope(entry.action) != scope:
                continue
            if query:
                haystack = " ".join(
                    [
                        entry.action,
                        action_label(entry.action),
                        action_scope(entry.action),
                        entry.command,
                        entry.user,
                        entry.error or "",
                    ]
                ).lower()
                if query not in haystack:
                    continue
            filtered.append(entry)
        self._filtered = filtered
        self._rebuild_rows()

    def _rebuild_rows(self) -> None:
        for row in self._rows:
            self._group.remove(row)
        self._rows.clear()
        if not self._filtered:
            if not self._entries:
                self._empty.set_title(_("Aucune commande enregistrée"))
                self._empty.set_description(_("Les actions système et les lectures apparaîtront ici après leur exécution."))
            else:
                self._empty.set_title(_("Aucun résultat"))
                self._empty.set_description(_("Aucune commande ne correspond aux filtres."))
            self._empty.set_icon_name("document-open-recent-symbolic")
            self._stack.set_visible_child_name("empty")
            return
        for entry in self._filtered:
            row = self._build_row(entry)
            self._rows.append(row)
            self._group.add(row)
        self._stack.set_visible_child_name("list")

    def _build_row(self, entry: JournalEntry) -> Adw.ExpanderRow:
        row = Adw.ExpanderRow()
        row.set_title(esc(action_label(entry.action)))
        subtitle_parts = [format_timestamp(entry.ts), action_scope(entry.action)]
        if entry.command:
            subtitle_parts.append(entry.command)
        row.set_subtitle(esc(" · ".join(subtitle_parts)))
        if entry.ok:
            row.add_suffix(make_pill(_("Réussie"), "success"))
        else:
            row.add_suffix(make_pill(_("Échouée"), "error"))

        command_row = Adw.ActionRow(title=_("Commande"), subtitle=esc(entry.command or "—"))
        command_row.set_subtitle_selectable(True)
        row.add_row(command_row)

        if entry.ok:
            result_text = _("Réussi (code {code})").format(code=entry.exit_code if entry.exit_code is not None else 0)
        else:
            code = entry.exit_code if entry.exit_code is not None else "?"
            result_text = _("Échoué (code {code})").format(code=code)
        result_row = Adw.ActionRow(title=_("Résultat"), subtitle=esc(result_text))
        row.add_row(result_row)

        if entry.error:
            error_row = Adw.ActionRow(title=_("Erreur"), subtitle=esc(entry.error))
            error_row.set_subtitle_selectable(True)
            row.add_row(error_row)

        duration = f"{entry.duration_ms} ms" if entry.duration_ms is not None else "—"
        row.add_row(Adw.ActionRow(title=_("Durée"), subtitle=esc(duration)))

        origin = _("action privilégiée (root)") if entry.privileged else _("lecture locale")
        user_text = f"{entry.user or '—'} · {origin}"
        row.add_row(Adw.ActionRow(title=_("Utilisateur"), subtitle=esc(user_text)))
        return row

    # -- export -----------------------------------------------------------
    def _on_export(self, *_args) -> None:
        try:
            if self._window.demo:
                destination = self._window.journal.export_text(self._entries)
            else:
                destination = self._window.journal.export_text(self._filtered if self._filtered else None)
            size = destination.stat().st_size
        except OSError as exc:
            self._window.toast(_("Export impossible : {error}").format(error=str(exc)))
            return
        self._window.toast(
            _("Journal exporté vers {path} ({size})").format(path=str(destination), size=format_size(size))
        )
