"""Page Messagerie : Postfix, Dovecot, OpenDKIM, boîtes, alias, DKIM et DNS."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from hostdeck.engine.mail import (  # noqa: E402
    DEFAULT_QUOTA_MB,
    DEFAULT_SELECTOR,
    IMAPS_PORT,
    SMTP_PORT,
    SMTPS_PORT,
    SUBMISSION_PORT,
    MailValidationError,
    cert_info,
    normalize_settings,
    render_postfix_main,
)
from hostdeck.engine.runner import Result  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.pages.ftp import SecretWindow  # noqa: E402
from hostdeck.ui.widgets import (  # noqa: E402
    confirm_action,
    error_title,
    esc,
    make_info_row,
    make_pill,
    show_message,
)

DNS_ORDER = ("mx", "a", "ptr", "spf", "dkim", "dmarc")


class MailPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons: list[Gtk.Button] = []
        self._groups: list[Adw.PreferencesGroup] = []
        self._diagnose: dict | None = None
        self._verify: dict | None = None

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
            from hostdeck.engine.mail import demo_mail

            self._apply(demo_mail(self._window.paths))
            return
        self._loading = True
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        from hostdeck.engine.mail import collect_mail

        data = None
        error = None
        try:
            data = collect_mail(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire l'état de la messagerie : {error}").format(error=error or "?"))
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
        self._add_group(self._build_diagnose_group(data))
        self._add_group(self._build_config_group(data))
        self._add_group(self._build_accounts_group(data))
        self._add_group(self._build_create_group(data))
        self._add_group(self._build_dns_group(data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        texts: list[str] = []
        if "demo" in warnings:
            texts.append(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
        for code, text in (
            ("mail_list_failed", _("Impossible de lire l'état de la messagerie.")),
            ("sites_list_failed", _("Impossible de lire la liste des sites.")),
        ):
            if code in warnings:
                texts.append(text)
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

    def _sites_with_cert(self, data: dict) -> list[dict]:
        return [
            site
            for site in data.get("sites", [])
            if isinstance(site, dict) and site.get("name") and str(site.get("cert") or "none") != "none"
        ]

    # -- services ---------------------------------------------------------
    def _build_status_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Services de messagerie"))
        group.set_description(
            _(
                "Postfix envoie et reçoit le courrier, Dovecot fournit IMAP sécurisé et l'authentification (SASL), "
                "OpenDKIM signe les messages. Beaucoup de fournisseurs refusent les adresses IP résidentielles : "
                "l'envoi direct sur le port 25 peut être bloqué. Un relais SMTP sortant règle souvent le problème."
            )
        )
        labels = (("postfix", "Postfix"), ("dovecot", "Dovecot"), ("opendkim", "OpenDKIM"))
        installed_all = True
        for key, title in labels:
            service = dict(data.get(key) or {})
            if not service.get("installed"):
                installed_all = False
                group.add(make_info_row(title, _("Non installé")))
                continue
            state = _("Actif") if service.get("active") else _("Arrêté")
            row = make_info_row(title, _("Version : {version}").format(version=service.get("version") or "—"))
            row.add_suffix(make_pill(state, "success" if service.get("active") else "dim-label"))
            group.add(row)
            enabled = service.get("enabled")
            group.add(
                make_info_row(
                    _("Démarrage automatique — {name}").format(name=title),
                    _("activé") if enabled else _("désactivé"),
                )
            )
        if not installed_all:
            group.add(
                self._button_row(
                    [self._make_button(_("Installer Postfix, Dovecot et OpenDKIM"), "suggested-action", self._on_install)]
                )
            )
        else:
            group.add(self._button_row([self._make_button(_("Lancer le diagnostic"), None, self._on_diagnose)]))
        return group

    # -- diagnostic -------------------------------------------------------
    def _build_diagnose_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Diagnostic"))
        group.set_description(
            _(
                "Vérifie l'accès au port 25 sortant, l'allure de l'adresse IP (résidentielle probable) et le "
                "PTR du domaine. Ces tests ne modifient rien."
            )
        )
        result = self._diagnose or data.get("diagnose")
        if not result:
            group.add(make_info_row(_("Diagnostic"), _("Clique sur « Lancer le diagnostic » pour tester l'envoi direct.")))
            return group
        ip = str(result.get("ip") or "—")
        group.add(make_info_row(_("Adresse IP publique de la machine"), ip))
        residential = result.get("residential") or {}
        if residential.get("likely"):
            reason = _("adresse privée ou de type résidentiel") if residential.get("reason") == "private_ip" else _("PTR de type résidentiel")
            group.add(
                make_info_row(
                    _("IP résidentielle probable"),
                    _("Oui ({reason}) : l'envoi direct sera souvent refusé ou classé en indésirable.").format(reason=reason),
                )
            )
        else:
            group.add(make_info_row(_("IP résidentielle probable"), _("Non détecté — l'envoi direct peut fonctionner.")))
        port25 = result.get("port25_ok")
        if port25 is True:
            port_text = _("Accessible : la connexion TCP sortante sur le port 25 fonctionne.")
            pill = make_pill(_("Ouvert"), "success")
        elif port25 is False:
            port_text = _("Bloqué ou inaccessible : utilise un relais SMTP sortant.")
            pill = make_pill(_("Bloqué"), "error")
        else:
            port_text = _("Non testé.")
            pill = make_pill(_("Inconnu"), "dim-label")
        port_row = make_info_row(_("Port 25 sortant"), port_text)
        port_row.add_suffix(pill)
        group.add(port_row)
        ptr = str(result.get("ptr") or "")
        expected = str(result.get("ptr_expected") or (data.get("settings") or {}).get("hostname") or "")
        if not ptr:
            ptr_text = _("Aucun PTR : demande à ton fournisseur d'accès de le créer vers {host}.").format(host=expected or "mail.<domaine>")
        elif result.get("ptr_ok"):
            ptr_text = _("PTR correct : {ptr}.").format(ptr=ptr)
        else:
            ptr_text = _("PTR trouvé : {ptr}. Attendu : {host}.").format(ptr=ptr, host=expected or "—")
        group.add(make_info_row(_("PTR du domaine"), ptr_text))
        warnings = list(result.get("warnings") or [])
        if "port25_blocked" in warnings or "residential_ip_likely" in warnings:
            group.add(
                make_info_row(
                    _("Conseil"),
                    _("Pour un envoi fiable, passe par un relais SMTP sortant dans la configuration ci-dessous."),
                )
            )
        return group

    def _on_diagnose(self) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.diagnose", {}, timeout=60)

        def done(result: Result) -> None:
            self._diagnose = dict(result.data)

        self._run_action(_("Diagnostic de la messagerie…"), work, done)

    # -- configuration ----------------------------------------------------
    def _build_config_group(self, data: dict) -> Adw.PreferencesGroup:
        settings = dict(data.get("settings") or {})
        group = Adw.PreferencesGroup(title=_("Configuration guidée"))
        group.set_description(
            _(
                "Nom d'hôte, domaine principal, certificat du site (étape 6), ports 587 et 465 chiffrés, IMAP 993, "
                "refus du relais ouvert. Chaque fichier est affiché avant validation."
            )
        )
        self._mail_domain = Adw.EntryRow(title=_("Domaine principal (exemple : example.org)"))
        self._mail_domain.set_text(str(settings.get("domain") or ""))
        self._mail_domain.set_show_apply_button(False)
        group.add(self._mail_domain)
        self._mail_hostname = Adw.EntryRow(title=_("Nom d'hôte (vide = mail.<domaine>)"))
        self._mail_hostname.set_text(str(settings.get("hostname") or ""))
        self._mail_hostname.set_show_apply_button(False)
        group.add(self._mail_hostname)

        cert_sites = self._sites_with_cert(data)
        self._mail_cert_sites = cert_sites
        self._mail_cert_combo = Adw.ComboRow(title=_("Site dont le certificat sert au TLS"))
        labels = [_("Aucun site avec certificat")] if not cert_sites else [str(site["name"]) for site in cert_sites]
        self._mail_cert_combo.set_model(Gtk.StringList.new(labels))
        current = str(settings.get("cert_site") or "")
        selected = 0
        for index, site in enumerate(cert_sites):
            if site["name"] == current:
                selected = index
        self._mail_cert_combo.set_selected(selected)
        group.add(self._mail_cert_combo)

        self._mail_submission = Adw.SwitchRow(title=_("Soumission 587 avec TLS et SASL"))
        self._mail_submission.set_active(bool(settings.get("submission", True)))
        group.add(self._mail_submission)
        self._mail_smtps = Adw.SwitchRow(title=_("SMTPS 465 (TLS implicite)"))
        self._mail_smtps.set_active(bool(settings.get("smtps", True)))
        group.add(self._mail_smtps)
        self._mail_imaps = Adw.SwitchRow(title=_("IMAPS 993 (IMAP chiffré uniquement)"))
        self._mail_imaps.set_active(bool(settings.get("imaps", True)))
        group.add(self._mail_imaps)
        self._mail_force = Adw.SwitchRow(title=_("Refuser les connexions non chiffrées"))
        self._mail_force.set_active(bool(settings.get("force_tls", True)))
        group.add(self._mail_force)

        self._mail_relay_mode = Adw.ComboRow(title=_("Envoi du courrier"))
        self._mail_relay_mode.set_model(
            Gtk.StringList.new([_("Direct (port 25 sortant)"), _("Relais SMTP sortant (fournisseur)")])
        )
        self._mail_relay_mode.set_selected(1 if settings.get("relay_mode") == "relay" else 0)
        group.add(self._mail_relay_mode)
        self._mail_relay_host = Adw.EntryRow(title=_("Serveur relais (exemple : smtp.fournisseur.net)"))
        self._mail_relay_host.set_text(str(settings.get("relay_host") or ""))
        self._mail_relay_host.set_show_apply_button(False)
        group.add(self._mail_relay_host)
        self._mail_relay_port = Adw.EntryRow(title=_("Port du relais"))
        self._mail_relay_port.set_text(str(settings.get("relay_port") or SUBMISSION_PORT))
        self._mail_relay_port.set_show_apply_button(False)
        group.add(self._mail_relay_port)
        self._mail_relay_user = Adw.EntryRow(title=_("Utilisateur du relais"))
        self._mail_relay_user.set_text(str(settings.get("relay_user") or ""))
        self._mail_relay_user.set_show_apply_button(False)
        group.add(self._mail_relay_user)
        self._mail_relay_password = Adw.PasswordEntryRow(title=_("Mot de passe du relais (secret 0600)"))
        group.add(self._mail_relay_password)
        self._mail_selector = Adw.EntryRow(title=_("Sélecteur DKIM"))
        self._mail_selector.set_text(str(settings.get("dkim_selector") or DEFAULT_SELECTOR))
        self._mail_selector.set_show_apply_button(False)
        group.add(self._mail_selector)

        self._mail_preview = Gtk.TextView()
        self._mail_preview.set_editable(False)
        self._mail_preview.set_cursor_visible(False)
        self._mail_preview.set_monospace(True)
        self._mail_preview.set_wrap_mode(Gtk.WrapMode.NONE)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(140)
        scroll.set_max_content_height(240)
        scroll.set_child(self._mail_preview)
        preview_label = Gtk.Label(label=_("Aperçu de /etc/postfix/main.cf généré avant validation."))
        preview_label.set_xalign(0)
        preview_label.add_css_class("dim-label")
        group.add(preview_label)
        preview_row = Adw.PreferencesRow()
        preview_row.set_activatable(False)
        preview_row.set_child(scroll)
        group.add(preview_row)
        group.add(
            self._button_row(
                [
                    self._make_button(_("Enregistrer la configuration"), "suggested-action", self._on_configure),
                    self._make_button(_("Générer la clé DKIM"), None, self._on_dkim),
                ]
            )
        )
        for row in (
            self._mail_domain,
            self._mail_hostname,
            self._mail_relay_host,
            self._mail_relay_port,
            self._mail_relay_user,
            self._mail_selector,
        ):
            row.connect("changed", lambda *_: self._update_config_preview())
        for widget in (
            self._mail_cert_combo,
            self._mail_relay_mode,
        ):
            widget.connect("notify::selected", lambda *_: self._update_config_preview())
        for switch in (self._mail_submission, self._mail_smtps, self._mail_imaps, self._mail_force):
            switch.connect("notify::active", lambda *_: self._update_config_preview())
        self._update_config_preview()
        return group

    def _config_params(self) -> dict:
        cert_sites = getattr(self, "_mail_cert_sites", [])
        index = int(self._mail_cert_combo.get_selected())
        cert_site = ""
        if cert_sites and 0 <= index < len(cert_sites):
            cert_site = str(cert_sites[index]["name"])
        relay_mode = "relay" if int(self._mail_relay_mode.get_selected()) == 1 else "direct"
        return {
            "domain": self._mail_domain.get_text().strip(),
            "hostname": self._mail_hostname.get_text().strip(),
            "cert_site": cert_site,
            "submission": bool(self._mail_submission.get_active()),
            "smtps": bool(self._mail_smtps.get_active()),
            "imaps": bool(self._mail_imaps.get_active()),
            "force_tls": bool(self._mail_force.get_active()),
            "relay_mode": relay_mode,
            "relay_host": self._mail_relay_host.get_text().strip(),
            "relay_port": self._mail_relay_port.get_text().strip(),
            "relay_user": self._mail_relay_user.get_text().strip(),
            "relay_password": self._mail_relay_password.get_text(),
            "dkim_selector": self._mail_selector.get_text().strip(),
        }

    def _update_config_preview(self) -> None:
        if not hasattr(self, "_mail_preview"):
            return
        buffer = self._mail_preview.get_buffer()
        params = self._config_params()
        if not params["domain"]:
            buffer.set_text(_("Renseigne le domaine principal et choisis un site avec certificat."))
            return
        try:
            clean = normalize_settings(params)
        except MailValidationError as exc:
            buffer.set_text(_("Invalide : {error}").format(error=exc))
            return
        try:
            cert = cert_info(clean["cert_site"])
        except MailValidationError:
            buffer.set_text(_("Certificat du site introuvable."))
            return
        buffer.set_text(render_postfix_main(clean, cert))

    # -- comptes ----------------------------------------------------------
    def _build_accounts_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Boîtes et redirections"))
        group.set_description(
            _(
                "Boîte aux lettres avec mot de passe généré affiché une seule fois et quota, ou boîte de redirection "
                "(alias) vers une adresse. La suppression sauvegarde le dossier mail."
            )
        )
        accounts = data.get("accounts", [])
        if not accounts:
            group.add(make_info_row(_("Aucun compte"), _("Crée une boîte ou un alias avec le formulaire ci-dessous.")))
            return group
        for account in accounts:
            address = str(account.get("address") or "")
            if account.get("kind") == "alias":
                subtitle = _("Redirection vers {target}").format(target=account.get("target") or "—")
                row = make_info_row(address, subtitle)
            else:
                subtitle = _("Boîte · quota {quota} Mo · dossier {home}").format(
                    quota=account.get("quota_mb", 0) if int(account.get("quota_mb") or 0) > 0 else _("illimité"),
                    home=account.get("home") or "—",
                )
                row = make_info_row(address, subtitle)
                change = Gtk.Button(label=_("Changer le mot de passe"))
                change.connect("clicked", lambda _b, name=address: self._confirm_password(name))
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
        group = Adw.PreferencesGroup(title=_("Créer un compte de messagerie"))
        self._create_kind = Adw.ComboRow(title=_("Type"))
        self._create_kind.set_model(Gtk.StringList.new([_("Boîte aux lettres"), _("Boîte de redirection (alias)")]))
        self._create_kind.set_selected(0)
        group.add(self._create_kind)
        self._create_local = Adw.EntryRow(title=_("Nom (avant le @, exemple : contact)"))
        self._create_local.set_show_apply_button(False)
        group.add(self._create_local)
        self._create_quota = Adw.EntryRow(title=_("Quota en Mo (0 = illimité)"))
        self._create_quota.set_text(str(DEFAULT_QUOTA_MB))
        self._create_quota.set_show_apply_button(False)
        group.add(self._create_quota)
        self._create_target = Adw.EntryRow(title=_("Adresse de redirection (alias)"))
        self._create_target.set_show_apply_button(False)
        group.add(self._create_target)
        self._create_preview = make_info_row(_("Commande équivalente"), _("Renseigne le nom du compte."))
        group.add(self._create_preview)
        group.add(self._button_row([self._make_button(_("Créer le compte"), "suggested-action", self._on_account_create)]))
        for row in (self._create_local, self._create_quota, self._create_target):
            row.connect("changed", lambda *_: self._update_create_preview())
        self._create_kind.connect("notify::selected", lambda *_: self._update_create_preview())
        self._update_create_preview()
        return group

    def _account_params(self) -> dict:
        domain = str((self._data or {}).get("settings", {}).get("domain") or "")
        return {
            "kind": "alias" if int(self._create_kind.get_selected()) == 1 else "mailbox",
            "local": self._create_local.get_text().strip(),
            "domain": domain,
            "quota_mb": self._create_quota.get_text().strip(),
            "target": self._create_target.get_text().strip(),
        }

    def _update_create_preview(self) -> None:
        if not hasattr(self, "_create_preview"):
            return
        params = self._account_params()
        domain = params["domain"] or "example.org"
        local = params["local"] or "<nom>"
        address = f"{local}@{domain}"
        if params["kind"] == "alias":
            text = _("aliases : {address} → {target} ; postmap et rechargement de Postfix").format(
                address=address, target=params["target"] or "<adresse>"
            )
        else:
            text = _(
                "dossier /var/vmail/{domain}/{local} ; mot de passe généré (secret 0600) ; fichier Dovecot ; "
                "vmailbox, postmap et rechargement"
            ).format(domain=domain, local=local)
        self._create_preview.set_subtitle(text)

    # -- DKIM et DNS ------------------------------------------------------
    def _build_dns_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("DKIM et DNS"))
        group.set_description(
            _(
                "Génère la clé DKIM par domaine, puis crée ces enregistrements chez ton fournisseur DNS. "
                "« Vérifier maintenant » interroge le DNS avec dig."
            )
        )
        records = dict(data.get("dns") or {})
        zone = str(data.get("zone") or "")
        public = dict(data.get("dkim_public") or {})
        domain = str((data.get("settings") or {}).get("domain") or "")
        if not public.get(domain):
            group.add(make_info_row(_("Clé DKIM"), _("Aucune clé DKIM pour ce domaine : clique sur « Générer la clé DKIM ».")))
        for key in DNS_ORDER:
            record = records.get(key)
            if not isinstance(record, dict):
                continue
            title = "{type} — {name}".format(type=record.get("type", ""), name=record.get("name", ""))
            row = make_info_row(title, str(record.get("value") or ""))
            copy = Gtk.Button(label=_("Copier"))
            copy.connect(
                "clicked",
                lambda _b, text=str(record.get("value") or ""): self.copy_text(
                    text, _("Valeur copiée dans le presse-papiers.")
                ),
            )
            self._buttons.append(copy)
            row.add_suffix(copy)
            group.add(row)
        verify = self._verify
        if verify:
            checks = dict(verify.get("checks") or {})
            for key in DNS_ORDER:
                if key not in checks:
                    continue
                item = checks[key]
                state = _("OK") if item.get("ok") else _("À corriger")
                detail = str(item.get("found") or _("Rien trouvé"))
                row = make_info_row(
                    _("Vérification {record}").format(record=key.upper()), detail if not item.get("ok") else _("Trouvé.")
                )
                row.add_suffix(make_pill(state, "success" if item.get("ok") else "warning"))
                group.add(row)
        buttons = [
            self._make_button(_("Copier la zone DNS"), None, lambda: self.copy_text(zone, _("Zone DNS copiée dans le presse-papiers."))),
            self._make_button(_("Vérifier maintenant"), None, self._on_verify),
        ]
        group.add(self._button_row(buttons))
        return group

    def _on_verify(self) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.dns.verify", {}, timeout=120)

        def done(result: Result) -> None:
            self._verify = dict(result.data)
            if result.data.get("all_ok"):
                self._window.toast(_("Tous les enregistrements DNS sont corrects."))
            else:
                self._window.toast(_("Certains enregistrements DNS sont à corriger."))

        self._run_action(_("Vérification des enregistrements DNS…"), work, done)

    def _on_dkim(self) -> None:
        params = self._config_params()
        domain = params["domain"] or str((self._data or {}).get("settings", {}).get("domain") or "")
        if not domain:
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=_("Renseigne d'abord le domaine principal."),
            )
            return
        confirm_action(
            self._window,
            heading=_("Générer la clé DKIM pour {domain} ?").format(domain=domain),
            body=_(
                "HostDeck va exécuter openssl genrsa 2048, écrire la clé privée en 0600 dans "
                "/etc/hostdeck/mail/dkim/, mettre à jour les tables OpenDKIM et redémarrer OpenDKIM si actif. "
                "La clé publique et l'enregistrement DNS seront affichés."
            ),
            confirm_label=_("Générer"),
            on_confirm=lambda: self._do_dkim({"domain": domain, "selector": params["dkim_selector"]}),
        )

    def _do_dkim(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.dkim.generate", params, timeout=120)

        def done(result: Result) -> None:
            self._window.toast(
                _("Clé DKIM générée : ajoute l'enregistrement TXT {record}.").format(
                    record=(result.data.get("dns") or {}).get("dkim", {}).get("name", "")
                )
            )

        self._run_action(_("Génération de la clé DKIM…"), work, done)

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
            heading=_("Installer Postfix, Dovecot et OpenDKIM ?"),
            body=_(
                "HostDeck va exécuter dnf install -y postfix dovecot opendkim, puis activer et démarrer les trois "
                "services avec systemctl enable --now."
            ),
            confirm_label=_("Installer"),
            on_confirm=self._do_install,
        )

    def _do_install(self) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.install", {}, timeout=960)

        def done(_result: Result) -> None:
            self._window.toast(_("Postfix, Dovecot et OpenDKIM sont installés."))

        self._run_action(_("Installation des services de messagerie…"), work, done)

    # -- configuration ----------------------------------------------------
    def _on_configure(self) -> None:
        params = self._config_params()
        try:
            clean = normalize_settings(params)
        except MailValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return
        if clean["relay_mode"] == "relay" and not params["relay_password"]:
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=esc(_("Mot de passe du relais requis pour le relais SMTP sortant.")),
            )
            return
        try:
            preview = render_postfix_main(clean, cert_info(clean["cert_site"]))
        except MailValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return
        body = (
            _(
                "HostDeck va sauvegarder la configuration puis écrire /etc/postfix/main.cf, /etc/postfix/master.cf, "
                "/etc/dovecot/local.conf, /etc/opendkim.conf et les tables ; il exécutera postfix check et doveconf -n "
                "puis rechargera les services (annulation si échec). Les identifiants du relais vont dans sasl_passwd "
                "(0600)."
            )
            + "\n\n"
            + preview
        )
        confirm_action(
            self._window,
            heading=_("Enregistrer la configuration de messagerie ?"),
            body=body,
            confirm_label=_("Enregistrer"),
            on_confirm=lambda: self._do_configure(params),
        )

    def _do_configure(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.configure", params, timeout=240)

        def done(result: Result) -> None:
            data = result.data
            reloaded = data.get("reloaded") or {}
            parts: list[str] = [_("Sauvegarde : {backup}").format(backup=data.get("backup") or "")]
            active = [name for name in ("postfix", "dovecot", "opendkim") if reloaded.get(name)]
            if active:
                parts.append(_("Services rechargés : {names}.").format(names=", ".join(active)))
            else:
                parts.append(_("Aucun service n'était actif : la configuration sera appliquée au démarrage."))
            checks = data.get("relay_checks") or []
            failed = [str(item.get("id")) for item in checks if not item.get("passed")]
            if failed:
                parts.append(_("Contrôles de sécurité à revoir : {ids}.").format(ids=", ".join(failed)))
            else:
                parts.append(_("Refus du relais ouvert vérifié."))
            show_message(self._window, heading=_("Configuration de messagerie enregistrée"), body="\n".join(parts))

        self._run_action(_("Enregistrement de la configuration de messagerie…"), work, done)

    # -- comptes ----------------------------------------------------------
    def _on_account_create(self) -> None:
        params = self._account_params()
        if not params["local"]:
            show_message(
                self._window,
                heading=error_title("invalid_params"),
                body=_("Renseigne le nom du compte (avant le @)."),
            )
            return
        if params["kind"] == "alias":
            if not params["target"]:
                show_message(
                    self._window,
                    heading=error_title("invalid_params"),
                    body=_("Renseigne l'adresse de redirection de l'alias."),
                )
                return
            heading = _("Créer l'alias {local} ?").format(local=params["local"])
            intro = _(
                "HostDeck va ajouter la redirection {local} → {target} dans /etc/hostdeck/mail/aliases, "
                "exécuter postmap puis recharger Postfix s'il est actif."
            ).format(local=params["local"], target=params["target"])
        else:
            heading = _("Créer la boîte {local} ?").format(local=params["local"])
            intro = _(
                "HostDeck va créer la boîte {local} avec un mot de passe généré affiché une seule fois, un quota de "
                "{quota} Mo et un dossier /var/vmail ; il met à jour Dovecot et Postfix (postmap) puis recharge les "
                "services actifs."
            ).format(local=params["local"], quota=params["quota_mb"] or "0")
        confirm_action(
            self._window,
            heading=heading,
            body=intro,
            confirm_label=_("Créer"),
            on_confirm=lambda: self._do_account_create(params),
        )

    def _do_account_create(self, params: dict) -> None:
        payload = {
            "local": params["local"],
            "domain": params["domain"],
            "kind": params["kind"],
            "quota_mb": params["quota_mb"],
        }
        if params["kind"] == "alias":
            payload["target"] = params["target"]

        def work() -> Result:
            return self._window.runner.call("mail.account.create", payload, timeout=180)

        def done(result: Result) -> None:
            data = result.data
            if data.get("kind") != "mailbox":
                self._window.toast(_("Alias {address} créé.").format(address=data.get("address") or ""))
                return
            secret = SecretWindow(
                self,
                heading=_("Mot de passe de {address}").format(address=data.get("address") or ""),
                login=str(data.get("address") or ""),
                kind=_("Messagerie"),
                password=str(data.get("password") or ""),
                note=_("Affiché une seule fois · secret root en 0600 : {path}").format(path=data.get("secret_path") or ""),
            )
            secret.present()

        self._run_action(_("Création du compte de messagerie…"), work, done)

    def _confirm_password(self, address: str) -> None:
        confirm_action(
            self._window,
            heading=_("Changer le mot de passe de {address} ?").format(address=address),
            body=_(
                "HostDeck va générer un nouveau mot de passe, réécrire le secret 0600 et le fichier Dovecot, puis "
                "recharger Dovecot s'il est actif. L'ancien mot de passe ne fonctionnera plus."
            ),
            confirm_label=_("Changer"),
            on_confirm=lambda: self._do_password(address),
        )

    def _do_password(self, address: str) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.account.password", {"address": address}, timeout=120)

        def done(result: Result) -> None:
            data = result.data
            secret = SecretWindow(
                self,
                heading=_("Nouveau mot de passe — {address}").format(address=address),
                login=address,
                kind=_("Messagerie"),
                password=str(data.get("password") or ""),
                note=_("Affiché une seule fois · secret root en 0600 : {path}").format(path=data.get("secret_path") or ""),
            )
            secret.present()

        self._run_action(_("Changement du mot de passe de {address}…").format(address=address), work, done)

    def _confirm_remove(self, account: dict) -> None:
        address = str(account.get("address") or "")
        if account.get("kind") == "alias":
            body = _(
                "HostDeck va retirer l'alias {address} de la configuration puis recharger Postfix s'il est actif."
            ).format(address=address)
        else:
            body = _(
                "HostDeck va sauvegarder le dossier mail de {address} dans /etc/hostdeck/backups/, retirer la boîte "
                "de Dovecot et Postfix, puis supprimer le dossier d'origine et le secret. Le compte système n'est pas touché."
            ).format(address=address)
        confirm_action(
            self._window,
            heading=_("Supprimer le compte {address} ?").format(address=address),
            body=body,
            confirm_label=_("Supprimer"),
            on_confirm=lambda: self._do_remove(address),
            destructive=True,
        )

    def _do_remove(self, address: str) -> None:
        def work() -> Result:
            return self._window.runner.call("mail.account.remove", {"address": address}, timeout=180)

        def done(result: Result) -> None:
            data = result.data
            if data.get("mailbox_backup"):
                self._window.toast(
                    _("Compte {address} supprimé. Dossier mail sauvegardé : {path}.").format(
                        address=address, path=data.get("mailbox_backup") or ""
                    )
                )
            else:
                self._window.toast(_("Compte {address} supprimé.").format(address=address))

        self._run_action(_("Suppression du compte {address}…").format(address=address), work, done)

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
