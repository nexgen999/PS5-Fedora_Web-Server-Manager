"""Page Conteneurs : Podman rootless ou rootful, images et conteneurs."""

from __future__ import annotations

import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from hostdeck.engine.containers import (  # noqa: E402
    ContainerValidationError,
    DEFAULT_MODE,
    DEFAULT_RESTART,
    ROOTFUL_WARNING,
    demo_containers,
    normalize_container,
    preview_command,
    proxy_prefill,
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

STATE_LABELS = {
    "running": N_("En cours"),
    "exited": N_("Arrêté"),
    "stopped": N_("Arrêté"),
    "created": N_("Créé"),
    "paused": N_("En pause"),
    "restarting": N_("Redémarrage"),
    "removing": N_("Suppression"),
}


def mb_text(mb: object) -> str:
    try:
        value = int(mb)
    except (TypeError, ValueError):
        value = 0
    return _("{value} Mo").format(value=value)


class ContainersPage(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._window = window
        self._busy = False
        self._loading = False
        self._data: dict | None = None
        self._buttons: list[Gtk.Button] = []
        self._groups: list[Adw.PreferencesGroup] = []
        self._form_widgets: list[Gtk.Widget] = []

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
            self._apply(demo_containers(self._window.paths))
            return
        self._loading = True
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        from hostdeck.engine.containers import collect_containers

        data = None
        error = None
        try:
            data = collect_containers(self._window.paths, self._window.runner)
        except Exception as exc:  # défensif
            error = str(exc)
        GLib.idle_add(self._finish, data, error)

    def _finish(self, data: dict | None, error: str | None) -> bool:
        self._loading = False
        if data is None:
            self._banner.set_title(_("Impossible de lire les conteneurs : {error}").format(error=error or "?"))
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
        self._form_widgets.clear()

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self._groups.append(group)
        self._preferences.add(group)

    def _apply(self, data: dict) -> None:
        self._data = data
        self._clear_groups()
        self._update_banner(data)
        self._add_group(self._build_status_group(data))
        if data.get("installed"):
            self._add_group(self._build_create_group(data))
            self._add_group(self._build_images_group(data))
            for container in data.get("containers", []):
                self._add_group(self._build_container_group(container, data))
        self._update_buttons()

    def _update_banner(self, data: dict) -> None:
        warnings = list(data.get("warnings", []))
        texts: list[str] = []
        if "demo" in warnings:
            texts.append(_("Mode démo : données d'exemple, aucune commande réelle n'est exécutée."))
        for code, text in (
            ("containers_list_failed", _("Impossible de lire les conteneurs gérés par Podman.")),
            ("containers_ps_failed", _("Impossible de lister les conteneurs.")),
            ("containers_images_failed", _("Impossible de lister les images.")),
            ("podman_version_failed", _("Version de Podman illisible.")),
            ("sites_list_failed", _("Impossible de lire la liste des sites pour le proxy.")),
        ):
            if code in warnings:
                texts.append(text)
        memory = data.get("memory") or {}
        if memory.get("exceeds"):
            texts.append(
                _(
                    "Mémoire estimée ({total} Mo) supérieure à la RAM disponible ({available} Mo) : "
                    "risque de manque de mémoire."
                ).format(total=memory.get("total_mb", 0), available=memory.get("available_mb", 0))
            )
        if texts:
            self._banner.set_title(" ".join(texts))
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _can_act(self, data: dict | None) -> bool:
        if data is None or self._window.demo or self._busy or self._loading:
            return False
        return bool(data.get("installed", False)) or data.get("mode") is not None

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

    def _combo_row(self, title: str, labels: list[str]) -> Adw.ComboRow:
        row = Adw.ComboRow(title=title)
        row.set_model(Gtk.StringList.new(labels))
        row.set_selected(0)
        return row

    # -- groupes ----------------------------------------------------------
    def _build_status_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Podman"))
        group.set_description(
            _(
                "Le mode rootless est le mode par défaut : les conteneurs tournent sans les droits root. "
                "Le mode rootful n'est activé que sur demande explicite, avec un avertissement clair."
            )
        )
        installed = bool(data.get("installed"))
        version = str(data.get("version") or "")
        group.add(make_info_row(_("Version"), version or _("Podman n'est pas installé")))
        mode = str(data.get("mode") or DEFAULT_MODE)
        mode_text = _("Rootless (sans droits root)") if mode == "rootless" else _("Rootful (avec les droits root)")
        group.add(make_info_row(_("Mode"), mode_text))
        if mode == "rootful":
            group.add(make_info_row(_("Avertissement"), ROOTFUL_WARNING))
        if not installed:
            self._docker_switch = Adw.SwitchRow(title=_("Installer aussi podman-docker (option)"))
            self._docker_switch.set_subtitle(_("Fournit la commande docker en lien vers podman."))
            group.add(self._docker_switch)
            group.add(self._button_row([self._make_button(_("Installer Podman"), "suggested-action", self._on_install)]))
            return group
        if mode == "rootless":
            button = self._make_button(_("Passer en mode rootful"), "destructive-action", self._on_switch_rootful)
        else:
            button = self._make_button(_("Revenir en mode rootless"), None, self._on_switch_rootless)
        group.add(self._button_row([button]))
        return group

    def _build_create_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Créer un conteneur"))
        group.set_description(
            _(
                "La commande équivalente est affichée avant validation. Politique de redémarrage : unless-stopped. "
                "Les volumes doivent être dans /srv/ ou /var/lib/hostdeck/."
            )
        )
        self._create_image = Adw.EntryRow(title=_("Image (exemple nginx:latest)"))
        self._create_image.set_show_apply_button(False)
        group.add(self._create_image)
        self._create_name = Adw.EntryRow(title=_("Nom du conteneur"))
        self._create_name.set_show_apply_button(False)
        group.add(self._create_name)
        self._create_ports = Adw.EntryRow(title=_("Ports (hôte:conteneur, séparés par des virgules)"))
        self._create_ports.set_show_apply_button(False)
        group.add(self._create_ports)

        env_label = Gtk.Label(label=_("Variables d'environnement (une par ligne, CLE=valeur)"))
        env_label.set_xalign(0)
        env_label.add_css_class("dim-label")
        group.add(env_label)
        self._create_env = Gtk.TextView()
        self._create_env.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._create_env.set_monospace(True)
        env_scroll = Gtk.ScrolledWindow()
        env_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        env_scroll.set_min_content_height(60)
        env_scroll.set_max_content_height(90)
        env_scroll.set_child(self._create_env)
        env_row = Adw.PreferencesRow()
        env_row.set_activatable(False)
        env_row.set_child(env_scroll)
        group.add(env_row)

        volumes_label = Gtk.Label(label=_("Volumes (un par ligne, chemin_hôte:chemin_conteneur[:ro])"))
        volumes_label.set_xalign(0)
        volumes_label.add_css_class("dim-label")
        group.add(volumes_label)
        self._create_volumes = Gtk.TextView()
        self._create_volumes.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._create_volumes.set_monospace(True)
        volumes_scroll = Gtk.ScrolledWindow()
        volumes_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        volumes_scroll.set_min_content_height(60)
        volumes_scroll.set_max_content_height(90)
        volumes_scroll.set_child(self._create_volumes)
        volumes_row = Adw.PreferencesRow()
        volumes_row.set_activatable(False)
        volumes_row.set_child(volumes_scroll)
        group.add(volumes_row)

        self._create_preview = make_info_row(_("Commande équivalente"), _("Renseigne l'image et le nom du conteneur."))
        group.add(self._create_preview)
        group.add(self._button_row([self._make_button(_("Créer le conteneur"), "suggested-action", self._on_create)]))

        self._create_image.connect("changed", lambda *_: self._update_create_preview())
        self._create_name.connect("changed", lambda *_: self._update_create_preview())
        self._create_ports.connect("changed", lambda *_: self._update_create_preview())
        self._create_env.get_buffer().connect("changed", lambda *_: self._update_create_preview())
        self._create_volumes.get_buffer().connect("changed", lambda *_: self._update_create_preview())
        return group

    def _create_params(self) -> dict:
        def text(buffer) -> str:
            start, end = buffer.get_bounds()
            return buffer.get_text(start, end, False)

        return {
            "image": self._create_image.get_text().strip(),
            "name": self._create_name.get_text().strip(),
            "ports": self._create_ports.get_text().strip(),
            "env": text(self._create_env.get_buffer()),
            "volumes": text(self._create_volumes.get_buffer()),
            "restart": DEFAULT_RESTART,
        }

    def _update_create_preview(self) -> None:
        if not hasattr(self, "_create_preview"):
            return
        params = self._create_params()
        if not params["image"] and not params["name"]:
            self._create_preview.set_subtitle(_("Renseigne l'image et le nom du conteneur."))
            self._create_preview.set_title(esc(_("Commande équivalente")))
            return
        try:
            command = preview_command(params)
        except ContainerValidationError as exc:
            self._create_preview.set_title(esc(_("Commande équivalente")))
            self._create_preview.set_subtitle(esc(_("Invalide : {error}").format(error=exc)))
            return
        self._create_preview.set_title(esc(_("Commande équivalente")))
        self._create_preview.set_subtitle(esc(command))

    def _build_images_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Images"))
        group.set_description(
            _("Recherche dans un registre, téléchargement par podman pull avec progression, suppression refusée si un conteneur utilise l'image.")
        )
        self._search_entry = Adw.EntryRow(title=_("Rechercher une image (exemple nginx)"))
        self._search_entry.set_show_apply_button(False)
        group.add(self._search_entry)
        group.add(
            self._button_row(
                [
                    self._make_button(_("Rechercher"), None, self._on_search),
                    self._make_button(_("Télécharger l'image"), "suggested-action", self._on_pull),
                ]
            )
        )
        group.add(make_info_row(_("Progression du téléchargement"), _("Affichée dans le bandeau et le rapport de podman pull.")))
        images = data.get("images", [])
        if not images:
            group.add(make_info_row(_("Aucune image"), _("Télécharge une image avec podman pull ou crée un conteneur.")))
            return group
        for image in images:
            title = str(image.get("name") or "<none>")
            row = make_info_row(title, _("Taille {size} · créée le {date}").format(size=image.get("size") or "—", date=format_timestamp(str(image.get("created") or "")) or "—"))
            remove = Gtk.Button(label=_("Supprimer"))
            remove.add_css_class("destructive-action")
            remove.connect("clicked", lambda _b, img=dict(image): self._confirm_remove_image(img))
            self._buttons.append(remove)
            row.add_suffix(remove)
            group.add(row)
        return group

    def _build_container_group(self, container: dict, data: dict) -> Adw.PreferencesGroup:
        name = str(container.get("name") or "")
        state = str(container.get("state") or "").lower()
        group = Adw.PreferencesGroup(title=name)
        group.set_description(_("Image {image} · {state}").format(image=container.get("image") or "—", state=container.get("status") or state or "—"))
        state_label = _(STATE_LABELS.get(state, N_("État inconnu")))
        pill = make_pill(state_label, "success" if state == "running" else "dim-label")
        pill.set_halign(Gtk.Align.START)
        group.add(pill)
        ports = container.get("ports") or []
        ports_text = ", ".join(f"{p.get('host_port')} → {p.get('container_port')}/{p.get('protocol', 'tcp')}" for p in ports) or _("Aucun")
        group.add(make_info_row(_("Ports publiés"), ports_text))
        created = format_timestamp(str(container.get("created_at") or "")) or str(container.get("created") or "—")
        group.add(make_info_row(_("Créé le"), created))
        group.add(make_info_row(_("Taille"), str(container.get("size") or "—")))
        group.add(make_info_row(_("Mémoire estimée"), mb_text(container.get("memory_mb", 0))))
        buttons: list[Gtk.Button] = []
        if state != "running":
            buttons.append(self._make_button(_("Démarrer"), "suggested-action", lambda n=name: self._confirm_action(n, "start")))
        else:
            buttons.append(self._make_button(_("Arrêter"), None, lambda n=name: self._confirm_action(n, "stop")))
        buttons.append(self._make_button(_("Redémarrer"), None, lambda n=name: self._confirm_action(n, "restart")))
        buttons.append(self._make_button(_("Journaux"), None, lambda n=name: self._show_logs(n)))
        if proxy_prefill(container) is not None and data.get("sites"):
            buttons.append(self._make_button(_("Exposer via un site"), None, lambda c=container: self._on_expose(c)))
        buttons.append(self._make_button(_("Supprimer"), "destructive-action", lambda n=name: self._confirm_action(n, "remove", destructive=True)))
        group.add(self._button_row(buttons))
        return group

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

    def _on_install(self) -> None:
        docker = bool(getattr(self, "_docker_switch", None) and self._docker_switch.get_active())
        packages = "podman slirp4netns fuse-overlayfs" + (" podman-docker" if docker else "")
        confirm_action(
            self._window,
            heading=_("Installer Podman ?"),
            body=_("HostDeck va exécuter dnf install -y {packages}, puis vérifier podman --version. Le mode rootless reste le mode par défaut.").format(packages=packages),
            confirm_label=_("Installer"),
            on_confirm=lambda: self._do_install(docker),
        )

    def _do_install(self, docker: bool) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.install", {"podman_docker": docker}, timeout=960)

        def done(result: Result) -> None:
            self._window.toast(_("Podman est installé : {version}.").format(version=result.data.get("version") or ""))

        self._run_action(_("Installation de Podman…"), work, done)

    def _on_switch_rootful(self) -> None:
        confirm_action(
            self._window,
            heading=_("Passer Podman en mode rootful ?"),
            body=ROOTFUL_WARNING,
            confirm_label=_("Passer en rootful"),
            on_confirm=lambda: self._do_set_mode("rootful"),
            destructive=True,
        )

    def _on_switch_rootless(self) -> None:
        confirm_action(
            self._window,
            heading=_("Revenir en mode rootless ?"),
            body=_("Les conteneurs créés en mode rootful ne seront plus listés en mode rootless. Le mode rootless est le mode recommandé."),
            confirm_label=_("Revenir en rootless"),
            on_confirm=lambda: self._do_set_mode("rootless"),
        )

    def _do_set_mode(self, mode: str) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.set_mode", {"mode": mode}, timeout=120)

        def done(result: Result) -> None:
            if result.data.get("changed"):
                message = _("Podman est passé en mode rootful. Les conteneurs tournent désormais avec les droits root.") if mode == "rootful" else _("Podman est revenu en mode rootless.")
            else:
                message = _("Podman est déjà dans ce mode.")
            self._window.toast(message)

        self._run_action(_("Enregistrement du mode Podman…"), work, done)

    def _on_search(self) -> None:
        term = self._search_entry.get_text().strip()
        if not term:
            show_message(self._window, heading=error_title("invalid_params"), body=_("Saisis un terme de recherche (exemple nginx)."))
            return

        def work() -> Result:
            return self._window.runner.call("containers.search", {"term": term}, timeout=90)

        def done(result: Result) -> None:
            window = SearchWindow(self, results=result.data.get("results", []), term=term)
            window.present()

        self._run_action(_("Recherche dans le registre…"), work, done)

    def _on_pull(self) -> None:
        image = self._search_entry.get_text().strip()
        if not image:
            show_message(self._window, heading=error_title("invalid_params"), body=_("Saisis le nom de l'image à télécharger (exemple nginx:latest)."))
            return
        confirm_action(
            self._window,
            heading=_("Télécharger l'image ?"),
            body=_("HostDeck va exécuter podman pull {image} et afficher la progression (couches copiées, manifeste).").format(image=image),
            confirm_label=_("Télécharger"),
            on_confirm=lambda: self._do_pull(image),
        )

    def _do_pull(self, image: str) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.pull", {"image": image}, timeout=960)

        def done(result: Result) -> None:
            progress = result.data.get("progress") or []
            lines = [
                _("Image téléchargée : {image}").format(image=result.data.get("image") or image),
                _("Étapes de progression : {steps}").format(steps=result.data.get("steps", len(progress))),
            ]
            lines += progress[-8:]
            show_message(self._window, heading=_("Téléchargement terminé"), body="\n".join(lines))

        self._run_action(_("Téléchargement de l'image {image}…").format(image=image), work, done)

    def _on_create(self) -> None:
        params = self._create_params()
        try:
            clean = normalize_container(params)
        except ContainerValidationError as exc:
            show_message(self._window, heading=error_title("invalid_params"), body=esc(str(exc)))
            return
        command = preview_command(params)
        body = _(
            "HostDeck va exécuter la commande suivante, sans shell, puis vérifier que le conteneur « {name} » existe. "
            "La configuration des conteneurs est sauvegardée avant et la création est annulée en cas d'échec :\n\n{command}"
        ).format(name=clean["name"], command=command)
        confirm_action(
            self._window,
            heading=_("Créer le conteneur ?"),
            body=body,
            confirm_label=_("Créer"),
            on_confirm=lambda: self._do_create(params),
        )

    def _do_create(self, params: dict) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.create", params, timeout=360)

        def done(result: Result) -> None:
            body = "\n".join(
                [
                    _("Conteneur : {name}").format(name=result.data.get("name") or ""),
                    _("Commande : {command}").format(command=result.data.get("command") or ""),
                    _("Sauvegarde : {backup}").format(backup=result.data.get("backup") or ""),
                ]
            )
            show_message(self._window, heading=_("Conteneur créé"), body=body)

        self._run_action(_("Création du conteneur…"), work, done)

    def _confirm_action(self, name: str, verb: str, *, destructive: bool = False) -> None:
        labels = {
            "start": (_("Démarrer le conteneur ?"), _("Démarrer"), _("HostDeck va exécuter podman start {name} puis vérifier que le conteneur tourne.")),
            "stop": (_("Arrêter le conteneur ?"), _("Arrêter"), _("HostDeck va exécuter podman stop {name} puis vérifier l'arrêt. Le service rendu par le conteneur sera indisponible.")),
            "restart": (_("Redémarrer le conteneur ?"), _("Redémarrer"), _("HostDeck va exécuter podman restart {name} puis vérifier que le conteneur tourne.")),
            "remove": (_("Supprimer le conteneur ?"), _("Supprimer"), _("HostDeck va sauvegarder la configuration puis exécuter podman rm -f {name}. Cette action est irréversible.")),
        }
        heading, confirm_label, template = labels[verb]
        confirm_action(
            self._window,
            heading=heading,
            body=template.format(name=name),
            confirm_label=confirm_label,
            on_confirm=lambda: self._do_action(name, verb),
            destructive=destructive,
        )

    def _do_action(self, name: str, verb: str) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.action", {"name": name, "verb": verb}, timeout=240)

        def done(result: Result) -> None:
            texts = {
                "start": _("Conteneur « {name} » démarré."),
                "stop": _("Conteneur « {name} » arrêté."),
                "restart": _("Conteneur « {name} » redémarré."),
                "remove": _("Conteneur « {name} » supprimé."),
            }
            self._window.toast(texts[verb].format(name=name))

        busy = {
            "start": _("Démarrage du conteneur {name}…"),
            "stop": _("Arrêt du conteneur {name}…"),
            "restart": _("Redémarrage du conteneur {name}…"),
            "remove": _("Suppression du conteneur {name}…"),
        }[verb].format(name=name)
        self._run_action(busy, work, done)

    def _confirm_remove_image(self, image: dict) -> None:
        name = str(image.get("name") or "")
        confirm_action(
            self._window,
            heading=_("Supprimer l'image ?"),
            body=_("HostDeck va sauvegarder la configuration puis exécuter podman rmi {image}. La suppression est refusée si un conteneur utilise cette image.").format(image=name),
            confirm_label=_("Supprimer"),
            on_confirm=lambda: self._do_remove_image(name),
            destructive=True,
        )

    def _do_remove_image(self, image: str) -> None:
        def work() -> Result:
            return self._window.runner.call("containers.remove_image", {"image": image}, timeout=240)

        def done(result: Result) -> None:
            self._window.toast(_("Image « {image} » supprimée.").format(image=result.data.get("image") or image))

        self._run_action(_("Suppression de l'image {image}…").format(image=image), work, done)

    def _show_logs(self, name: str) -> None:
        if self._busy:
            return

        def work() -> Result:
            return self._window.runner.call("containers.logs", {"name": name}, timeout=90)

        def done(result: Result) -> None:
            window = LogsWindow(self, name=name, output=str(result.data.get("output") or ""))
            window.present()

        self._run_action(_("Lecture des journaux de {name}…").format(name=name), work, done)

    def _on_expose(self, container: dict) -> None:
        prefill = proxy_prefill(container)
        sites = list((self._data or {}).get("sites", []))
        if prefill is None or not sites:
            show_message(self._window, heading=error_title("invalid_params"), body=_("Aucun port publié ou aucun site disponible pour exposer ce conteneur."))
            return
        window = SiteChoiceWindow(self, sites=sites, prefill=prefill, container=container)
        window.present()

    def choose_site(self, site: dict, prefill: dict) -> None:
        page = getattr(self._window, "_pages", {}).get("sites")
        if page is None:
            self._window.toast(_("Ouvre la page Sites pour gérer les emplacements proxy."))
            return
        from hostdeck.ui.pages.sites import ProxyEditor

        existing = site.get("proxies") if isinstance(site.get("proxies"), list) else []
        updated = dict(site)
        updated["proxies"] = [*existing, dict(prefill)]
        self._window.show_page("sites")
        editor = ProxyEditor(page, site=updated)
        page.proxy_editor = editor
        editor.present()

    def copy_text(self, text: str, message: str) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
            self._window.toast(message)
        except Exception as exc:
            show_message(self._window, heading=error_title("internal_error"), body=_("Copie impossible : {error}").format(error=exc))


class SearchWindow(Adw.Window):
    """Résultats de recherche d'images : choisir pour préremplir ou télécharger."""

    def __init__(self, page: ContainersPage, *, results: list[dict], term: str) -> None:
        super().__init__()
        self._page = page
        self.set_title(_("Résultats pour {term}").format(term=term))
        self.set_transient_for(page._window)
        self.set_modal(True)
        self.set_default_size(640, 500)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        close_button = Gtk.Button(label=_("Fermer"))
        close_button.connect("clicked", lambda *_: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        if not results:
            empty = Gtk.Label(label=_("Aucun résultat dans le registre."))
            empty.set_xalign(0)
            box.append(empty)
        for item in results:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            label = Gtk.Label(label=f"{item.get('name', '')} — {item.get('description', '')}")
            label.set_xalign(0)
            label.set_hexpand(True)
            label.set_wrap(True)
            row.append(label)
            use_button = Gtk.Button(label=_("Utiliser"))
            use_button.connect("clicked", lambda _b, name=str(item.get("name", "")): self._use(name))
            row.append(use_button)
            box.append(row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(box)
        toolbar.set_content(scroll)
        self.set_content(toolbar)

    def _use(self, name: str) -> None:
        if hasattr(self._page, "_create_image"):
            self._page._create_image.set_text(name)
        if hasattr(self._page, "_search_entry"):
            self._page._search_entry.set_text(name)
        self.close()


class LogsWindow(Adw.Window):
    """Journaux d'un conteneur : 200 dernières lignes."""

    def __init__(self, page: ContainersPage, *, name: str, output: str) -> None:
        super().__init__()
        self._page = page
        self._output = output or ""
        self.set_title(_("Journaux — {name}").format(name=name))
        self.set_transient_for(page._window)
        self.set_modal(True)
        self.set_default_size(760, 560)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        copy_button = Gtk.Button(label=_("Copier"))
        copy_button.connect("clicked", lambda *_: self._page.copy_text(self._output, _("Journaux copiés dans le presse-papiers.")))
        header.pack_start(copy_button)
        close_button = Gtk.Button(label=_("Fermer"))
        close_button.connect("clicked", lambda *_: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)
        view = Gtk.TextView()
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_monospace(True)
        view.set_wrap_mode(Gtk.WrapMode.NONE)
        view.get_buffer().set_text(self._output or _("Aucun journal."))
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(view)
        toolbar.set_content(scroll)
        self.set_content(toolbar)


class SiteChoiceWindow(Adw.Window):
    """Choix du site qui exposera le conteneur via un emplacement proxy."""

    def __init__(self, page: ContainersPage, *, sites: list[dict], prefill: dict, container: dict) -> None:
        super().__init__()
        self._page = page
        self._sites = sites
        self._prefill = prefill
        name = str(container.get("name") or "")
        self.set_title(_("Exposer {name} via un site").format(name=name))
        self.set_transient_for(page._window)
        self.set_modal(True)
        self.set_default_size(520, 380)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        close_button = Gtk.Button(label=_("Annuler"))
        close_button.connect("clicked", lambda *_: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        intro = Gtk.Label(
            label=_("Choisis le site qui recevra l'emplacement proxy {path} → {target}. L'éditeur de proxy s'ouvrira prérempli.").format(
                path=prefill.get("path", ""), target=prefill.get("target", "")
            )
        )
        intro.set_xalign(0)
        intro.set_wrap(True)
        box.append(intro)
        for site in sites:
            site_name = str(site.get("name") or "")
            domains = ", ".join(str(d) for d in (site.get("domains") or []))
            button = Gtk.Button(label=f"{site_name} — {domains}")
            button.connect("clicked", lambda _b, chosen=dict(site): self._choose(chosen))
            box.append(button)
        toolbar.set_content(box)
        self.set_content(toolbar)

    def _choose(self, site: dict) -> None:
        self.close()
        self._page.choose_site(site, self._prefill)
