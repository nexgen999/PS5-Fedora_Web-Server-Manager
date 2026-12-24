"""Journal des commandes : lecture, filtre, détail et export."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk  # noqa: E402

from hostdeck.engine.demo import demo_journal_entries  # noqa: E402
from hostdeck.engine.journal import JournalEntry, now_iso  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import action_label, esc, format_timestamp, make_pill  # noqa: E402

FILTER_ALL = 0
FILTER_OK = 1
FILTER_FAILED = 2


class JournalPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._entries: list[JournalEntry] = []
        self._filtered: list[JournalEntry] = []
        self._rows: list[Gtk.Widget] = []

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

        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text(_("Actualiser"))
        refresh_button.connect("clicked", lambda *_: self.refresh())
        toolbar.append(refresh_button)

        export_button = Gtk.Button.new_from_icon_name("document-save-as-symbolic")
        export_button.set_tooltip_text(_("Exporter le journal"))
        export_button.connect("clicked", self._on_export)
        toolbar.append(export_button)

        self.append(toolbar)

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
        self._apply_filter()

    def _on_filter_changed(self, *_args) -> None:
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = (self._search.get_text() or "").strip().lower()
        mode = self._filter.get_selected()
        filtered: list[JournalEntry] = []
        for entry in self._entries:
            if mode == FILTER_OK and not entry.ok:
                continue
            if mode == FILTER_FAILED and entry.ok:
                continue
            if query:
                haystack = " ".join(
                    [entry.action, action_label(entry.action), entry.command, entry.user, entry.error or ""]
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
        subtitle_parts = [format_timestamp(entry.ts)]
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
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                destination: Path = self._window.paths.exports_dir / f"journal-{stamp}.json"
                destination.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "application": "HostDeck",
                    "exported_at": now_iso(),
                    "demo": True,
                    "entries": [entry.to_dict() for entry in reversed(self._entries)],
                }
                destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                destination = self._window.journal.export()
        except OSError as exc:
            self._window.toast(_("Export impossible : {error}").format(error=str(exc)))
            return
        self._window.toast(_("Journal exporté vers {path}").format(path=str(destination)))
