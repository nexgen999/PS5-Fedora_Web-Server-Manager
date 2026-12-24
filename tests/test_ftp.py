import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.ftp import (
    ACCOUNTS_MARKER,
    DEFAULT_BANNER,
    DEFAULT_PASSIVE_MAX,
    DEFAULT_PASSIVE_MIN,
    FtpValidationError,
    collect_ftp,
    demo_ftp,
    generate_password,
    normalize_settings,
    parse_accounts,
    parse_settings,
    passive_port_spec,
    render_accounts,
    render_banner,
    render_dropin,
    render_secret,
    render_settings_file,
    render_sftp_config,
    render_user_config,
    render_userlist,
    render_vsftpd_config,
    validate_banner,
    validate_login,
    validate_max_per_ip,
    validate_max_rate_kb,
    validate_passive_range,
    validate_site_for_account,
)
from hostdeck.engine.demo import DEMO_WARNING
from hostdeck.engine.runner import Result
from hostdeck.helper import ftp_actions
from hostdeck.helper.server import ActionError, CommandResult, execute

VSFTPD = "/usr/sbin/vsftpd"
DNF = "/usr/bin/dnf"
SSHD = "/usr/sbin/sshd"
USERADD = "/usr/sbin/useradd"
USERDEL = "/usr/sbin/userdel"
USERMOD = "/usr/sbin/usermod"
CHPASSWD = "/usr/sbin/chpasswd"
CHMOD = "/usr/bin/chmod"
FIREWALL = "/usr/bin/firewall-cmd"

WHICH = {
    "vsftpd": VSFTPD,
    "dnf": DNF,
    "sshd": SSHD,
    "useradd": USERADD,
    "userdel": USERDEL,
    "usermod": USERMOD,
    "chpasswd": CHPASSWD,
    "chmod": CHMOD,
    "firewall-cmd": FIREWALL,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []
        self.handler = handler

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        self.inputs.append(input_text)
        answer = self.handler(list(argv), input_text)
        return answer if answer is not None else res()

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]


def make_handler(state: dict):
    def handler(argv, input_text):
        if not argv:
            return None
        name = argv[0]
        if name == VSFTPD:
            return res(0, "", "vsftpd: version 3.0.5\n")
        if name == DNF:
            state.setdefault("dnf_calls", []).append(list(argv))
            if state.get("dnf_fail"):
                return res(1, "", "paquet introuvable\n")
            return res(0)
        if name == "systemctl":
            action = argv[1] if len(argv) > 1 else ""
            unit = argv[-1] if len(argv) > 2 else ""
            if action == "is-active":
                active = state.get("active", True) if unit == "vsftpd" else state.get("sshd_active", True)
                return res(0, "active\n") if active else res(3, "inactive\n")
            if action == "is-enabled":
                enabled = state.get("enabled", True) if unit == "vsftpd" else state.get("sshd_active", True)
                return res(0, "enabled\n") if enabled else res(1, "disabled\n")
            if action == "restart":
                if state.get("restart_fail_once"):
                    state["restart_fail_once"] = False
                    return res(1, "", "échec du redémarrage\n")
                if state.get("restart_fail"):
                    return res(1, "", "échec du redémarrage\n")
                state["active"] = True
                return res(0)
            if action == "enable":
                if state.get("start_fail"):
                    return res(1, "", "échec du démarrage\n")
                state["active"] = True
                state["enabled"] = True
                return res(0)
            if action == "disable":
                state["active"] = False
                state["enabled"] = False
                return res(0)
            if action == "stop":
                state["active"] = False
                return res(0)
            if action == "start":
                state["active"] = True
                return res(0)
            if action == "reload":
                if state.get("reload_fail"):
                    return res(1, "", "échec du rechargement\n")
                state.setdefault("reloads", []).append(list(argv))
                return res(0)
            if action == "daemon-reload":
                return res(0)
            return res(0)
        if name == FIREWALL:
            if argv[1:2] == ["--state"]:
                if state.get("firewall", True):
                    return res(0, "running\n")
                return res(252, "", "not running\n")
            if "--permanent" in argv and any(a.startswith("--add-port=") for a in argv):
                state["firewall_ports"] = [a for a in argv if a.startswith("--add-port=")]
                return res(0)
            if argv[1:2] == ["--reload"]:
                return res(0)
            return res(0)
        if name == "id":
            login = argv[-1]
            return res(0, "1001\n") if login in state.setdefault("users", set()) else res(1, "", "no such user\n")
        if name == USERADD:
            if state.get("useradd_fail"):
                return res(1, "", "useradd a échoué\n")
            login = argv[-1]
            state.setdefault("useradd_calls", []).append(list(argv))
            state.setdefault("users", set()).add(login)
            return res(0)
        if name == USERDEL:
            login = argv[-1]
            state.setdefault("userdel_calls", []).append(list(argv))
            state.setdefault("users", set()).discard(login)
            return res(0)
        if name == CHPASSWD:
            state.setdefault("chpasswd_inputs", []).append(input_text or "")
            if state.get("chpasswd_fail"):
                return res(1, "", "chpasswd a échoué\n")
            login, _, password = (input_text or "").strip().partition(":")
            state.setdefault("passwords", {})[login] = password
            return res(0)
        if name == USERMOD:
            state.setdefault("usermod_calls", []).append(list(argv))
            return res(0)
        if name == CHMOD:
            state.setdefault("chmod_calls", []).append(list(argv))
            return res(0)
        if name == SSHD:
            if state.get("sshd_test_fail"):
                return res(1, "", "bad configuration option\n")
            state["sshd_test_calls"] = state.get("sshd_test_calls", 0) + 1
            return res(0)
        return None

    handler.state = state  # type: ignore[attr-defined]
    return handler


