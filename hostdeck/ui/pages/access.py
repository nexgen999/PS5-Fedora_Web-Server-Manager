"""Page Accès et domaines : DDNS (changeip.com ou URL personnalisée) et certificats Let's Encrypt."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from hostdeck.engine.domains import (  # noqa: E402
    DDNS_PROVIDER_LABELS,
    DDNS_PROVIDERS,
    DomainValidationError,
    collect_access,
    demo_access,
    format_days_left,
    normalize_ddns,
)
from hostdeck.engine.demo import DEMO_WARNING  # noqa: E402
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    format_timestamp,
    make_info_row,
    make_pill,
    show_message,
)

CERT_LABELS = {
    "none": "Aucun",
    "selfsigned": "Auto-signé",
    "letsencrypt": "Let's Encrypt",
}


class AccessPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons_meta: list[tuple[Gtk.Button, bool]] = []
        self._groups: list[Adw.PreferencesGroup] = []

        self._banner = Adw.Banner(title="")
        self._banner.set_revealed(False)
        self._preferences = Adw.PreferencesPage()
        self._preferences.set_vexpand(True)
        self._preferences.set_hexpand(True)
        self.append(self._banner)
        self.append(self._preferences)

        # Champs DDNS persistants entre deux rafraîchissements.
        self._provider = "changeip"
        self._hostname = ""
        self._username = ""
        self._interface = ""
        self._url_template = ""
        self._check_url = ""
        self._email = ""
        self._provider_row: Adw.ComboRow | None = None
        self._hostname_row: Adw.EntryRow | None = None
        self._username_row: Adw.EntryRow | None = None
        self._password_row: Adw.PasswordEntryRow | None = None
        self._interface_row: Adw.EntryRow | None = None
        self._template_row: Adw.EntryRow | None = None
        self._check_row: Adw.EntryRow | None = None
        self._email_row: Adw.EntryRow | None = None

    # -- chargement -------------------------------------------------------

    def refresh(self) -> None:
        if self._busy or self._loading:
            return
        if self._window.demo:
            self._apply(demo_access(self._window.paths))
            return
        self._loading = True
        self._update_buttons()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        data = None
        error = None
        try:
            data = collect_access(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les domaines et certificats : {error}").format(error=error or "?"))
            self._banner.set_revealed(True)
            self._clear_groups()
            self._update_buttons()
            return False
        self._apply(data)
        return False

    # -- rendu ------------------------------------------------------------

    def _clear_groups(self) -> None:
        for group in self._groups:
            self._preferences.remove(group)
        self._groups.clear()
        self._buttons_meta.clear()
        self._provider_row = None
        self._hostname_row = None
        self._username_row = None
        self._password_row = None
        self._interface_row = None
        self._template_row = None
        self._check_row = None
        self._email_row = None

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self._groups.append(group)
        self._preferences.add(group)

    def _apply(self, data: dict) -> None:
        self._data = data
        self._clear_groups()
        self._update_banner(data)
        self._populate_fields(data)
        self._add_group(self._build_ddns_group(data))
        self._add_group(self._build_le_group(data))
        for site in data.get("sites", []):
            self._add_group(self._build_site_cert_group(site, data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        if DEMO_WARNING in warnings:
            self._banner.set_title(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
            self._banner.set_revealed(True)
            return
        texts: list[str] = []
        for code, text in (
            ("ddns_list_failed", _("Impossible de lire la configuration DDNS.")),
            ("cert_list_failed", _("Impossible de lire les certificats.")),
            ("systemd_status_failed", _("Impossible de lire l'état des services.")),
        ):
            if code in warnings:
                texts.append(text)
        if not data.get("systemd", False):
            texts.append(_("systemd est indisponible : le service DDNS automatique et les minuteurs sont désactivés."))
        if texts:
            self._banner.set_title(" ".join(texts))
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _can_act(self, data: dict | None, *, need_systemd: bool = False) -> bool:
        if data is None or self._window.demo or self._busy or self._loading:
            return False
        if need_systemd:
            return bool(data.get("systemd", False))
        return True

    def _update_buttons(self) -> None:
        for button, need_systemd in self._buttons_meta:
            button.set_sensitive(self._can_act(self._data, need_systemd=need_systemd))

    def _make_button(self, label: str, style: str | None, callback, *, need_systemd: bool = False) -> Gtk.Button:
        button = Gtk.Button(label=label)
        if style:
            button.add_css_class(style)
        button.connect("clicked", lambda *_args: callback())
        self._buttons_meta.append((button, need_systemd))
        return button

    def _populate_fields(self, data: dict) -> None:
        ddns = data.get("ddns") or {}
        config = ddns.get("config") or {}
        self._provider = str(config.get("provider") or self._provider or "changeip")
        if self._provider not in DDNS_PROVIDERS:
            self._provider = "changeip"
        if config:
            self._hostname = str(config.get("hostname") or "")
            self._username = str(config.get("username") or "")
            self._interface = str(config.get("interface") or "")
            self._url_template = str(config.get("url_template") or "")
            self._check_url = str(config.get("check_url") or "")
        self._password_row = None

    def _provider_changed(self, row, _pspec=None) -> None:
        index = row.get_selected()
        self._provider = DDNS_PROVIDERS[index] if 0 <= index < len(DDNS_PROVIDERS) else "changeip"
        custom = self._provider == "custom"
        if self._template_row is not None:
            self._template_row.set_visible(custom)
        if self._check_row is not None:
            self._check_row.set_visible(custom)

    # -- groupe DDNS ------------------------------------------------------

    def _build_ddns_group(self, data: dict) -> Adw.PreferencesGroup:
        ddns = data.get("ddns") or {}
        units = data.get("units") or {}
        group = Adw.PreferencesGroup(title=_("DDNS (nom de domaine dynamique)"))
        group.set_description(
            _("Fournisseur changeip.com ou URL personnalisée. Le mot de passe est enregistré en 0600 dans /etc/hostdeck/secrets/ et n'est jamais affiché ni journalisé.")
        )
        configured = bool(ddns.get("configured"))
        config = ddns.get("config") or {}
        provider_label = DDNS_PROVIDER_LABELS.get(str(config.get("provider") or "changeip"), _("Non configuré"))
        if configured:
            status_text, status_style = _("Configuré"), "success"
        elif ddns.get("has_secret") or config:
            status_text, status_style = _("Incomplet"), "warning"
        else:
            status_text, status_style = _("Non configuré"), "dim-label"
        status_row = Adw.ActionRow(
            title=esc(_("Configuration DDNS")),
            subtitle=esc(
                _("Fournisseur : {provider} · hôte : {host}").format(
                    provider=provider_label, host=config.get("hostname") or "—"
                )
            ),
        )
        status_row.add_suffix(make_pill(status_text, status_style))
        status_row.set_activatable(False)
        group.add(status_row)
        group.add(make_info_row(_("Secret"), str(ddns.get("secret_path") or "/etc/hostdeck/secrets/ddns.txt")))

        timer_state = units.get("hostdeck-ddns.timer") or {}
        timer_installed = bool(timer_state.get("installed"))
        timer_active = timer_state.get("active") == "active"
        timer_enabled = timer_state.get("enabled") in ("enabled", "static", "indirect")
        timer_row = Adw.ActionRow(
            title=esc(_("Service automatique (minuteur toutes les 5 minutes)")),
            subtitle=esc(_("Unité : hostdeck-ddns.service · minuteur : hostdeck-ddns.timer")),
        )
        if timer_installed and timer_active:
            timer_row.add_suffix(make_pill(_("Actif"), "success"))
        elif timer_installed:
            timer_row.add_suffix(make_pill(_("Installé, arrêté"), "warning"))
        else:
            timer_row.add_suffix(make_pill(_("Non installé"), "dim-label"))
        timer_row.set_activatable(False)
        group.add(timer_row)
        if timer_installed and not timer_enabled:
            group.add(make_info_row(_("Démarrage automatique"), _("désactivé")))

        providers = [DDNS_PROVIDER_LABELS[p] for p in DDNS_PROVIDERS]
        self._provider_row = Adw.ComboRow(title=esc(_("Fournisseur")), model=Gtk.StringList.new(providers))
        try:
            self._provider_row.set_selected(DDNS_PROVIDERS.index(self._provider))
        except ValueError:
            self._provider_row.set_selected(0)
        self._provider_row.connect("notify::selected", self._provider_changed)
        group.add(self._provider_row)

        self._hostname_row = Adw.EntryRow(title=esc(_("Nom d'hôte (exemple : maison.changeip.net)")))
        self._hostname_row.set_text(self._hostname)
        self._hostname_row.set_show_apply_button(False)
        group.add(self._hostname_row)

        self._username_row = Adw.EntryRow(title=esc(_("Identifiant")))
        self._username_row.set_text(self._username)
        self._username_row.set_show_apply_button(False)
        group.add(self._username_row)

        self._password_row = Adw.PasswordEntryRow(title=esc(_("Mot de passe (laisser vide pour conserver)")))
        group.add(self._password_row)

        self._interface_row = Adw.EntryRow(title=esc(_("Interface réseau (vide = détection automatique)")))
        self._interface_row.set_text(self._interface)
        self._interface_row.set_show_apply_button(False)
        group.add(self._interface_row)

        custom = self._provider == "custom"
        self._template_row = Adw.EntryRow(title=esc(_("Modèle d'appel (URL avec {hostname}, {ip}, {username}, {password})")))
        self._template_row.set_text(self._url_template)
        self._template_row.set_show_apply_button(False)
        self._template_row.set_visible(custom)
        group.add(self._template_row)

        self._check_row = Adw.EntryRow(title=esc(_("URL de vérification (facultative, renvoie l'IP publiée)")))
        self._check_row.set_text(self._check_url)
        self._check_row.set_show_apply_button(False)
        self._check_row.set_visible(custom)
        group.add(self._check_row)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        buttons.append(self._make_button(_("Enregistrer"), "suggested-action", self._on_save))
        buttons.append(self._make_button(_("Tester l'enregistrement"), None, self._on_check))
        buttons.append(self._make_button(_("Mettre à jour maintenant"), None, self._on_update))
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)

        service_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        service_buttons.set_halign(Gtk.Align.END)
        service_buttons.set_margin_top(9)
        service_buttons.set_margin_bottom(9)
        service_buttons.set_margin_start(12)
        service_buttons.set_margin_end(12)
        if timer_installed and timer_active:
            service_buttons.append(
                self._make_button(_("Désactiver le service automatique"), None, self._on_disable, need_systemd=True)
            )
        else:
            service_buttons.append(
                self._make_button(_("Activer le service automatique"), "suggested-action", self._on_enable, need_systemd=True)
            )
        service_row = Adw.PreferencesRow()
        service_row.set_activatable(False)
        service_row.set_child(service_buttons)
        group.add(service_row)
        return group

    # -- groupe Let's Encrypt --------------------------------------------

    def _build_le_group(self, data: dict) -> Adw.PreferencesGroup:
        units = data.get("units") or {}
        group = Adw.PreferencesGroup(title=_("Certificats Let's Encrypt"))
        group.set_description(
            _("certbot obtient un certificat en mode --webroot : le dossier .well-known/acme-challenge du site est servi sur le port 80, puis le site passe en HTTPS. Le certificat est copié dans /etc/pki/tls/ et le serveur est rechargé après test de configuration.")
        )
        certbot_row = Adw.ActionRow(
            title=esc("certbot"),
            subtitle=esc(_("Paquets : certbot, python3-certbot-nginx et python3-certbot-apache")),
        )
        if data.get("certbot_installed"):
            certbot_row.add_suffix(make_pill(_("Installé"), "success"))
        else:
            certbot_row.add_suffix(make_pill(_("Non installé"), "dim-label"))
        certbot_row.set_activatable(False)
        group.add(certbot_row)

        timer_state = units.get("certbot-renew.timer") or {}
        timer_installed = bool(timer_state.get("installed"))
        timer_active = timer_state.get("active") == "active"
        timer_row = Adw.ActionRow(
            title=esc(_("Minuteur de renouvellement certbot-renew.timer")),
            subtitle=esc(_("Vérifié par systemd : renouvellement automatique des certificats arrivant à expiration.")),
        )
        if timer_installed and timer_active:
            timer_row.add_suffix(make_pill(_("Actif"), "success"))
        elif timer_installed:
            timer_row.add_suffix(make_pill(_("Installé, arrêté"), "warning"))
        else:
            timer_row.add_suffix(make_pill(_("Non installé"), "dim-label"))
        timer_row.set_activatable(False)
        group.add(timer_row)

        self._email_row = Adw.EntryRow(title=esc(_("Adresse e-mail de contact (facultative)")))
        self._email_row.set_text(self._email)
        self._email_row.set_show_apply_button(False)
        group.add(self._email_row)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        if not data.get("certbot_installed"):
            buttons.append(
                self._make_button(_("Installer certbot"), "suggested-action", self._on_install_certbot, need_systemd=True)
            )
        buttons.append(self._make_button(_("Renouveler les certificats"), None, self._on_renew, need_systemd=False))
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(buttons)
        group.add(row)
        return group

    def _build_site_cert_group(self, site: dict, data: dict) -> Adw.PreferencesGroup:
        name = str(site.get("name") or "")
        domains = site.get("domains") or []
        cert_kind = str(site.get("cert") or "none")
        group = Adw.PreferencesGroup(title=name)
        group.set_description(
            _("Domaines : {domains} · serveur : {server}").format(
                domains=", ".join(str(d) for d in domains) or "—",
                server="nginx" if site.get("server") == "nginx" else "apache",
            )
        )
        kind_label = _(CERT_LABELS.get(cert_kind, cert_kind)) if cert_kind in CERT_LABELS else cert_kind
        kind_row = Adw.ActionRow(title=esc(_("Type de certificat")), subtitle=esc(kind_label))
        if cert_kind == "letsencrypt":
            if site.get("renew_due"):
                kind_row.add_suffix(make_pill(_("À renouveler"), "warning"))
            elif site.get("valid") and not site.get("expired"):
                kind_row.add_suffix(make_pill(_("Valide"), "success"))
            else:
                kind_row.add_suffix(make_pill(_("Absent ou expiré"), "error"))
        kind_row.set_activatable(False)
        group.add(kind_row)

        if site.get("has_cert") and site.get("valid"):
            expires = format_timestamp(str(site.get("expires_at") or ""))
            group.add(make_info_row(_("Date d'expiration"), expires))
            group.add(make_info_row(_("Jours restants"), format_days_left(site.get("days_left"))))
        elif site.get("has_cert"):
            group.add(make_info_row(_("Date d'expiration"), _("Illisible")))
        else:
            group.add(make_info_row(_("Date d'expiration"), _("Aucun certificat")))

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(9)
        buttons.set_margin_bottom(9)
        buttons.set_margin_start(12)
        buttons.set_margin_end(12)
        if cert_kind == "letsencrypt":
            label = _("Renouveler ce certificat")
        else:
            label = _("Obtenir un certificat Let's Encrypt")
        button = self._make_button(label, "suggested-action", lambda s=site: self._on_issue(s))
        if not data.get("certbot_installed"):
            button.set_tooltip_text(_("Installe d'abord certbot."))
        buttons.append(button)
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

    def _collect_ddns_form(self) -> dict:
        params = {
            "provider": self._provider,
            "hostname": self._hostname_row.get_text().strip() if self._hostname_row is not None else "",
            "username": self._username_row.get_text().strip() if self._username_row is not None else "",
            "password": self._password_row.get_text() if self._password_row is not None else "",
            "interface": self._interface_row.get_text().strip() if self._interface_row is not None else "",
            "url_template": self._template_row.get_text().strip() if self._template_row is not None else "",
            "check_url": self._check_row.get_text().strip() if self._check_row is not None else "",
        }
        return params

    def _on_save(self) -> None:
        params = self._collect_ddns_form()
        try:
            clean = normalize_ddns(params)
        except DomainValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=str(exc))
            return
        if not params["password"] and not (self._data or {}).get("ddns", {}).get("has_secret"):
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=_("Mot de passe requis pour le premier enregistrement."),
            )
            return
        payload = {
            "provider": clean["provider"],
            "hostname": clean["hostname"],
            "username": clean["username"],
            "password": params["password"],
            "interface": clean["interface"],
            "url_template": clean["url_template"],
            "check_url": clean["check_url"],
        }
        self._hostname = clean["hostname"]
        self._username = clean["username"]
        self._interface = clean["interface"]
        self._url_template = clean["url_template"]
        self._check_url = clean["check_url"]

        def work():
            result = self._window.runner.call("ddns.save", payload, timeout=60)
            if not result.ok:
                return result, None
            return result, _("Configuration DDNS enregistrée (secret en 0600).")

        self._run_action(_("Enregistrement de la configuration DDNS…"), work)

    def _on_check(self) -> None:
        def work():
            result = self._window.runner.call("ddns.check", {}, timeout=60)
            if not result.ok:
                return result, None
            local_ip = str(result.data.get("local_ip") or "")
            remote_ip = str(result.data.get("remote_ip") or "")
            if result.data.get("up_to_date"):
                body = _("À jour : l'IP publiée ({remote}) correspond à l'IP locale ({local}).").format(
                    remote=remote_ip, local=local_ip
                )
            else:
                body = _("À corriger : l'IP publiée est {remote}, l'IP locale est {local}. Utilise « Mettre à jour maintenant ».").format(
                    remote=remote_ip, local=local_ip
                )
            return result, body

        def done(result: Result) -> None:
            local_ip = str(result.data.get("local_ip") or "")
            remote_ip = str(result.data.get("remote_ip") or "")
            if result.data.get("up_to_date"):
                heading = _("Enregistrement DDNS à jour")
                body = _("À jour : l'IP publiée ({remote}) correspond à l'IP locale ({local}).").format(
                    remote=remote_ip, local=local_ip
                )
            else:
                heading = _("Enregistrement DDNS à corriger")
                body = _("À corriger : l'IP publiée est {remote}, l'IP locale est {local}. Utilise « Mettre à jour maintenant ».").format(
                    remote=remote_ip, local=local_ip
                )
            show_message(self._window, heading=heading, body=esc(body))

        self._run_action(_("Test de l'enregistrement DDNS…"), work, on_done=done)

    def _on_update(self) -> None:
        def work():
            result = self._window.runner.call("ddns.update", {}, timeout=60)
            if not result.ok:
                return result, None
            if result.data.get("status") == "unchanged":
                message = _("DDNS déjà à jour (nochg) pour {host} ({ip}).").format(
                    host=result.data.get("hostname") or "", ip=result.data.get("ip") or ""
                )
            else:
                message = _("DDNS mis à jour pour {host} ({ip}).").format(
                    host=result.data.get("hostname") or "", ip=result.data.get("ip") or ""
                )
            return result, message

        self._run_action(_("Mise à jour du DDNS…"), work)

    def _on_enable(self) -> None:
        body = _("HostDeck va écrire les unités systemd hostdeck-ddns.service et hostdeck-ddns.timer, puis exécuter systemctl daemon-reload et systemctl enable --now hostdeck-ddns.timer. La mise à jour DDNS sera lancée toutes les 5 minutes.")
        confirm_action(
            self._window,
            heading=_("Activer la mise à jour DDNS automatique ?"),
            body=body,
            confirm_label=_("Activer"),
            on_confirm=self._do_enable,
        )

    def _do_enable(self) -> None:
        def work():
            result = self._window.runner.call("ddns.enable", {}, timeout=120)
            if not result.ok:
                return result, None
            return result, _("Service automatique DDNS activé (toutes les 5 minutes).")

        self._run_action(_("Activation du service automatique DDNS…"), work)

    def _on_disable(self) -> None:
        body = _("HostDeck va exécuter systemctl disable --now hostdeck-ddns.timer puis supprimer les unités hostdeck-ddns.service et hostdeck-ddns.timer. La configuration DDNS et le secret sont conservés.")
        confirm_action(
            self._window,
            heading=_("Désactiver la mise à jour DDNS automatique ?"),
            body=body,
            confirm_label=_("Désactiver"),
            destructive=True,
            on_confirm=self._do_disable,
        )

    def _do_disable(self) -> None:
        def work():
            result = self._window.runner.call("ddns.disable", {}, timeout=120)
            if not result.ok:
                return result, None
            return result, _("Service automatique DDNS désactivé.")

        self._run_action(_("Désactivation du service automatique DDNS…"), work)

    def _on_install_certbot(self) -> None:
        body = _("HostDeck va exécuter dnf install -y certbot python3-certbot-nginx python3-certbot-apache, puis activer le minuteur certbot-renew.timer s'il ne l'est pas.")
        confirm_action(
            self._window,
            heading=_("Installer certbot ?"),
            body=body,
            confirm_label=_("Installer"),
            on_confirm=self._do_install_certbot,
        )

    def _do_install_certbot(self) -> None:
        def work():
            result = self._window.runner.call("cert.install", {}, timeout=960)
            if not result.ok:
                return result, None
            return result, _("certbot et ses greffons sont installés ; minuteur certbot-renew vérifié.")

        self._run_action(_("Installation de certbot…"), work)

    def _on_issue(self, site: dict) -> None:
        name = str(site.get("name") or "")
        domains = ", ".join(str(d) for d in (site.get("domains") or []))
        body = _("HostDeck va créer le dossier .well-known/acme-challenge du site, exécuter certbot certonly --webroot pour {domains}, copier le certificat dans /etc/pki/tls/, puis réécrire l'hôte virtuel avec HTTPS et recharger le serveur (avec sauvegarde, test de configuration et annulation en cas d'échec). Le port 80 doit être joignable depuis Internet ; si DNSSEC ou le port 80 bloquent la vérification, la cause probable est affichée.").format(
            domains=domains
        )
        confirm_action(
            self._window,
            heading=_("Obtenir un certificat Let's Encrypt pour « {name} » ?").format(name=name),
            body=body,
            confirm_label=_("Obtenir le certificat"),
            on_confirm=lambda: self._do_issue(name),
        )

    def _do_issue(self, name: str) -> None:
        email = self._email_row.get_text().strip() if self._email_row is not None else ""
        self._email = email

        def work():
            result = self._window.runner.call("cert.issue", {"name": name, "email": email}, timeout=660)
            if not result.ok:
                return result, None
            days = result.data.get("days_left")
            message = _("Certificat Let's Encrypt obtenu pour {name} · jours restants : {days}.").format(
                name=name, days=format_days_left(days if isinstance(days, int) else None)
            )
            return result, message

        self._run_action(_("Obtention du certificat Let's Encrypt pour {name}…").format(name=name), work)

    def _on_renew(self) -> None:
        body = _("HostDeck va exécuter certbot renew --non-interactive, recopier les certificats renouvelés dans /etc/pki/tls/ pour chaque site HostDeck en Let's Encrypt, puis recharger les serveurs web actifs.")
        confirm_action(
            self._window,
            heading=_("Renouveler les certificats Let's Encrypt ?"),
            body=body,
            confirm_label=_("Renouveler"),
            on_confirm=self._do_renew,
        )

    def _do_renew(self) -> None:
        def work():
            result = self._window.runner.call("cert.renew", {}, timeout=960)
            if not result.ok:
                return result, None
            renewed = result.data.get("renewed") or []
            if renewed:
                message = _("Certificats renouvelés : {names}.").format(names=", ".join(str(n) for n in renewed))
            else:
                message = _("Aucun certificat HostDeck à renouveler pour le moment.")
            return result, message

        self._run_action(_("Renouvellement des certificats Let's Encrypt…"), work)
