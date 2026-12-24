"""Page FTP : vsftpd, comptes FTP/SFTP, TLS, ports passifs, bannière, limites."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from hostdeck.engine.ftp import (  # noqa: E402
    DEFAULT_BANNER,
    FTP_PORT,
    SFTP_PORT,
    FtpValidationError,
    cert_info,
    normalize_settings,
    render_vsftpd_config,
)
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.i18n import N_, _  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    format_timestamp,
    make_info_row,
    make_pill,
    show_message,
)


def _gen(value: object) -> str:
    return "FTP" if value == "ftp" else "SFTP"


class FtpPage(Gtk.Box):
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
            from hostdeck.engine.ftp import demo_ftp

            self._apply(demo_ftp(self._window.paths))
            return
        self._loading = True
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        from hostdeck.engine.ftp import collect_ftp

        data = None
        error = None
        try:
            data = collect_ftp(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire l'état FTP : {error}").format(error=error or "?"))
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
        self._buttons.clear()

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self._groups.append(group)
        self._preferences.add(group)

    def _apply(self, data: dict) -> None:
        self._data = data
        self._clear_groups()
        self._update_banner(data)
        self._add_group(self._build_status_group(data))
        self._add_group(self._build_config_group(data))
        self._add_group(self._build_accounts_group(data))
        self._add_group(self._build_create_group(data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        texts: list[str] = []
        if "demo" in warnings:
            texts.append(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
        for code, text in (
            ("ftp_list_failed", _("Impossible de lire l'état de vsftpd et des comptes.")),
            ("sites_list_failed", _("Impossible de lire la liste des sites.")),
        ):
            if code in warnings:
                texts.append(text)
        if data.get("alt_installed"):
            texts.append(_("proftpd est présent : HostDeck reste sur vsftpd par défaut."))
        if texts:
            self._banner.set_title(" ".join(texts))
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _can_act(self, data: dict | None) -> bool:
        if data is None or self._window.demo or self._busy or self._loading:
            return False
        return True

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

    def _button_row(self, buttons: list[Gtk.Button]) -> Adw.PreferencesRow:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_halign(Gtk.Align.END)
        box.set_margin_top(9)
        box.set_margin_bottom(9)
        box.set_margin_start(12)
        box.set_margin_end(12)
        for button in buttons:
            box.append(button)
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        row.set_child(box)
        return row

    def _sites(self, data: dict) -> list[dict]:
        return [site for site in data.get("sites", []) if isinstance(site, dict) and site.get("name")]

    def _sites_with_cert(self, data: dict) -> list[dict]:
        return [site for site in self._sites(data) if str(site.get("cert") or "none") != "none"]

    # -- service ----------------------------------------------------------
    def _build_status_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Service FTP"))
        group.set_description(
            _(
                "vsftpd fournit FTP. sshd fournit SFTP sur le port 22 ; le reste de sshd_config n'est jamais modifié."
            )
        )
        installed = bool(data.get("installed"))
        if installed:
            state = _("Actif") if data.get("active") else _("Arrêté")
            style = "success" if data.get("active") else "dim-label"
            row = make_info_row(_("Service vsftpd"), _("Version : {version}").format(version=data.get("version") or "—"))
            pill = make_pill(state, style)
            row.add_suffix(pill)
            group.add(row)
            enabled = data.get("enabled")
            enabled_text = _("activé") if enabled else _("désactivé")
            group.add(make_info_row(_("Démarrage automatique"), enabled_text))
        else:
            group.add(make_info_row(_("Service vsftpd"), _("vsftpd n'est pas installé")))
        sshd = data.get("sshd") or {}
        sshd_text = _("sshd n'est pas installé")
        if sshd.get("installed"):
            sshd_text = _("Actif") if sshd.get("active") else _("Arrêté")
        sshd_row = make_info_row(_("sshd (SFTP, port 22)"), sshd_text)
        if sshd.get("installed"):
            ss_pill = make_pill(sshd_text, "success" if sshd.get("active") else "dim-label")
            sshd_row.add_suffix(ss_pill)
        group.add(sshd_row)
        if not installed:
            group.add(self._button_row([self._make_button(_("Installer vsftpd"), "suggested-action", self._on_install)]))
            return group
        buttons: list[Gtk.Button] = []
        if data.get("active"):
            buttons.append(self._make_button(_("Arrêter le service"), None, self._on_stop))
        else:
            buttons.append(self._make_button(_("Activer le service"), "suggested-action", self._on_start))
        group.add(self._button_row(buttons))
        return group

    # -- configuration ----------------------------------------------------
    def _build_config_group(self, data: dict) -> Adw.PreferencesGroup:
        settings = dict(data.get("settings") or {})
        group = Adw.PreferencesGroup(title=_("Configuration FTP"))
        group.set_description(
            _(
                "TLS explicite si un certificat existe, ports passifs (ouverts dans firewalld), bannière et limites. "
                "La configuration est affichée avant validation."
            )
        )
        self._tls_switch = Adw.SwitchRow(title=_("TLS explicite (ssl_enable)"))
        self._tls_switch.set_active(bool(settings.get("tls")))
        group.add(self._tls_switch)
        self._force_switch = Adw.SwitchRow(title=_("Refuser les connexions non chiffrées (force_local_logins_ssl, force_local_data_ssl)"))
        self._force_switch.set_active(bool(settings.get("force_tls")))
        group.add(self._force_switch)

        cert_sites = self._sites_with_cert(data)
        self._cert_sites = cert_sites
        self._cert_combo = Adw.ComboRow(title=_("Site dont le certificat sert au TLS"))
        labels = [_("Aucun site avec certificat")] if not cert_sites else [str(site["name"]) for site in cert_sites]
        self._cert_combo.set_model(Gtk.StringList.new(labels))
        current = str(settings.get("cert_site") or "")
        selected = 0
        if cert_sites:
            for index, site in enumerate(cert_sites):
                if site["name"] == current:
                    selected = index
        self._cert_combo.set_selected(selected)
        group.add(self._cert_combo)

        self._passive_min = Adw.EntryRow(title=_("Port passif minimal"))
        self._passive_min.set_text(str(settings.get("passive_min", "")))
        self._passive_min.set_show_apply_button(False)
        group.add(self._passive_min)
        self._passive_max = Adw.EntryRow(title=_("Port passif maximal"))
        self._passive_max.set_text(str(settings.get("passive_max", "")))
        self._passive_max.set_show_apply_button(False)
        group.add(self._passive_max)
        self._banner_entry = Adw.EntryRow(title=_("Bannière"))
        self._banner_entry.set_text(str(settings.get("banner") or DEFAULT_BANNER))
        self._banner_entry.set_show_apply_button(False)
        group.add(self._banner_entry)
        self._max_per_ip = Adw.EntryRow(title=_("Connexions maximales par IP"))
        self._max_per_ip.set_text(str(settings.get("max_per_ip", "")))
        self._max_per_ip.set_show_apply_button(False)
        group.add(self._max_per_ip)
        self._max_rate = Adw.EntryRow(title=_("Débit maximal par compte (Ko/s, 0 = illimité)"))
        self._max_rate.set_text(str(settings.get("max_rate_kb", 0)))
        self._max_rate.set_show_apply_button(False)
        group.add(self._max_rate)

        self._config_preview = Gtk.TextView()
        self._config_preview.set_editable(False)
        self._config_preview.set_cursor_visible(False)
        self._config_preview.set_monospace(True)
        self._config_preview.set_wrap_mode(Gtk.WrapMode.NONE)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(120)
        scroll.set_max_content_height(220)
        scroll.set_child(self._config_preview)
        preview_label = Gtk.Label(label=_("Aperçu de la configuration vsftpd générée avant validation."))
        preview_label.set_xalign(0)
        preview_label.add_css_class("dim-label")
        group.add(preview_label)
        preview_row = Adw.PreferencesRow()
        preview_row.set_activatable(False)
        preview_row.set_child(scroll)
        group.add(preview_row)
        group.add(self._button_row([self._make_button(_("Enregistrer la configuration"), "suggested-action", self._on_configure)]))

        for row in (self._max_per_ip, self._max_rate, self._passive_min, self._passive_max, self._banner_entry):
            row.connect("changed", lambda *_: self._update_config_preview())
        self._tls_switch.connect("notify::active", lambda *_: self._update_config_preview())
        self._force_switch.connect("notify::active", lambda *_: self._update_config_preview())
        self._cert_combo.connect("notify::selected", lambda *_: self._update_config_preview())
        self._update_config_preview()
        return group

    def _config_params(self) -> dict:
        cert_sites = getattr(self, "_cert_sites", [])
        index = int(self._cert_combo.get_selected())
        cert_site = ""
        if cert_sites and 0 <= index < len(cert_sites):
            cert_site = str(cert_sites[index]["name"])
        return {
            "tls": bool(self._tls_switch.get_active()),
            "force_tls": bool(self._force_switch.get_active()),
            "cert_site": cert_site,
            "passive_min": self._passive_min.get_text().strip(),
            "passive_max": self._passive_max.get_text().strip(),
            "banner": self._banner_entry.get_text().strip(),
            "max_per_ip": self._max_per_ip.get_text().strip(),
            "max_rate_kb": self._max_rate.get_text().strip(),
        }

    def _update_config_preview(self) -> None:
        if not hasattr(self, "_config_preview"):
            return
        buffer = self._config_preview.get_buffer()
        try:
            clean = normalize_settings(self._config_params())
        except FtpValidationError as exc:
            buffer.set_text(_("Invalide : {error}").format(error=exc))
            return
        cert = None
        if clean["tls"] and clean["cert_site"]:
            try:
                cert = cert_info(clean["cert_site"])
            except FtpValidationError:
                cert = None
        buffer.set_text(render_vsftpd_config(clean, cert))

    # -- comptes ----------------------------------------------------------
    def _build_accounts_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Comptes FTP et SFTP"))
        group.set_description(
            _(
                "Chaque compte est rattaché à un site, limité à son dossier (chroot obligatoire) et sans shell "
                "(/sbin/nologin). Le mot de passe généré est affiché une seule fois."
            )
        )
        accounts = data.get("accounts", [])
        if not accounts:
            group.add(make_info_row(_("Aucun compte"), _("Crée un compte avec le formulaire ci-dessous.")))
            return group
        for account in accounts:
            login = str(account.get("login") or "")
            kind = _gen(account.get("kind"))
            subtitle = _("Compte {kind} · site {site} · dossier {docroot}").format(
                kind=kind, site=account.get("site") or "—", docroot=account.get("docroot") or "—"
            )
            subtitle += " · " + (_("écriture autorisée") if account.get("writable") else _("lecture seule"))
            if account.get("exists") is False:
                subtitle += " · " + _("compte système introuvable")
            row = make_info_row(login, subtitle)
            change = Gtk.Button(label=_("Changer le mot de passe"))
            change.connect("clicked", lambda _b, name=login: self._confirm_password(name))
            self._buttons.append(change)
            row.add_suffix(change)
            remove = Gtk.Button(label=_("Supprimer"))
            remove.add_css_class("destructive-action")
            remove.connect("clicked", lambda _b, acc=dict(account): self._confirm_remove(acc))
            self._buttons.append(remove)
            row.add_suffix(remove)
            group.add(row)
        return group

    def _build_create_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Créer un compte"))
        sites = self._sites(data)
        self._account_sites = sites
        self._account_login = Adw.EntryRow(title=_("Nom du compte"))
        self._account_login.set_show_apply_button(False)
        group.add(self._account_login)
        self._account_site = Adw.ComboRow(title=_("Site rattaché"))
        labels = [str(site["name"]) for site in sites] or [_("Aucun site")]
        self._account_site.set_model(Gtk.StringList.new(labels))
        self._account_site.set_selected(0)
        group.add(self._account_site)
        self._account_write = Adw.SwitchRow(title=_("Écriture autorisée (sinon lecture seule)"))
        group.add(self._account_write)
        self._account_preview = make_info_row(_("Commande équivalente"), _("Renseigne le nom du compte et choisis un site."))
        group.add(self._account_preview)
        group.add(
            self._button_row(
                [
                    self._make_button(_("Créer le compte FTP"), "suggested-action", lambda: self._on_create("ftp")),
                    self._make_button(_("Créer le compte SFTP"), None, lambda: self._on_create("sftp")),
                ]
            )
        )
        self._account_login.connect("changed", lambda *_: self._update_account_preview())
        self._account_site.connect("notify::selected", lambda *_: self._update_account_preview())
        self._account_write.connect("notify::active", lambda *_: self._update_account_preview())
        self._update_account_preview()
        return group

    def _account_params(self, kind: str) -> dict:
        sites = getattr(self, "_account_sites", [])
        index = int(self._account_site.get_selected())
        site = sites[index]["name"] if 0 <= index < len(sites) else ""
        docroot = sites[index].get("docroot") if 0 <= index < len(sites) else ""
        return {
            "login": self._account_login.get_text().strip(),
            "site": site,
            "docroot": docroot,
            "writable": bool(self._account_write.get_active()),
            "kind": kind,
        }

    def _account_preview_text(self, kind: str, params: dict) -> str:
        docroot = str(params.get("docroot") or "/srv/www/hostdeck/<site>")
        login = str(params.get("login") or "<compte>")
        text = _(
            "useradd --no-create-home --home-dir {docroot} --shell /sbin/nologin {login} ; "
            "chpasswd (mot de passe généré sur l'entrée standard)"
        ).format(docroot=docroot, login=login)
        if params.get("writable"):
            text += _(" ; usermod -aG apache {login} ; chmod -R g+rwX {docroot}").format(login=login, docroot=docroot)
        if kind == "sftp":
            text += _(" ; écriture de /etc/ssh/sshd_config.d/hostdeck-sftp.conf (internal-sftp, chroot), sshd -t et rechargement de sshd")
        else:
            text += _(" ; écriture de /etc/hostdeck/ftp/users.txt et redémarrage de vsftpd")
        return text

    def _update_account_preview(self) -> None:
        if not hasattr(self, "_account_preview"):
            return
        params = self._account_params("ftp")
        if not params["login"] or not params["site"]:
            self._account_preview.set_subtitle(_("Renseigne le nom du compte et choisis un site."))
            return
        self._account_preview.set_subtitle(esc(self._account_preview_text("ftp", params)))

    # -- action générique -------------------------------------------------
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

    # -- actions service --------------------------------------------------
    def _on_install(self) -> None:
        confirm_action(
            self._window,
            heading=_("Installer vsftpd ?"),
            body=_(
                "HostDeck va exécuter dnf install -y vsftpd, écrire /etc/hostdeck/ftp/vsftpd.conf et activer le "
                "service avec systemctl enable --now vsftpd."
            ),
            confirm_label=_("Installer"),
            on_confirm=self._do_install,
        )

    def _do_install(self) -> None:
        def work() -> Result:
            return self._window.runner.call("ftp.install", {}, timeout=660)

        def done(result: Result) -> None:
            self._window.toast(_("vsftpd est installé : {version}.").format(version=result.data.get("version") or ""))

        self._run_action(_("Installation de vsftpd…"), work, done)

    def _on_start(self) -> None:
        confirm_action(
            self._window,
            heading=_("Démarrer vsftpd ?"),
            body=_("HostDeck va exécuter systemctl start vsftpd. Le service FTP sera actif sur le port {port}.").format(
                port=FTP_PORT
            ),
            confirm_label=_("Démarrer"),
            on_confirm=lambda: self._do_service("start"),
        )

    def _on_stop(self) -> None:
        confirm_action(
            self._window,
            heading=_("Arrêter vsftpd ?"),
            body=_("HostDeck va exécuter systemctl stop vsftpd. Les connexions FTP seront interrompues."),
            confirm_label=_("Arrêter"),
            on_confirm=lambda: self._do_service("stop"),
            destructive=True,
        )

    def _do_service(self, verb: str) -> None:
        def work() -> Result:
            return self._window.runner.call("systemd.control", {"verb": verb, "unit": "vsftpd"}, timeout=120)

        def done(_result: Result) -> None:
            self._window.toast(_("vsftpd est démarré.") if verb == "start" else _("vsftpd est arrêté."))

        busy = _("Démarrage de vsftpd…") if verb == "start" else _("Arrêt de vsftpd…")
        self._run_action(busy, work, done)

    # -- configuration ----------------------------------------------------
    def _on_configure(self) -> None:
        params = self._config_params()
        try:
            clean = normalize_settings(params)
        except FtpValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return
        cert = None
        if clean["tls"]:
            try:
                cert = cert_info(clean["cert_site"])
            except FtpValidationError as exc:
                show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
                return
        preview = render_vsftpd_config(clean, cert)
        body = (
            _(
                "HostDeck va sauvegarder la configuration puis écrire /etc/hostdeck/ftp/vsftpd.conf, banner.txt et "
                "users/ ; si firewalld est actif, la plage de ports passifs sera ouverte ; vsftpd sera redémarré et "
                "remis en arrière si le redémarrage échoue."
            )
            + "\n\n"
            + preview
        )
        confirm_action(
            self._window,
            heading=_("Enregistrer la configuration FTP ?"),
            body=body,
            confirm_label=_("Enregistrer"),
            on_confirm=lambda: self._do_configure(params),
        )

    def _do_configure(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("ftp.configure", params, timeout=180)

        def done(result: Result) -> None:
            data = result.data
            firewall = data.get("firewall") or {}
            spec = "{min}-{max}/tcp".format(
                min=(data.get("settings") or {}).get("passive_min", ""),
                max=(data.get("settings") or {}).get("passive_max", ""),
            )
            lines = [_("Sauvegarde : {backup}").format(backup=data.get("backup") or "")]
            if firewall.get("opened"):
                lines.append(_("Ports passifs ouverts dans firewalld : {port}.").format(port=spec))
            else:
                lines.append(_("firewalld n'est pas actif : les ports passifs {port} ne sont pas ouverts.").format(port=spec))
            if not data.get("reloaded"):
                lines.append(_("vsftpd n'était pas actif : la configuration sera appliquée au démarrage."))
            show_message(self._window, heading=_("Configuration FTP enregistrée"), body="\n".join(lines))

        self._run_action(_("Enregistrement de la configuration FTP…"), work, done)

    # -- comptes : création -----------------------------------------------
    def _on_create(self, kind: str) -> None:
        params = self._account_params(kind)
        if not params["login"] or not params["site"]:
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=_("Renseigne le nom du compte et choisis un site."),
            )
            return
        command = self._account_preview_text(kind, params)
        if kind == "sftp":
            heading = _("Créer le compte SFTP ?")
            intro = _(
                "HostDeck va créer le compte système {login} sans shell (/sbin/nologin), limiter SFTP au dossier du "
                "site {docroot} (internal-sftp, chroot) dans /etc/ssh/sshd_config.d/hostdeck-sftp.conf, tester "
                "sshd -t puis recharger sshd. Le reste de sshd_config n'est pas modifié et le mot de passe est "
                "affiché une seule fois."
            ).format(login=params["login"], docroot=params["docroot"] or "—")
            labels = (_("Créer le compte SFTP"), "sftp.account.create", _("Création du compte SFTP…"))
        else:
            heading = _("Créer le compte FTP ?")
            intro = _(
                "HostDeck va créer le compte système {login} sans shell (/sbin/nologin), avec le dossier du site "
                "{docroot} comme racine (chroot) et un mot de passe généré affiché une seule fois."
            ).format(login=params["login"], docroot=params["docroot"] or "—")
            labels = (_("Créer le compte FTP"), "ftp.account.create", _("Création du compte FTP…"))
        confirm_action(
            self._window,
            heading=heading,
            body=intro + "\n\n" + command,
            confirm_label=labels[0],
            on_confirm=lambda: self._do_create(labels[1], labels[2], params),
        )

    def _do_create(self, action: str, busy: str, params: dict) -> None:
        payload = {"login": params["login"], "site": params["site"], "writable": params["writable"]}

        def work() -> Result:
            return self._window.runner.call(action, payload, timeout=180)

        def done(result: Result) -> None:
            data = result.data
            secret = SecretWindow(
                self,
                heading=_("Mot de passe de {login}"),
                login=str(data.get("login") or payload["login"]),
                kind=_gen(data.get("kind")),
                password=str(data.get("password") or ""),
                note=_("Affiché une seule fois · secret root en 0600 : {path}").format(path=data.get("secret_path") or ""),
            )
            secret.present()

        self._run_action(busy, work, done)

    # -- comptes : mot de passe / suppression -----------------------------
    def _confirm_password(self, login: str) -> None:
        confirm_action(
            self._window,
            heading=_("Changer le mot de passe de {login} ?").format(login=login),
            body=_(
                "HostDeck va générer un nouveau mot de passe et l'appliquer avec chpasswd (entrée standard). "
                "L'ancien mot de passe ne fonctionnera plus."
            ),
            confirm_label=_("Changer"),
            on_confirm=lambda: self._do_password(login),
        )

    def _do_password(self, login: str) -> None:
        def work() -> Result:
            return self._window.runner.call("ftp.account.password", {"login": login}, timeout=120)

        def done(result: Result) -> None:
            data = result.data
            secret = SecretWindow(
                self,
                heading=_("Nouveau mot de passe — {login}").format(login=login),
                login=login,
                kind="",
                password=str(data.get("password") or ""),
                note=_("Affiché une seule fois · secret root en 0600 : {path}").format(path=data.get("secret_path") or ""),
            )
            secret.present()

        self._run_action(_("Changement du mot de passe de {login}…").format(login=login), work, done)

    def _confirm_remove(self, account: dict) -> None:
        login = str(account.get("login") or "")
        docroot = str(account.get("docroot") or "")
        confirm_action(
            self._window,
            heading=_("Supprimer le compte {login} ?").format(login=login),
            body=_(
                "HostDeck va exécuter userdel {login} puis mettre à jour la configuration. Le dossier du site "
                "{docroot} est conservé."
            ).format(login=login, docroot=docroot),
            confirm_label=_("Supprimer"),
            on_confirm=lambda: self._do_remove(login, docroot),
            destructive=True,
        )

    def _do_remove(self, login: str, docroot: str) -> None:
        def work() -> Result:
            return self._window.runner.call("ftp.account.remove", {"login": login}, timeout=180)

        def done(_result: Result) -> None:
            self._window.toast(_("Compte {login} supprimé. Dossier conservé : {docroot}.").format(login=login, docroot=docroot))

        self._run_action(_("Suppression du compte {login}…").format(login=login), work, done)

    def copy_text(self, text: str, message: str) -> None:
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


class SecretWindow(Adw.Window):
    """Mot de passe généré, affiché une seule fois avec un bouton Copier."""

    def __init__(self, page: FtpPage, *, heading: str, login: str, kind: str, password: str, note: str) -> None:
        super().__init__()
        self._page = page
        self._password = password
        self.set_title(heading)
        self.set_transient_for(page._window)
        self.set_modal(True)
        self.set_default_size(480, 260)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        copy_button = Gtk.Button(label=_("Copier"))
        copy_button.connect(
            "clicked",
            lambda *_: self._page.copy_text(self._password, _("Mot de passe copié dans le presse-papiers.")),
        )
        header.pack_start(copy_button)
        close_button = Gtk.Button(label=_("Fermer"))
        close_button.connect("clicked", lambda *_: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        title = Gtk.Label(label=_("Mot de passe de {login}").format(login=login))
        title.set_xalign(0)
        title.add_css_class("heading")
        box.append(title)
        if kind:
            subtitle = Gtk.Label(label=_("Compte {kind}").format(kind=kind))
            subtitle.set_xalign(0)
            subtitle.add_css_class("dim-label")
            box.append(subtitle)
        password_label = Gtk.Label(label=password)
        password_label.set_xalign(0)
        password_label.set_selectable(True)
        password_label.add_css_class("monospace")
        password_label.add_css_class("title-4")
        box.append(password_label)
        note_label = Gtk.Label(label=note)
        note_label.set_xalign(0)
        note_label.set_wrap(True)
        note_label.add_css_class("dim-label")
        box.append(note_label)
        toolbar.set_content(box)
        self.set_content(toolbar)