class FtpCommon(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.addCleanup(shutil.rmtree, base, True)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc-hostdeck"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.paths.etc.mkdir(parents=True, exist_ok=True)
        self.paths.sites_dir.mkdir(parents=True, exist_ok=True)
        self.root = base / "root"
        (self.root / "tmp").mkdir(parents=True)
        self.write_site("blog", "/srv/www/hostdeck/blog", cert="selfsigned")
        crt = self.root / "etc/pki/tls/certs/hostdeck-blog.crt"
        crt.parent.mkdir(parents=True, exist_ok=True)
        crt.write_text("certificat", encoding="utf-8")
        key = self.root / "etc/pki/tls/private/hostdeck-blog.key"
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text("clé", encoding="utf-8")
        self.docroot = self.root / "srv/www/hostdeck/blog"
        self.docroot.mkdir(parents=True, exist_ok=True)
        (self.docroot / "index.php").write_text("<?php echo 'ok';", encoding="utf-8")

    def write_site(self, name: str, docroot: str, *, cert: str = "none") -> None:
        meta = self.paths.sites_dir / f"{name}.json"
        meta.write_text(
            json.dumps(
                {
                    "hostdeck_site": "hostdeck-site",
                    "name": name,
                    "domains": [f"{name}.example.org"],
                    "docroot": docroot,
                    "server": "apache",
                    "php": "8.5",
                    "cert": cert,
                }
            ),
            encoding="utf-8",
        )

    def make_run(self, **state_init):
        state = {"active": True, "enabled": True, "firewall": True, "sshd_active": True, "users": set()}
        state.update(state_init)
        return FakeRun(make_handler(state)), state

    def run_action(self, action: str, params: dict, run: FakeRun, *, is_root: bool = True, which=None):
        return execute(
            action,
            params,
            paths=self.paths,
            is_root=is_root,
            root=self.root,
            run=run,
            which=(WHICH if which is None else which).get,
            root_user="alice",
        )

    def journal_entries(self) -> list[dict]:
        path = self.paths.journal_system
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def ftp_file(self, name: str) -> Path:
        return self.paths.etc / "ftp" / name

    def sftp_conf(self) -> Path:
        return self.root / "etc/ssh/sshd_config.d/hostdeck-sftp.conf"


class FtpEngineTest(unittest.TestCase):
    def test_login_validation(self):
        self.assertEqual(validate_login(" blog-web "), "blog-web")
        for bad in ("", "ab", "-blog", "Blog", "a b", "a_b", "root", "sshd", "x" * 32, None):
            with self.assertRaises(FtpValidationError):
                validate_login(bad)

    def test_passive_range(self):
        self.assertEqual(validate_passive_range("40000", "40100"), (40000, 40100))
        self.assertEqual(validate_passive_range(None, None) if False else validate_passive_range(20000, 20010), (20000, 20010))
        for low, high in ((1023, 40000), (40000, 40100 + 1001), (40100, 40000), ("abc", "40100"), (True, 40000)):
            with self.assertRaises(FtpValidationError):
                validate_passive_range(low, high)

    def test_banner_and_limits(self):
        self.assertEqual(validate_banner(""), DEFAULT_BANNER)
        self.assertEqual(validate_banner("  Bonjour  "), "Bonjour")
        for bad in ("x" * 201, "ligne1\nligne2", "tab\there"):
            with self.assertRaises(FtpValidationError):
                validate_banner(bad)
        self.assertEqual(validate_max_per_ip(""), 4)
        self.assertEqual(validate_max_per_ip("10"), 10)
        for bad in (0, 51, "x", True):
            with self.assertRaises(FtpValidationError):
                validate_max_per_ip(bad)
        self.assertEqual(validate_max_rate_kb(""), 0)
        self.assertEqual(validate_max_rate_kb("512"), 512)
        for bad in (-1, 1000001, "x"):
            with self.assertRaises(FtpValidationError):
                validate_max_rate_kb(bad)

    def test_normalize_settings(self):
        default = normalize_settings({})
        self.assertEqual(default["passive_min"], DEFAULT_PASSIVE_MIN)
        self.assertEqual(default["passive_max"], DEFAULT_PASSIVE_MAX)
        self.assertFalse(default["tls"])
        tls = normalize_settings({"tls": True, "force_tls": True, "cert_site": "blog", "max_rate_kb": 512})
        self.assertEqual(tls["cert_site"], "blog")
        self.assertTrue(tls["force_tls"])
        with self.assertRaises(FtpValidationError):
            normalize_settings({"tls": True})
        with self.assertRaises(FtpValidationError):
            normalize_settings({"tls": True, "force_tls": True, "cert_site": ""})
        with self.assertRaises(FtpValidationError):
            normalize_settings({"force_tls": True})
        with self.assertRaises(FtpValidationError):
            normalize_settings({"tls": "oui"})

    def test_account_params_validation(self):
        clean = validate_site_for_account({"login": "blog-web", "site": "blog", "writable": True})
        self.assertEqual(clean, {"login": "blog-web", "site": "blog", "writable": True})
        with self.assertRaises(FtpValidationError):
            validate_site_for_account({"login": "blog-web", "site": "Blog!"})
        with self.assertRaises(FtpValidationError):
            validate_site_for_account({"login": "blog-web", "site": "blog", "writable": "oui"})

    def test_render_vsftpd_config(self):
        clean = normalize_settings({})
        text = render_vsftpd_config(clean)
        for line in (
            "listen=YES",
            "anonymous_enable=NO",
            "local_enable=YES",
            "chroot_local_user=YES",
            "allow_writeable_chroot=YES",
            "userlist_file=/etc/hostdeck/ftp/users.txt",
            "user_config_dir=/etc/hostdeck/ftp/users",
            "pasv_min_port=40000",
            "pasv_max_port=40100",
            "banner_file=/etc/hostdeck/ftp/banner.txt",
            "max_per_ip=4",
            "local_max_rate=0",
            "ssl_enable=NO",
        ):
            self.assertIn(line, text.splitlines())
        self.assertNotIn("rsa_cert_file", text)
        secure = normalize_settings({"tls": True, "force_tls": True, "cert_site": "blog", "max_rate_kb": 512})
        cert = {"site": "blog", "crt": "/etc/pki/tls/certs/hostdeck-blog.crt", "key": "/etc/pki/tls/private/hostdeck-blog.key"}
        text = render_vsftpd_config(secure, cert)
        self.assertIn("ssl_enable=YES", text)
        self.assertIn("rsa_cert_file=/etc/pki/tls/certs/hostdeck-blog.crt", text)
        self.assertIn("rsa_private_key_file=/etc/pki/tls/private/hostdeck-blog.key", text)
        self.assertIn("force_local_logins_ssl=YES", text)
        self.assertIn("force_local_data_ssl=YES", text)
        self.assertIn("local_max_rate=524288", text)
        optional = render_vsftpd_config(normalize_settings({"tls": True, "cert_site": "blog"}), cert)
        self.assertIn("force_local_logins_ssl=NO", optional)

    def test_render_simple_files(self):
        self.assertEqual(render_banner(" Bonjour "), "Bonjour\n")
        self.assertIn("write_enable=YES", render_user_config(True))
        self.assertIn("write_enable=NO", render_user_config(False))
        self.assertEqual(render_userlist(["b-web", "a-web", "b-web"]), "a-web\nb-web\n")
        self.assertEqual(render_userlist([]), "")
        dropin = render_dropin()
        self.assertIn("[Service]", dropin)
        self.assertIn("ExecStart=", dropin)
        self.assertIn("ExecStart=/usr/sbin/vsftpd /etc/hostdeck/ftp/vsftpd.conf", dropin)

    def test_render_sftp_config(self):
        empty = render_sftp_config([])
        self.assertIn("# Aucun compte SFTP.", empty)
        accounts = [
            {"login": "blog-web", "kind": "ftp", "docroot": "/srv/www/hostdeck/blog"},
            {"login": "blog-sftp", "kind": "sftp", "docroot": "/srv/www/hostdeck/blog"},
        ]
        text = render_sftp_config(accounts)
        self.assertIn("Match User blog-sftp", text)
        self.assertIn("ChrootDirectory /srv/www/hostdeck/blog", text)
        self.assertIn("ForceCommand internal-sftp", text)
        self.assertIn("AllowTcpForwarding no", text)
        self.assertNotIn("blog-web", text)
        self.assertIn("hostdeck-sftp", text.splitlines()[0] if False else text)

    def test_accounts_roundtrip(self):
        accounts = [
            {"login": "blog-web", "kind": "ftp", "site": "blog", "docroot": "/srv/www/hostdeck/blog", "writable": True, "created_at": "2026-12-24T01:00:00+01:00"},
            {"login": "blog-sftp", "kind": "sftp", "site": "blog", "docroot": "/srv/www/hostdeck/blog", "writable": False, "created_at": "2026-12-24T01:05:00+01:00"},
        ]
        text = render_accounts(accounts)
        self.assertEqual(json.loads(text)["hostdeck_ftp"], ACCOUNTS_MARKER)
        parsed = parse_accounts(text)
        self.assertEqual([item["login"] for item in parsed], ["blog-sftp", "blog-web"])
        self.assertEqual(parsed[1]["writable"], True)
        self.assertEqual(parse_accounts("pas du json"), [])
        self.assertEqual(parse_accounts('{"hostdeck_ftp": "autre", "accounts": []}'), [])
        bad = json.dumps(
            {
                "hostdeck_ftp": ACCOUNTS_MARKER,
                "accounts": [
                    {"login": "root", "kind": "ftp", "docroot": "/srv/x"},
                    {"login": "blog-web", "kind": "ftp", "docroot": "/etc"},
                    {"login": "blog-web", "kind": "autre", "docroot": "/srv/www/hostdeck/blog"},
                    {"login": "blog-ok", "kind": "ftp", "docroot": "/srv/www/hostdeck/blog"},
                ],
            }
        )
        self.assertEqual([item["login"] for item in parse_accounts(bad)], ["blog-ok"])

    def test_settings_roundtrip_and_secret(self):
        settings = normalize_settings({"tls": True, "cert_site": "blog", "max_per_ip": 8, "banner": "Salut"})
        parsed = parse_settings(render_settings_file(settings))
        self.assertEqual(parsed["max_per_ip"], 8)
        self.assertEqual(parsed["banner"], "Salut")
        self.assertTrue(parsed["tls"])
        self.assertEqual(parse_settings("pas du json")["passive_min"], DEFAULT_PASSIVE_MIN)
        self.assertFalse(parse_settings("{}")["tls"])
        secret = render_secret("blog-web", "ftp", "blog", "/srv/www/hostdeck/blog", "MotDePasse123", "2026-12-24T01:00:00+01:00")
        self.assertIn("Mot de passe : MotDePasse123", secret)
        self.assertIn("Protocole : FTP", secret)
        password = generate_password()
        self.assertGreaterEqual(len(password), 20)
        self.assertTrue(any(c.isdigit() for c in password))
        self.assertEqual(passive_port_spec({"passive_min": 40000, "passive_max": 40100}), "40000-40100")

    def test_collect_and_demo(self):
        class FakeRunner:
            def __init__(self, ok=True, sites_ok=True):
                self.ok = ok
                self.sites_ok = sites_ok
                self.calls = []

            def call(self, action, params=None, **kwargs):
                self.calls.append((action, params))
                if action == "ftp.list":
                    if not self.ok:
                        return Result(False, code="x", message="erreur")
                    return Result(True, {"installed": True, "active": True, "accounts": [{"login": "blog-web"}], "warnings": []})
                if action == "sites.list":
                    if not self.sites_ok:
                        return Result(False, code="x", message="?")
                    return Result(True, {"sites": [{"name": "blog"}]})
                return Result(False, code="x", message="?")

        paths = Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"})
        data = collect_ftp(paths, FakeRunner())
        self.assertTrue(data["installed"])
        self.assertEqual(data["sites"][0]["name"], "blog")
        self.assertEqual([call[0] for call in FakeRunner().calls], [])
        failed = collect_ftp(paths, FakeRunner(ok=False, sites_ok=False))
        self.assertIn("ftp_list_failed", failed["warnings"])
        self.assertIn("sites_list_failed", failed["warnings"])
        self.assertFalse(failed["installed"])
        self.assertEqual(failed["settings"]["passive_min"], DEFAULT_PASSIVE_MIN)
        demo = demo_ftp()
        self.assertIn(DEMO_WARNING, demo["warnings"])
        self.assertEqual(len(demo["accounts"]), 2)
        self.assertTrue(demo["settings"]["tls"])
        self.assertEqual(demo["sites"][0]["name"], "blog")


class FtpActionsTest(FtpCommon):
    def test_list_not_installed(self):
        run, _state = self.make_run()
        data = self.run_action("ftp.list", {}, run, which={})
        self.assertFalse(data["installed"])
        self.assertFalse(data["sshd"]["installed"])
        self.assertEqual(data["accounts"], [])

    def test_list_installed(self):
        run, _state = self.make_run()
        data = self.run_action("ftp.list", {}, run)
        self.assertTrue(data["installed"])
        self.assertEqual(data["version"], "vsftpd: version 3.0.5")
        self.assertTrue(data["active"])
        self.assertTrue(data["enabled"])
        self.assertTrue(data["sshd"]["installed"])
        self.assertTrue(data["sshd"]["active"])
        self.assertEqual(data["settings"]["passive_max"], DEFAULT_PASSIVE_MAX)
        self.assertEqual(data["accounts"], [])

    def test_list_needs_no_root_and_reports_accounts(self):
        run, state = self.make_run()
        state["users"].add("blog-web")
        (self.ftp_file("accounts.json")).parent.mkdir(parents=True, exist_ok=True)
        self.ftp_file("accounts.json").write_text(
            render_accounts(
                [
                    {"login": "blog-web", "kind": "ftp", "site": "blog", "docroot": "/srv/www/hostdeck/blog", "writable": True, "created_at": ""},
                    {"login": "blog-sftp", "kind": "sftp", "site": "blog", "docroot": "/srv/www/hostdeck/blog", "writable": False, "created_at": ""},
                ]
            ),
            encoding="utf-8",
        )
        data = self.run_action("ftp.list", {}, run, is_root=False)
        by_login = {item["login"]: item for item in data["accounts"]}
        self.assertTrue(by_login["blog-web"]["exists"])
        self.assertFalse(by_login["blog-sftp"]["exists"])
        self.assertEqual(by_login["blog-sftp"]["kind"], "sftp")

    def test_install_success(self):
        run, _state = self.make_run()
        no_vsftpd = {k: v for k, v in WHICH.items() if k != "vsftpd"}
        data = self.run_action("ftp.install", {}, run, which=no_vsftpd)
        self.assertEqual(data["packages"], ["vsftpd"])
        self.assertIn("vsftpd", data["version"])
        self.assertTrue(data["active"])
        self.assertEqual(run.count([DNF, "install", "-y", "vsftpd"]), 1)
        self.assertEqual(run.count(["systemctl", "enable", "--now", "vsftpd"]), 1)
        config = self.ftp_file("vsftpd.conf").read_text(encoding="utf-8")
        self.assertIn("chroot_local_user=YES", config)
        self.assertIn("anonymous_enable=NO", config)
        self.assertTrue(self.ftp_file("banner.txt").is_file())
        self.assertTrue(self.ftp_file("settings.json").is_file())
        dropin = self.root / "etc/systemd/system/vsftpd.service.d/hostdeck.conf"
        self.assertIn("ExecStart=/usr/sbin/vsftpd /etc/hostdeck/ftp/vsftpd.conf", dropin.read_text(encoding="utf-8"))
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "ftp.install")
        self.assertTrue(entries[-1]["ok"])
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_install_already_installed_skips_dnf(self):
        run, _state = self.make_run()
        self.run_action("ftp.install", {}, run)
        self.assertEqual(run.count([DNF, "install", "-y"]), 0)

    def test_install_failure(self):
        run, _state = self.make_run(dnf_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.install", {}, run, which={k: v for k, v in WHICH.items() if k != "vsftpd"})
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_install_start_failure(self):
        run, _state = self.make_run(start_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.install", {}, run)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "vsftpd"]), 1)

    def test_root_required(self):
        run, _state = self.make_run()
        for action, params in (
            ("ftp.install", {}),
            ("ftp.configure", {}),
            ("ftp.account.create", {"login": "blog-web", "site": "blog", "writable": False}),
            ("sftp.account.create", {"login": "blog-sftp", "site": "blog", "writable": False}),
            ("ftp.account.password", {"login": "blog-web"}),
            ("ftp.account.remove", {"login": "blog-web"}),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action(action, params, run, is_root=False)
            self.assertEqual(ctx.exception.code, "root_required", action)

    def test_configure_success_with_tls(self):
        run, state = self.make_run()
        params = {
            "tls": True,
            "force_tls": True,
            "cert_site": "blog",
            "passive_min": "41000",
            "passive_max": "41100",
            "banner": "Bienvenue chez moi",
            "max_per_ip": "6",
            "max_rate_kb": "500",
        }
        data = self.run_action("ftp.configure", params, run)
        self.assertTrue(data["reloaded"])
        self.assertTrue(data["firewall"]["opened"])
        self.assertEqual(state["firewall_ports"], ["--add-port=41000-41100/tcp"])
        config = self.ftp_file("vsftpd.conf").read_text(encoding="utf-8")
        self.assertIn("ssl_enable=YES", config)
        self.assertIn("rsa_cert_file=/etc/pki/tls/certs/hostdeck-blog.crt", config)
        self.assertIn("rsa_private_key_file=/etc/pki/tls/private/hostdeck-blog.key", config)
        self.assertIn("force_local_logins_ssl=YES", config)
        self.assertIn("pasv_min_port=41000", config)
        self.assertIn("max_per_ip=6", config)
        self.assertIn("local_max_rate=512000", config)
        self.assertEqual(self.ftp_file("banner.txt").read_text(encoding="utf-8"), "Bienvenue chez moi\n")
        self.assertEqual(run.count(["systemctl", "restart", "vsftpd"]), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "ftp.configure")
        self.assertTrue(entries[-1]["ok"])
        self.assertEqual(entries[-1]["params"]["passive_min"], 41000)
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_configure_without_firewall(self):
        run, _state = self.make_run(firewall=False)
        data = self.run_action("ftp.configure", {}, run)
        self.assertFalse(data["firewall"]["opened"])
        self.assertEqual(data["firewall"]["available"], False)

    def test_configure_inactive_service(self):
        run, _state = self.make_run(active=False)
        data = self.run_action("ftp.configure", {}, run)
        self.assertFalse(data["reloaded"])
        self.assertEqual(run.count(["systemctl", "restart", "vsftpd"]), 0)

    def test_configure_restart_failure_rolls_back(self):
        run, _state = self.make_run(active=True)
        self.run_action("ftp.configure", {}, run)
        before = self.ftp_file("vsftpd.conf").read_text(encoding="utf-8")
        state = run.handler.state  # état partagé du faux lanceur
        state["restart_fail_once"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.configure", {"banner": "Nouvelle bannière"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertEqual(self.ftp_file("vsftpd.conf").read_text(encoding="utf-8"), before)
        self.assertEqual(self.ftp_file("banner.txt").read_text(encoding="utf-8"), DEFAULT_BANNER + "\n")
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_configure_tls_without_certificate(self):
        (self.root / "etc/pki/tls/certs/hostdeck-blog.crt").unlink()
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.configure", {"tls": True, "cert_site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "cert_missing")
        self.assertEqual(run.count(["systemctl", "restart", "vsftpd"]), 0)

    def test_configure_unknown_cert_site(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.configure", {"tls": True, "cert_site": "inconnu"}, run)
        self.assertEqual(ctx.exception.code, "unknown_site")

    def test_configure_invalid_settings(self):
        run, _state = self.make_run()
        for params in (
            {"force_tls": True},
            {"passive_min": "40100", "passive_max": "40000"},
            {"max_per_ip": "0"},
            {"banner": "a\nb"},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("ftp.configure", params, run)
            self.assertEqual(ctx.exception.code, "invalid_params", params)

    def test_configure_not_installed(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.configure", {}, run, which={k: v for k, v in WHICH.items() if k != "vsftpd"})
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_account_create_ftp_writable(self):
        run, state = self.make_run()
        data = self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog", "writable": True}, run)
        self.assertEqual(data["login"], "blog-web")
        self.assertEqual(data["kind"], "ftp")
        self.assertEqual(data["docroot"], "/srv/www/hostdeck/blog")
        self.assertTrue(data["writable"])
        password = data["password"]
        self.assertGreaterEqual(len(password), 20)
        useradd_call = run.find([USERADD])[0]
        self.assertIn("--no-create-home", useradd_call)
        self.assertIn("/sbin/nologin", useradd_call)
        self.assertEqual(useradd_call[useradd_call.index("--home-dir") + 1], "/srv/www/hostdeck/blog")
        self.assertEqual(useradd_call[-1], "blog-web")
        chpasswd_index = run.calls.index([CHPASSWD])
        self.assertEqual(run.inputs[chpasswd_index], f"blog-web:{password}\n")
        self.assertIn([USERMOD, "-aG", "apache", "blog-web"], run.calls)
        self.assertIn([CHMOD, "-R", "g+rwX", "/srv/www/hostdeck/blog"], run.calls)
        self.assertEqual(state["passwords"]["blog-web"], password)
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual([item["login"] for item in accounts], ["blog-web"])
        self.assertTrue(accounts[0]["writable"])
        self.assertEqual(self.ftp_file("users.txt").read_text(encoding="utf-8"), "blog-web\n")
        self.assertIn("write_enable=YES", self.ftp_file("users/blog-web").read_text(encoding="utf-8"))
        secret = self.paths.etc / "secrets" / "ftp-blog-web.txt"
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        self.assertIn(password, secret.read_text(encoding="utf-8"))
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "ftp.account.create")
        self.assertTrue(entries[-1]["ok"])
        self.assertNotIn(password, json.dumps(entries))
        self.assertNotIn(password, entries[-1]["command"])
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())
        self.assertIn("chroot", json.dumps(data["command"]))

    def test_account_create_ftp_readonly(self):
        run, _state = self.make_run(active=True)
        data = self.run_action("ftp.account.create", {"login": "blog-ro", "site": "blog"}, run)
        self.assertFalse(data["writable"])
        self.assertIn("write_enable=NO", self.ftp_file("users/blog-ro").read_text(encoding="utf-8"))
        self.assertEqual(run.count([USERMOD]), 0)
        self.assertEqual(run.count([CHMOD]), 0)
        self.assertEqual(run.count(["systemctl", "restart", "vsftpd"]), 1)

    def test_account_create_duplicate(self):
        run, state = self.make_run()
        self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "account_exists")
        state["users"].add("autre-compte")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "autre-compte", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "account_exists")
        self.assertEqual(run.count([USERADD]), 1)

    def test_account_create_invalid_and_unknown_site(self):
        run, _state = self.make_run()
        for params, code in (
            ({"login": "root", "site": "blog"}, "invalid_params"),
            ({"login": "Ab", "site": "blog"}, "invalid_params"),
            ({"login": "blog-web", "site": "inconnu"}, "unknown_site"),
            ({"login": "blog-web", "site": "../blog"}, "invalid_params"),
            ({"login": "blog-web", "site": "blog", "writable": "oui"}, "invalid_params"),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("ftp.account.create", params, run)
            self.assertEqual(ctx.exception.code, code, params)
        self.assertEqual(run.count([USERADD]), 0)

    def test_account_create_useradd_failure(self):
        run, _state = self.make_run(useradd_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertFalse(self.ftp_file("accounts.json").exists())
        self.assertEqual(run.count([CHPASSWD]), 0)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_account_create_password_failure_rolls_back(self):
        run, state = self.make_run(chpasswd_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertNotIn("blog-web", state["users"])
        self.assertEqual(run.count([USERDEL]), 1)
        self.assertFalse(self.ftp_file("accounts.json").exists())
        self.assertFalse((self.paths.etc / "secrets" / "ftp-blog-web.txt").exists())

    def test_account_create_verify_failure_rolls_back(self):
        run, state = self.make_run()
        original = run.handler

        def handler(argv, input_text):
            if argv and argv[0] == USERADD:
                state["users"].add(argv[-1])
                return res(0)
            if argv and argv[0] == "id":
                return res(1, "", "no such user\n")
            if argv and argv[0] == USERDEL:
                state["users"].discard(argv[-1])
                return res(0)
            return original(argv, input_text)

        run.handler = handler
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertNotIn("blog-web", state["users"])
        self.assertFalse(self.ftp_file("accounts.json").exists())
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_account_create_ftp_reload_failure_rolls_back(self):
        run, state = self.make_run(active=True, restart_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertNotIn("blog-web", state["users"])
        self.assertFalse(self.ftp_file("accounts.json").exists())

    def test_sftp_create_success(self):
        run, state = self.make_run()
        data = self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog", "writable": False}, run)
        self.assertEqual(data["kind"], "sftp")
        self.assertEqual(data["docroot"], "/srv/www/hostdeck/blog")
        text = self.sftp_conf().read_text(encoding="utf-8")
        self.assertIn("Match User blog-sftp", text)
        self.assertIn("ChrootDirectory /srv/www/hostdeck/blog", text)
        self.assertIn("ForceCommand internal-sftp", text)
        self.assertIn("AllowTcpForwarding no", text)
        self.assertEqual(state.get("sshd_test_calls"), 1)
        self.assertEqual(run.count(["systemctl", "reload", "sshd"]), 1)
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual(accounts[0]["kind"], "sftp")
        self.assertEqual(self.ftp_file("users.txt").read_text(encoding="utf-8"), "")
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "sftp.account.create")
        self.assertNotIn(data["password"], json.dumps(entries))

    def test_sftp_create_never_touches_main_sshd_config(self):
        run, _state = self.make_run()
        main_conf = self.root / "etc/ssh/sshd_config"
        main_conf.parent.mkdir(parents=True, exist_ok=True)
        main_conf.write_text("Port 22\n", encoding="utf-8")
        self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run)
        self.assertEqual(main_conf.read_text(encoding="utf-8"), "Port 22\n")
        self.assertEqual(self.sftp_conf().parent.name, "sshd_config.d")

    def test_sftp_create_sshd_test_failure_rolls_back(self):
        run, state = self.make_run(sshd_test_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertNotIn("blog-sftp", state["users"])
        self.assertFalse(self.sftp_conf().exists())
        self.assertFalse(self.ftp_file("accounts.json").exists())
        self.assertEqual(run.count(["systemctl", "reload", "sshd"]), 0)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_sftp_create_reload_failure_rolls_back(self):
        run, state = self.make_run(reload_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertNotIn("blog-sftp", state["users"])
        self.assertFalse(self.sftp_conf().exists())

    def test_sftp_create_requires_sshd_and_separate_config_per_account(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run, which={k: v for k, v in WHICH.items() if k != "sshd"})
        self.assertEqual(ctx.exception.code, "sshd_unavailable")
        self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        self.run_action("sftp.account.create", {"login": "blog-sftp1", "site": "blog"}, run)
        self.run_action("sftp.account.create", {"login": "blog-sftp2", "site": "blog"}, run)
        text = self.sftp_conf().read_text(encoding="utf-8")
        self.assertIn("Match User blog-sftp1", text)
        self.assertIn("Match User blog-sftp2", text)
        self.assertNotIn("blog-web", text)

    def test_ftp_create_not_installed(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run, which={k: v for k, v in WHICH.items() if k != "vsftpd"})
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_password_change(self):
        run, state = self.make_run()
        created = self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        changed = self.run_action("ftp.account.password", {"login": "blog-web"}, run)
        self.assertNotEqual(changed["password"], created["password"])
        self.assertEqual(state["passwords"]["blog-web"], changed["password"])
        self.assertEqual(run.inputs[-1], f"blog-web:{changed['password']}\n")
        secret = self.paths.etc / "secrets" / "ftp-blog-web.txt"
        self.assertIn(changed["password"], secret.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual(len(accounts), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "ftp.account.password")
        self.assertTrue(entries[-1]["ok"])
        self.assertNotIn(changed["password"], json.dumps(entries))
        self.assertTrue((self.paths.backups_dir / changed["backup"] / "manifest.json").is_file())

    def test_password_change_unknown_and_invalid(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.password", {"login": "blog-web"}, run)
        self.assertEqual(ctx.exception.code, "unknown_account")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.password", {"login": "root"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_password_change_failure(self):
        run, _state = self.make_run()
        self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        state = run.handler.state
        state["chpasswd_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.password", {"login": "blog-web"}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_remove_ftp_account(self):
        run, state = self.make_run(active=True)
        created = self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        data = self.run_action("ftp.account.remove", {"login": "blog-web"}, run)
        self.assertTrue(data["removed"])
        self.assertEqual(data["docroot"], "/srv/www/hostdeck/blog")
        self.assertNotIn("-r", run.find([USERDEL])[0])
        self.assertIn([USERDEL, "blog-web"], run.calls)
        self.assertNotIn("blog-web", state["users"])
        self.assertEqual(self.ftp_file("users.txt").read_text(encoding="utf-8"), "")
        self.assertFalse(self.ftp_file("users/blog-web").exists())
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual(accounts, [])
        self.assertFalse((self.paths.etc / "secrets" / "ftp-blog-web.txt").exists())
        self.assertTrue((self.docroot / "index.php").is_file())
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "ftp.account.remove")
        self.assertTrue(entries[-1]["ok"])
        self.assertNotIn(created["password"], json.dumps(entries))
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_remove_ftp_restart_failure_keeps_account(self):
        run, state = self.make_run(active=True)
        self.run_action("ftp.account.create", {"login": "blog-web", "site": "blog"}, run)
        state["restart_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.remove", {"login": "blog-web"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertIn("blog-web", state["users"])
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual([item["login"] for item in accounts], ["blog-web"])
        self.assertTrue(self.ftp_file("users/blog-web").exists())

    def test_remove_sftp_account(self):
        run, state = self.make_run()
        self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run)
        data = self.run_action("ftp.account.remove", {"login": "blog-sftp"}, run)
        self.assertTrue(data["removed"])
        self.assertNotIn("blog-sftp", state["users"])
        self.assertNotIn("Match User", self.sftp_conf().read_text(encoding="utf-8"))
        self.assertEqual(run.count(["systemctl", "reload", "sshd"]), 2)
        self.assertEqual(state.get("sshd_test_calls"), 2)
        self.assertTrue((self.docroot / "index.php").is_file())

    def test_remove_sftp_sshd_test_failure_keeps_account(self):
        run, state = self.make_run()
        self.run_action("sftp.account.create", {"login": "blog-sftp", "site": "blog"}, run)
        state["sshd_test_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.remove", {"login": "blog-sftp"}, run)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertIn("blog-sftp", state["users"])
        self.assertIn("Match User blog-sftp", self.sftp_conf().read_text(encoding="utf-8"))
        accounts = parse_accounts(self.ftp_file("accounts.json").read_text(encoding="utf-8"))
        self.assertEqual([item["login"] for item in accounts], ["blog-sftp"])

    def test_remove_unknown_account(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ftp.account.remove", {"login": "blog-web"}, run)
        self.assertEqual(ctx.exception.code, "unknown_account")

    def test_actions_registered(self):
        from hostdeck.helper.actions import ACTIONS, BACKUP_SOURCES

        for name in (
            "ftp.list",
            "ftp.install",
            "ftp.configure",
            "ftp.account.create",
            "sftp.account.create",
            "ftp.account.password",
            "ftp.account.remove",
        ):
            self.assertIn(name, ACTIONS)
        self.assertFalse(ACTIONS["ftp.list"].needs_root)
        self.assertTrue(ACTIONS["ftp.configure"].needs_root)
        self.assertIn("etc/hostdeck/ftp", BACKUP_SOURCES["ftp"])


if __name__ == "__main__":
    unittest.main()
