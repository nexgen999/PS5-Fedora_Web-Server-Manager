import json
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hostdeck.core.paths import Paths
from hostdeck.engine.demo import DEMO_WARNING
from hostdeck.engine.mail import (
    ACCOUNTS_MARKER,
    DEFAULT_QUOTA_MB,
    DEFAULT_SELECTOR,
    MailValidationError,
    collect_mail,
    demo_mail,
    dns_records,
    dns_zone,
    evaluate_dns,
    generate_password,
    is_private_ip,
    normalize_settings,
    parse_accounts,
    parse_ipv4,
    parse_secret,
    parse_settings,
    render_accounts,
    render_aliases,
    render_dovecot,
    render_dovecot_users,
    render_keytable,
    render_opendkim_conf,
    render_postfix_main,
    render_postfix_master,
    render_sasl_passwd,
    render_secret,
    render_settings_file,
    render_signingtable,
    render_vmailbox,
    render_virtual_domains,
    residential_assessment,
    validate_account_params,
    validate_address,
    validate_domain,
    validate_hostname,
    validate_local,
    validate_quota_mb,
    validate_relay_credentials,
    validate_selector,
)
from hostdeck.engine.runner import Result
from hostdeck.helper import mail_actions, server as server_mod
from hostdeck.helper.server import ActionError, CommandResult, execute

POSTFIX = "/usr/sbin/postfix"
DOVECOT = "/usr/sbin/dovecot"
DOVECONF = "/usr/sbin/doveconf"
OPENDKIM = "/usr/sbin/opendkim"
POSTMAP = "/usr/bin/postmap"
OPENSSL = "/usr/bin/openssl"
DIG = "/usr/bin/dig"
IP = "/usr/sbin/ip"
DNF = "/usr/bin/dnf"

WHICH = {
    "postfix": POSTFIX,
    "dovecot": DOVECOT,
    "doveconf": DOVECONF,
    "opendkim": OPENDKIM,
    "postmap": POSTMAP,
    "openssl": OPENSSL,
    "dig": DIG,
    "ip": IP,
    "dnf": DNF,
}

PRIV_PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\n"
PUB_BODY = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA"
PUB_PEM = f"-----BEGIN PUBLIC KEY-----\n{PUB_BODY[:48]}\n{PUB_BODY[48:]}\n-----END PUBLIC KEY-----\n"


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


def make_handler(state: dict):
    def handler(argv, input_text):
        if not argv:
            return None
        name = argv[0]
        if name == POSTFIX:
            if "--version" in argv or "-v" in argv:
                return res(0, "postfix 3.9.0\n")
            if "check" in argv:
                if state.get("check_fail"):
                    return res(1, "", "fatal: bad main.cf\n")
                return res(0, "postfix: warning: unknown\n")
            return res(0)
        if name == DOVECOT:
            return res(0, "2.3.21 (d6601f4ec)\n")
        if name == OPENDKIM:
            return res(0, "opendkim: OpenDKIM Filter 2.11.0\n")
        if name == DOVECONF:
            if state.get("doveconf_fail"):
                return res(1, "", "doveconf: Fatal: Error in configuration\n")
            return res(0, "protocols = imap\n")
        if name == POSTMAP:
            state.setdefault("postmaps", []).append(list(argv))
            if state.get("postmap_fail"):
                return res(1, "", "postmap: fatal\n")
            return res(0)
        if name == OPENSSL:
            if state.get("openssl_fail"):
                return res(1, "", "openssl a échoué\n")
            if argv[1:2] == ["genrsa"]:
                return res(0, PRIV_PEM)
            if argv[1:2] == ["rsa"]:
                if input_text != PRIV_PEM:
                    return res(1, "", "clé absente\n")
                return res(0, PUB_PEM)
            return res(1, "", "commande inconnue\n")
        if name == DIG:
            if state.get("dig_missing"):
                return res(127, "", "dig introuvable\n")
            answers = state.get("dig", {})
            query = " ".join(argv[1:])
            for key, value in answers.items():
                if key in query:
                    return res(0, "\n".join(value) + ("\n" if value else ""))
            return res(0, "")
        if name == IP:
            return res(0, f"2: eth0    inet {state.get('ip', '203.0.113.10')}/24 brd 203.0.113.255 scope global eth0\n")
        if name == DNF:
            state.setdefault("dnf_calls", []).append(list(argv))
            if state.get("dnf_fail"):
                return res(1, "", "paquet introuvable\n")
            return res(0)
        if name == "systemctl":
            action = argv[1] if len(argv) > 1 else ""
            unit = argv[-1] if len(argv) > 2 else ""
            if action == "is-active":
                return res(0, "active\n") if state.get("active", {}).get(unit, True) else res(3, "inactive\n")
            if action == "is-enabled":
                return res(0, "enabled\n") if state.get("enabled", {}).get(unit, True) else res(1, "disabled\n")
            if action == "enable":
                if state.get("start_fail_unit") == unit:
                    return res(1, "", "échec du démarrage\n")
                state.setdefault("active", {})[unit] = True
                state.setdefault("enabled", {})[unit] = True
                return res(0)
            if action == "disable":
                state.setdefault("active", {})[unit] = False
                return res(0)
            if action in ("reload", "restart"):
                state.setdefault("reloads", []).append(list(argv))
                if action == "reload" and state.get("reload_fail"):
                    return res(1, "", "échec du rechargement\n")
                if action == "restart" and state.get("restart_fail"):
                    return res(1, "", "échec du redémarrage\n")
                return res(0)
            return res(0)
        return None

    return handler


class MailCommon(unittest.TestCase):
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
        self.write_site("blog")
        crt = self.root / "etc/pki/tls/certs/hostdeck-blog.crt"
        crt.parent.mkdir(parents=True, exist_ok=True)
        crt.write_text("certificat", encoding="utf-8")
        key = self.root / "etc/pki/tls/private/hostdeck-blog.key"
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text("clé", encoding="utf-8")

    def write_site(self, name: str) -> None:
        meta = self.paths.sites_dir / f"{name}.json"
        meta.write_text(
            json.dumps(
                {
                    "hostdeck_site": "hostdeck-site",
                    "name": name,
                    "domains": [f"{name}.example.org"],
                    "docroot": f"/srv/www/hostdeck/{name}",
                    "server": "apache",
                    "php": "8.5",
                    "cert": "selfsigned",
                }
            ),
            encoding="utf-8",
        )

    def make_run(self, **state_init):
        state = {"ip": "203.0.113.10", "active": {}, "enabled": {}}
        state.update(state_init)
        run = FakeRun(make_handler(state))
        run.state = state
        return run, state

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

    def root_file(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def secret(self, address: str) -> Path:
        local, domain = address.split("@")
        return self.paths.etc / "secrets" / f"mail-{local}-{domain}.txt"

    def configure(self, run: FakeRun, **overrides) -> dict:
        params = {
            "domain": "example.org",
            "hostname": "mail.example.org",
            "cert_site": "blog",
            "submission": True,
            "smtps": True,
            "imaps": True,
            "force_tls": True,
            "relay_mode": "direct",
            "dkim_selector": DEFAULT_SELECTOR,
        }
        params.update(overrides)
        return self.run_action("mail.configure", params, run)


class MailEngineTest(unittest.TestCase):
    def test_hostname_domain_local_validation(self):
        self.assertEqual(validate_hostname(" Mail.Example.ORG "), "mail.example.org")
        self.assertEqual(validate_domain("example.org"), "example.org")
        self.assertEqual(validate_local(" Contact "), "contact")
        self.assertEqual(validate_address("Contact@Example.org"), "contact@example.org")
        for bad in ("", "localhost", "mail..example.org", "-mail.example.org", "mail example.org", None):
            with self.assertRaises(MailValidationError):
                validate_hostname(bad)
        for bad in ("", "example", "exa mple.org", "example.org."):
            with self.assertRaises(MailValidationError):
                validate_domain(bad)
        for bad in ("", "ab", "root", "postmaster", "a b", "a..b", "contact.", "1contact"):
            with self.assertRaises(MailValidationError):
                validate_local(bad)
        for bad in ("contact", "contact@", "@example.org", "a@b@c.org", "contact@localhost"):
            with self.assertRaises(MailValidationError):
                validate_address(bad)

    def test_quota_selector_relay_validation(self):
        self.assertEqual(validate_quota_mb(""), DEFAULT_QUOTA_MB)
        self.assertEqual(validate_quota_mb("0"), 0)
        self.assertEqual(validate_quota_mb(512), 512)
        for bad in (-1, 1048577, "x", True):
            with self.assertRaises(MailValidationError):
                validate_quota_mb(bad)
        self.assertEqual(validate_selector(""), DEFAULT_SELECTOR)
        self.assertEqual(validate_selector("Mail2026"), "mail2026")
        for bad in ("m", "a-b", "sélecteur", "x" * 40):
            with self.assertRaises(MailValidationError):
                validate_selector(bad)
        relay = validate_relay_credentials(
            {"relay_host": "SMTP.Fournisseur.NET", "relay_port": "587", "relay_user": "maison", "relay_password": "s3cret"}
        )
        self.assertEqual(relay["relay_host"], "smtp.fournisseur.net")
        self.assertEqual(relay["relay_port"], 587)
        for bad in (
            {"relay_host": "", "relay_user": "u", "relay_password": "p"},
            {"relay_host": "smtp.x.net", "relay_user": "u", "relay_password": ""},
            {"relay_host": "smtp.x.net", "relay_user": "a b", "relay_password": "p"},
            {"relay_host": "smtp.x.net", "relay_user": "u", "relay_password": "p", "relay_port": "0"},
        ):
            with self.assertRaises(MailValidationError):
                validate_relay_credentials(bad)

    def test_normalize_settings(self):
        clean = normalize_settings({"domain": "example.org", "cert_site": "blog"})
        self.assertEqual(clean["hostname"], "mail.example.org")
        self.assertTrue(clean["submission"] and clean["smtps"] and clean["imaps"] and clean["force_tls"])
        self.assertEqual(clean["relay_mode"], "direct")
        self.assertEqual(clean["dkim_selector"], DEFAULT_SELECTOR)
        relay = normalize_settings(
            {
                "domain": "example.org",
                "cert_site": "blog",
                "relay_mode": "relay",
                "relay_host": "smtp.fournisseur.net",
                "relay_port": "465",
                "relay_user": "maison",
            }
        )
        self.assertEqual(relay["relay_host"], "smtp.fournisseur.net")
        self.assertEqual(relay["relay_port"], 465)
        with self.assertRaises(MailValidationError):
            normalize_settings({"domain": "example.org"})
        with self.assertRaises(MailValidationError):
            normalize_settings({"domain": "example.org", "cert_site": "blog", "force_tls": "oui"})
        with self.assertRaises(MailValidationError):
            normalize_settings(
                {"domain": "example.org", "cert_site": "blog", "submission": False, "smtps": False, "imaps": False}
            )
        with self.assertRaises(MailValidationError):
            normalize_settings({"domain": "example.org", "cert_site": "blog", "relay_mode": "relay"})
        with self.assertRaises(MailValidationError):
            normalize_settings({"domain": "example.org", "cert_site": "blog", "relay_mode": "autre"})

    def test_account_params(self):
        clean = validate_account_params({"local": "contact", "quota_mb": "512"}, "example.org")
        self.assertEqual(clean["address"], "contact@example.org")
        self.assertEqual(clean["kind"], "mailbox")
        self.assertEqual(clean["quota_mb"], 512)
        alias = validate_account_params({"local": "ventes", "kind": "alias", "target": "Contact@example.org"}, "example.org")
        self.assertEqual(alias["kind"], "alias")
        self.assertEqual(alias["target"], "contact@example.org")
        self.assertEqual(alias["quota_mb"], 0)
        for params in (
            {"local": "ventes", "kind": "alias", "target": "ventes@example.org"},
            {"local": "ventes", "kind": "alias", "target": "pas une adresse"},
            {"local": "ventes", "kind": "autre"},
            {"local": "root"},
            {"local": "contact", "domain": "autre.org"},
        ):
            with self.assertRaises(MailValidationError):
                validate_account_params(params, "example.org")
        with self.assertRaises(MailValidationError):
            validate_account_params({"local": "contact"}, "")

    def test_render_postfix(self):
        settings = normalize_settings({"domain": "example.org", "cert_site": "blog"})
        cert = {"site": "blog", "crt": "/etc/pki/tls/certs/hostdeck-blog.crt", "key": "/etc/pki/tls/private/hostdeck-blog.key"}
        text = render_postfix_main(settings, cert)
        for line in (
            "myhostname = mail.example.org",
            "mydomain = example.org",
            "mynetworks = 127.0.0.0/8",
            "relayhost = ",
            "smtpd_relay_restrictions = permit_mynetworks, permit_sasl_authenticated, reject_unauth_destination",
            "smtpd_sasl_auth_enable = yes",
            "smtpd_sasl_type = dovecot",
            "smtpd_tls_cert_file = /etc/pki/tls/certs/hostdeck-blog.crt",
            "smtpd_tls_key_file = /etc/pki/tls/private/hostdeck-blog.key",
            "smtpd_tls_security_level = encrypt",
            "smtp_sasl_auth_enable = no",
        ):
            self.assertIn(line, text.splitlines())
        relay = normalize_settings(
            {
                "domain": "example.org",
                "cert_site": "blog",
                "relay_mode": "relay",
                "relay_host": "smtp.fournisseur.net",
                "relay_port": "587",
                "relay_user": "maison",
            }
        )
        text = render_postfix_main(relay, cert)
        self.assertIn("relayhost = [smtp.fournisseur.net]:587", text)
        self.assertIn("smtp_sasl_auth_enable = yes", text)
        self.assertNotIn("s3cret", text)
        master = render_postfix_master(settings)
        self.assertIn("submission inet", master)
        self.assertIn("smtps     inet", master)
        self.assertIn("-o smtpd_tls_wrappermode=yes", master)
        minimal = render_postfix_master(normalize_settings({"domain": "example.org", "cert_site": "blog", "smtps": False})) 
        self.assertIn("submission inet", minimal)
        self.assertNotIn("smtps     inet", minimal)

    def test_render_dovecot_and_dkim(self):
        settings = normalize_settings({"domain": "example.org", "cert_site": "blog"})
        cert = {"site": "blog", "crt": "/etc/pki/tls/certs/hostdeck-blog.crt", "key": "/etc/pki/tls/private/hostdeck-blog.key"}
        text = render_dovecot(settings, cert)
        self.assertIn("ssl = yes", text)
        self.assertIn("ssl_cert = </etc/pki/tls/certs/hostdeck-blog.crt", text)
        self.assertIn("ssl_key = </etc/pki/tls/private/hostdeck-blog.key", text)
        self.assertIn("port = 993", text)
        self.assertIn("/var/spool/postfix/private/auth", text)
        self.assertIn("/etc/hostdeck/mail/dovecot/users", text)
        self.assertIn("disable_plaintext_auth = yes", text)
        conf = render_opendkim_conf(settings)
        self.assertIn("Selector hostdeck", conf)
        self.assertIn("Domain example.org", conf)
        self.assertIn("Socket inet:8891@127.0.0.1", conf)
        self.assertIn("hostdeck._domainkey.example.org", render_keytable("example.org", "hostdeck"))
        self.assertIn("*@example.org example.org", render_signingtable("example.org"))

    def test_render_tables_and_accounts(self):
        accounts = [
            {"address": "contact@example.org", "local": "contact", "domain": "example.org", "kind": "mailbox", "quota_mb": 1024, "target": "", "home": "/var/vmail/example.org/contact", "created_at": ""},
            {"address": "ventes@example.org", "local": "ventes", "domain": "example.org", "kind": "alias", "quota_mb": 0, "target": "contact@example.org", "home": "", "created_at": ""},
        ]
        text = render_accounts(accounts)
        self.assertEqual(json.loads(text)["hostdeck_mail"], ACCOUNTS_MARKER)
        parsed = parse_accounts(text)
        self.assertEqual([a["address"] for a in parsed], ["contact@example.org", "ventes@example.org"])
        self.assertEqual(parsed[1]["target"], "contact@example.org")
        self.assertEqual(parse_accounts("pas du json"), [])
        self.assertEqual(parse_accounts('{"hostdeck_mail": "autre", "accounts": []}'), [])
        bad = json.dumps(
            {
                "hostdeck_mail": ACCOUNTS_MARKER,
                "accounts": [
                    {"address": "root@example.org", "kind": "mailbox"},
                    {"address": "contact@example.org", "kind": "autre"},
                    {"address": "a@example.org", "kind": "alias", "target": "invalide"},
                    {"address": "ok@example.org", "kind": "mailbox", "quota_mb": "x"},
                    {"address": "bon@example.org", "kind": "mailbox", "quota_mb": 10},
                ],
            }
        )
        self.assertEqual([a["address"] for a in parse_accounts(bad)], ["bon@example.org"])
        users = render_dovecot_users(parsed, {"contact@example.org": "MotDePasse123"})
        self.assertIn("contact@example.org:{PLAIN}MotDePasse123:1002:1002::/var/vmail/example.org/contact::", users)
        self.assertIn("userdb_quota_storage_size=1073741824", users)
        self.assertNotIn("ventes@example.org", users)
        self.assertIn("contact@example.org example.org/contact/", render_vmailbox(parsed))
        self.assertEqual(render_virtual_domains(parsed), "example.org\n")
        self.assertIn("ventes@example.org contact@example.org", render_aliases(parsed))
        secret = render_secret("contact@example.org", "MotDePasse123", 1024, "/var/vmail/example.org/contact", "2026-12-24T01:00:00+01:00")
        self.assertIn("Boîte : contact@example.org", secret)
        self.assertEqual(parse_secret(secret), "MotDePasse123")
        self.assertEqual(parse_secret("rien"), "")
        password = generate_password()
        self.assertGreaterEqual(len(password), 20)

    def test_settings_roundtrip_and_sasl(self):
        settings = normalize_settings({"domain": "example.org", "cert_site": "blog", "dkim_selector": "mail2026"})
        parsed = parse_settings(render_settings_file(settings))
        self.assertEqual(parsed["domain"], "example.org")
        self.assertEqual(parsed["dkim_selector"], "mail2026")
        self.assertEqual(parse_settings("pas du json")["domain"], "")
        self.assertTrue(parse_settings("{}")["submission"])
        self.assertFalse(parse_settings('{"hostdeck_mail": "hostdeck-mail-settings", "domain": "example.org", "cert_site": "blog", "submission": false, "smtps": false, "imaps": true, "force_tls": false}')["submission"])
        self.assertEqual(render_sasl_passwd(parsed, "secret"), "")
        relay = normalize_settings(
            {"domain": "example.org", "cert_site": "blog", "relay_mode": "relay", "relay_host": "smtp.x.net", "relay_port": "587", "relay_user": "maison"}
        )
        self.assertEqual(render_sasl_passwd(relay, "s3cret"), "[smtp.x.net]:587 maison:s3cret\n")
        self.assertNotIn("s3cret", render_settings_file(relay))

    def test_dns_records_and_evaluate(self):
        settings = normalize_settings({"domain": "example.org", "cert_site": "blog"})
        records = dns_records(settings, {"example.org": "ABCDEF"}, ip="203.0.113.10")
        self.assertEqual(records["mx"]["value"], "10 mail.example.org")
        self.assertEqual(records["spf"]["value"], "v=spf1 mx a:mail.example.org -all")
        self.assertIn("p=ABCDEF", records["dkim"]["value"])
        self.assertEqual(records["dkim"]["name"], "hostdeck._domainkey.example.org")
        self.assertIn("v=DMARC1", records["dmarc"]["value"])
        self.assertEqual(records["ptr"]["value"], "mail.example.org")
        zone = dns_zone(records)
        self.assertIn("example.org. 3600 IN MX 10 mail.example.org", zone)
        self.assertIn("_dmarc.example.org. 3600 IN TXT \"v=DMARC1", zone)
        relay = normalize_settings(
            {"domain": "example.org", "cert_site": "blog", "relay_mode": "relay", "relay_host": "smtp.x.net", "relay_user": "maison"}
        )
        self.assertIn("include:smtp.x.net", dns_records(relay)["spf"]["value"])
        observed = {
            "mx": ["10 mail.example.org."],
            "a": ["203.0.113.10"],
            "ptr": ["mail.example.org."],
            "spf": ['"v=spf1 mx a:mail.example.org -all"'],
            "dkim": ['"v=DKIM1; k=rsa; p=ABCDEF"'],
            "dmarc": ['"v=DMARC1; p=quarantine; rua=mailto:postmaster@example.org"'],
        }
        checks = evaluate_dns(records, observed)
        self.assertTrue(all(item["ok"] for item in checks.values()), checks)
        broken = evaluate_dns(records, {"mx": ["10 autre.example.net."], "spf": ['"v=spf1 -all"'], "dkim": ['"v=DKIM1; p=zzz"']})
        self.assertFalse(broken["mx"]["ok"])
        self.assertFalse(broken["a"]["ok"])
        self.assertFalse(broken["ptr"]["ok"])
        self.assertFalse(broken["dkim"]["ok"])
        self.assertFalse(broken["dmarc"]["ok"])
        self.assertTrue(broken["spf"]["ok"])

    def test_diagnostics_helpers(self):
        self.assertEqual(parse_ipv4("2: eth0    inet 192.168.1.5/24 brd 192.168.1.255 scope global eth0\n"), "192.168.1.5")
        self.assertEqual(parse_ipv4(""), "")
        self.assertTrue(is_private_ip("10.0.0.2"))
        self.assertTrue(is_private_ip("192.168.1.2"))
        self.assertTrue(is_private_ip("100.64.0.1"))
        self.assertFalse(is_private_ip("203.0.113.10"))
        self.assertFalse(is_private_ip("pas une ip"))
        self.assertTrue(residential_assessment("192.168.1.5", "mail.example.org")["likely"])
        self.assertEqual(residential_assessment("192.168.1.5", "")["reason"], "private_ip")
        self.assertTrue(residential_assessment("203.0.113.10", "host-203-0-113-10.dsl.example.net")["likely"])
        self.assertFalse(residential_assessment("203.0.113.10", "mail.example.org")["likely"])
        summary = server_mod  # garde l'import utilisé
        self.assertIsNotNone(summary)

    def test_collect_and_demo(self):
        class FakeRunner:
            def __init__(self, ok=True, sites_ok=True):
                self.ok = ok
                self.sites_ok = sites_ok

            def call(self, action, params=None, **kwargs):
                if action == "mail.list":
                    if not self.ok:
                        return Result(False, code="x", message="erreur")
                    return Result(True, {"postfix": {"installed": True}, "accounts": [], "warnings": []})
                if action == "sites.list":
                    if not self.sites_ok:
                        return Result(False, code="x", message="?")
                    return Result(True, {"sites": [{"name": "blog"}]})
                return Result(False, code="x", message="?")

        paths = Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"})
        data = collect_mail(paths, FakeRunner())
        self.assertTrue(data["postfix"]["installed"])
        self.assertEqual(data["sites"][0]["name"], "blog")
        failed = collect_mail(paths, FakeRunner(ok=False, sites_ok=False))
        self.assertIn("mail_list_failed", failed["warnings"])
        self.assertIn("sites_list_failed", failed["warnings"])
        self.assertEqual(failed["settings"]["relay_mode"], "direct")
        demo = demo_mail()
        self.assertIn(DEMO_WARNING, demo["warnings"])
        self.assertEqual(len(demo["accounts"]), 2)
        self.assertTrue(demo["configured"])
        self.assertIn("p=", demo["dns"]["dkim"]["value"])
        self.assertTrue(demo["diagnose"]["residential"]["likely"])


class MailActionsTest(MailCommon):
    def test_list_not_installed(self):
        run, _state = self.make_run()
        data = self.run_action("mail.list", {}, run, which={})
        self.assertFalse(data["postfix"]["installed"])
        self.assertFalse(data["dovecot"]["installed"])
        self.assertFalse(data["opendkim"]["installed"])
        self.assertFalse(data["configured"])
        self.assertEqual(data["accounts"], [])

    def test_list_installed(self):
        run, _state = self.make_run()
        data = self.run_action("mail.list", {}, run, is_root=False)
        self.assertTrue(data["postfix"]["installed"])
        self.assertIn("3.9.0", data["postfix"]["version"])
        self.assertTrue(data["postfix"]["active"])
        self.assertTrue(data["dovecot"]["installed"])
        self.assertIn("2.3.21", data["dovecot"]["version"])
        self.assertTrue(data["opendkim"]["installed"])
        self.assertFalse(data["configured"])
        self.assertEqual(data["settings"]["relay_mode"], "direct")
        self.assertIn("dkim", data["dns"])

    def test_root_required(self):
        run, _state = self.make_run()
        for action, params in (
            ("mail.diagnose", {}),
            ("mail.install", {}),
            ("mail.configure", {"domain": "example.org", "cert_site": "blog"}),
            ("mail.account.create", {"local": "contact"}),
            ("mail.account.password", {"address": "contact@example.org"}),
            ("mail.account.remove", {"address": "contact@example.org"}),
            ("mail.dkim.generate", {}),
            ("mail.dns.verify", {}),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action(action, params, run, is_root=False)
            self.assertEqual(ctx.exception.code, "root_required", action)

    def test_actions_registered(self):
        from hostdeck.helper.actions import ACTIONS, BACKUP_SOURCES

        for name in (
            "mail.list",
            "mail.diagnose",
            "mail.install",
            "mail.configure",
            "mail.account.create",
            "mail.account.password",
            "mail.account.remove",
            "mail.dkim.generate",
            "mail.dns.verify",
        ):
            self.assertIn(name, ACTIONS)
        self.assertFalse(ACTIONS["mail.list"].needs_root)
        self.assertTrue(ACTIONS["mail.configure"].needs_root)
        self.assertIn("etc/hostdeck/mail", BACKUP_SOURCES["mail"])
        self.assertIn("etc/postfix/main.cf", BACKUP_SOURCES["mail"])

    def test_diagnose(self):
        run, _state = self.make_run(ip="198.51.100.7", dig={"+short -x": ["host-198-51-100-7.dsl.example.net."]})
        with mock.patch.object(mail_actions, "_probe_port25", return_value=False):
            data = self.run_action("mail.diagnose", {}, run)
        self.assertEqual(data["ip"], "198.51.100.7")
        self.assertEqual(data["ptr"], "host-198-51-100-7.dsl.example.net")
        self.assertFalse(data["ptr_ok"])  # aucun nom d'hôte configuré pour comparer
        self.assertTrue(data["residential"]["likely"])
        self.assertIs(data["port25_ok"], False)
        self.assertIn("port25_blocked", data["warnings"])
        self.assertIn("residential_ip_likely", data["warnings"])
        self.assertEqual(self.journal_entries()[-1]["action"], "mail.diagnose")

    def test_diagnose_private_ip_and_no_ip(self):
        run, _state = self.make_run(ip="192.168.1.20", dig={})
        with mock.patch.object(mail_actions, "_probe_port25", return_value=True):
            data = self.run_action("mail.diagnose", {}, run)
        self.assertTrue(data["residential"]["likely"])
        self.assertEqual(data["residential"]["reason"], "private_ip")
        self.assertIs(data["port25_ok"], True)
        self.assertIn("ptr_missing", data["warnings"])
        run.handler = lambda argv, text: res(0, "") if argv and argv[0] == IP else res(1, "", "?")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.diagnose", {}, run)
        self.assertEqual(ctx.exception.code, "ip_failed")

    def test_install_success(self):
        run, state = self.make_run()
        no_mail = {k: v for k, v in WHICH.items() if k not in ("postfix", "dovecot", "opendkim")}
        data = self.run_action("mail.install", {}, run, which=no_mail)
        self.assertEqual(data["packages"], ["postfix", "dovecot", "opendkim"])
        self.assertTrue(data["active"])
        self.assertEqual(run.count([DNF, "install", "-y", "postfix", "dovecot", "opendkim"]), 1)
        for unit in ("postfix", "dovecot", "opendkim"):
            self.assertEqual(run.count(["systemctl", "enable", "--now", unit]), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.install")
        self.assertTrue(entries[-1]["ok"])
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_install_already_installed_skips_dnf(self):
        run, _state = self.make_run()
        self.run_action("mail.install", {}, run)
        self.assertEqual(run.count([DNF, "install", "-y"]), 0)

    def test_install_failure(self):
        run, _state = self.make_run(dnf_fail=True)
        no_mail = {k: v for k, v in WHICH.items() if k not in ("postfix", "dovecot", "opendkim")}
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.install", {}, run, which=no_mail)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_install_start_failure_disables(self):
        run, _state = self.make_run(start_fail_unit="dovecot")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.install", {}, run)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "postfix"]), 1)

    def test_configure_direct(self):
        run, _state = self.make_run()
        data = self.configure(run)
        self.assertEqual(data["backup"][:5], "mail-")
        self.assertTrue(data["reloaded"]["postfix"])
        self.assertTrue(data["reloaded"]["dovecot"])
        self.assertTrue(data["reloaded"]["opendkim"])
        main = self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8")
        self.assertIn("myhostname = mail.example.org", main)
        self.assertIn("smtpd_sasl_type = dovecot", main)
        self.assertIn("reject_unauth_destination", main)
        self.assertIn("smtp_sasl_auth_enable = no", main)
        self.assertIn("submission inet", self.root_file("/etc/postfix/master.cf").read_text(encoding="utf-8"))
        self.assertIn("ssl = yes", self.root_file("/etc/dovecot/local.conf").read_text(encoding="utf-8"))
        self.assertIn("Selector hostdeck", self.root_file("/etc/opendkim.conf").read_text(encoding="utf-8"))
        self.assertFalse(self.root_file("/etc/hostdeck/mail/sasl_passwd").exists())
        self.assertTrue(all(item["passed"] for item in data["relay_checks"]))
        self.assertEqual(run.count([POSTFIX, "check"]), 1)
        self.assertEqual(run.count([DOVECONF, "-n"]), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.configure")
        self.assertTrue(entries[-1]["ok"])
        self.assertEqual(entries[-1]["params"]["domain"], "example.org")

    def test_configure_relay_writes_sasl_0600(self):
        run, _state = self.make_run()
        data = self.configure(
            run,
            relay_mode="relay",
            relay_host="smtp.fournisseur.net",
            relay_port="587",
            relay_user="maison",
            relay_password="Secret-Relais-123",
        )
        sasl = self.root_file("/etc/hostdeck/mail/sasl_passwd")
        self.assertEqual(stat.S_IMODE(sasl.stat().st_mode), 0o600)
        self.assertEqual(sasl.read_text(encoding="utf-8"), "[smtp.fournisseur.net]:587 maison:Secret-Relais-123\n")
        main = self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8")
        self.assertIn("relayhost = [smtp.fournisseur.net]:587", main)
        self.assertIn("smtp_sasl_auth_enable = yes", main)
        self.assertIn("hash:/etc/hostdeck/mail/sasl_passwd", main)
        self.assertNotIn("Secret-Relais-123", main)
        self.assertEqual(run.count([POSTMAP, str(sasl)]), 1)
        entries = self.journal_entries()
        self.assertNotIn("Secret-Relais-123", json.dumps(entries))
        self.assertEqual(entries[-1]["params"]["relay_mode"], "relay")
        self.assertIn("preflight", "preflight")  # garde
        self.assertTrue(all(item["passed"] for item in data["relay_checks"]))
        # Relais incomplet : refusé avant toute écriture.
        with self.assertRaises(ActionError) as ctx:
            self.configure(run, relay_mode="relay", relay_host="smtp.fournisseur.net", relay_user="maison", relay_password="")
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_configure_inactive_services(self):
        run, _state = self.make_run(active={"postfix": False, "dovecot": False, "opendkim": False})
        data = self.configure(run)
        self.assertFalse(any(data["reloaded"].values()))
        self.assertEqual(run.count(["systemctl", "reload", "postfix"]), 0)

    def test_configure_postfix_check_failure_rolls_back(self):
        run, _state = self.make_run()
        self.configure(run)
        main = self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8")
        run.state["check_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.configure(run, domain="autre.org", hostname="mail.autre.org")
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertEqual(self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8"), main)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_configure_doveconf_failure_rolls_back(self):
        run, _state = self.make_run()
        run.state["doveconf_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.configure(run)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertFalse(self.root_file("/etc/postfix/main.cf").exists())
        self.assertFalse(self.root_file("/etc/dovecot/local.conf").exists())
        self.assertFalse((self.paths.etc / "mail" / "settings.json").exists())

    def test_configure_reload_failure_rolls_back(self):
        run, _state = self.make_run()
        self.configure(run)
        before = self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8")
        run.state["reload_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.configure(run, dkim_selector="mail2026")
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertEqual(self.root_file("/etc/postfix/main.cf").read_text(encoding="utf-8"), before)
        self.assertEqual(self.run_action("mail.list", {}, run)["settings"]["dkim_selector"], DEFAULT_SELECTOR)

    def test_configure_missing_certificate_and_unknown_site(self):
        run, _state = self.make_run()
        self.root_file("/etc/pki/tls/certs/hostdeck-blog.crt").unlink()
        with self.assertRaises(ActionError) as ctx:
            self.configure(run)
        self.assertEqual(ctx.exception.code, "cert_missing")
        with self.assertRaises(ActionError) as ctx:
            self.configure(run, cert_site="inconnu")
        self.assertEqual(ctx.exception.code, "unknown_site")
        self.assertEqual(run.count([POSTFIX, "check"]), 0)

    def test_configure_invalid_and_not_installed(self):
        run, _state = self.make_run()
        for params in (
            {"domain": ""},
            {"domain": "example.org", "cert_site": ""},
            {"domain": "example.org", "cert_site": "blog", "submission": False, "smtps": False, "imaps": False},
            {"domain": "example.org", "cert_site": "blog", "relay_mode": "relay", "relay_host": "smtp.x.net"},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("mail.configure", params, run)
            self.assertEqual(ctx.exception.code, "invalid_params", params)
        with self.assertRaises(ActionError) as ctx:
            self.run_action(
                "mail.configure",
                {"domain": "example.org", "cert_site": "blog"},
                run,
                which={k: v for k, v in WHICH.items() if k != "postfix"},
            )
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_account_create_mailbox(self):
        run, _state = self.make_run()
        self.configure(run)
        data = self.run_action("mail.account.create", {"local": "contact", "quota_mb": "2048"}, run)
        self.assertEqual(data["address"], "contact@example.org")
        self.assertEqual(data["kind"], "mailbox")
        self.assertEqual(data["quota_mb"], 2048)
        self.assertEqual(data["home"], "/var/vmail/example.org/contact")
        password = data["password"]
        self.assertGreaterEqual(len(password), 20)
        self.assertTrue(self.root_file("/var/vmail/example.org/contact").is_dir())
        secret = self.secret("contact@example.org")
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        self.assertIn(password, secret.read_text(encoding="utf-8"))
        users = self.root_file("/etc/hostdeck/mail/dovecot/users")
        self.assertEqual(stat.S_IMODE(users.stat().st_mode), 0o600)
        self.assertIn(f"contact@example.org:{{PLAIN}}{password}:1002:1002::/var/vmail/example.org/contact::", users.read_text(encoding="utf-8"))
        self.assertIn("contact@example.org example.org/contact/", self.root_file("/etc/hostdeck/mail/vmailbox").read_text(encoding="utf-8"))
        self.assertEqual(self.root_file("/etc/hostdeck/mail/virtual_domains").read_text(encoding="utf-8"), "example.org\n")
        accounts = parse_accounts((self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8"))
        self.assertEqual([a["address"] for a in accounts], ["contact@example.org"])
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.account.create")
        self.assertNotIn(password, json.dumps(entries))
        self.assertEqual(run.count(["systemctl", "reload", "dovecot"]), 2)
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_account_create_alias(self):
        run, _state = self.make_run()
        self.configure(run)
        data = self.run_action("mail.account.create", {"local": "ventes", "kind": "alias", "target": "contact@example.org"}, run)
        self.assertEqual(data["kind"], "alias")
        self.assertEqual(data["target"], "contact@example.org")
        self.assertNotIn("password", data)
        aliases = self.root_file("/etc/hostdeck/mail/aliases").read_text(encoding="utf-8")
        self.assertIn("ventes@example.org contact@example.org", aliases)
        self.assertEqual(run.count([POSTMAP, str(self.root_file("/etc/hostdeck/mail/aliases"))]), 2)
        self.assertFalse(self.secret("ventes@example.org").exists())
        accounts = parse_accounts((self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8"))
        self.assertEqual(accounts[0]["kind"], "alias")

    def test_account_create_duplicate_invalid_and_not_configured(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.create", {"local": "contact"}, run)
        self.assertEqual(ctx.exception.code, "mail_not_configured")
        self.configure(run)
        self.run_action("mail.account.create", {"local": "contact"}, run)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.create", {"local": "contact"}, run)
        self.assertEqual(ctx.exception.code, "account_exists")
        for params, code in (
            ({"local": "root"}, "invalid_params"),
            ({"local": "contact", "kind": "alias"}, "invalid_params"),
            ({"local": "ventes", "kind": "alias", "target": "ventes@example.org"}, "invalid_params"),
            ({"local": "autre", "domain": "autre.org"}, "invalid_params"),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("mail.account.create", params, run)
            self.assertEqual(ctx.exception.code, code, params)

    def test_account_create_reload_failure_rolls_back(self):
        run, state = self.make_run()
        self.configure(run)
        before = (self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8")
        state["reload_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.create", {"local": "contact"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertEqual((self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8"), before)
        self.assertFalse(self.root_file("/var/vmail/example.org/contact").exists())
        self.assertFalse(self.secret("contact@example.org").exists())
        self.assertFalse(self.root_file("/etc/hostdeck/mail/dovecot/users").exists())

    def test_account_password(self):
        run, _state = self.make_run()
        self.configure(run)
        created = self.run_action("mail.account.create", {"local": "contact"}, run)
        changed = self.run_action("mail.account.password", {"address": "contact@example.org"}, run)
        self.assertNotEqual(changed["password"], created["password"])
        secret = self.secret("contact@example.org")
        self.assertIn(changed["password"], secret.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        users = self.root_file("/etc/hostdeck/mail/dovecot/users").read_text(encoding="utf-8")
        self.assertIn(f"{{PLAIN}}{changed['password']}", users)
        self.assertNotIn(created["password"], users)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.account.password")
        self.assertNotIn(changed["password"], json.dumps(entries))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.password", {"address": "inconnu@example.org"}, run)
        self.assertEqual(ctx.exception.code, "unknown_account")

    def test_account_password_alias_refused(self):
        run, _state = self.make_run()
        self.configure(run)
        self.run_action("mail.account.create", {"local": "ventes", "kind": "alias", "target": "contact@example.org"}, run)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.password", {"address": "ventes@example.org"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_account_remove_mailbox_backs_up_folder(self):
        run, _state = self.make_run()
        self.configure(run)
        created = self.run_action("mail.account.create", {"local": "contact"}, run)
        maildir = self.root_file("/var/vmail/example.org/contact/Maildir")
        maildir.mkdir(parents=True, exist_ok=True)
        (maildir / "message.txt").write_text("bonjour", encoding="utf-8")
        data = self.run_action("mail.account.remove", {"address": "contact@example.org"}, run)
        self.assertTrue(data["removed"])
        self.assertFalse(self.root_file("/var/vmail/example.org/contact").exists())
        self.assertFalse(self.secret("contact@example.org").exists())
        backup_dir = Path(data["mailbox_backup"])
        self.assertTrue((backup_dir / "maildir" / "Maildir" / "message.txt").is_file())
        self.assertEqual((backup_dir / "maildir" / "Maildir" / "message.txt").read_text(encoding="utf-8"), "bonjour")
        self.assertEqual(parse_accounts((self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8")), [])
        self.assertNotIn("contact@example.org", self.root_file("/etc/hostdeck/mail/dovecot/users").read_text(encoding="utf-8"))
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.account.remove")
        self.assertNotIn(created["password"], json.dumps(entries))

    def test_account_remove_reload_failure_keeps_everything(self):
        run, state = self.make_run()
        self.configure(run)
        self.run_action("mail.account.create", {"local": "contact"}, run)
        state["reload_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.remove", {"address": "contact@example.org"}, run)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertTrue(self.root_file("/var/vmail/example.org/contact").is_dir())
        self.assertTrue(self.secret("contact@example.org").exists())
        accounts = parse_accounts((self.paths.etc / "mail" / "accounts.json").read_text(encoding="utf-8"))
        self.assertEqual([a["address"] for a in accounts], ["contact@example.org"])
        self.assertIn("contact@example.org", self.root_file("/etc/hostdeck/mail/dovecot/users").read_text(encoding="utf-8"))

    def test_account_remove_alias(self):
        run, _state = self.make_run()
        self.configure(run)
        self.run_action("mail.account.create", {"local": "contact"}, run)
        self.run_action("mail.account.create", {"local": "ventes", "kind": "alias", "target": "contact@example.org"}, run)
        data = self.run_action("mail.account.remove", {"address": "ventes@example.org"}, run)
        self.assertEqual(data["kind"], "alias")
        self.assertEqual(data["mailbox_backup"], "")
        self.assertNotIn("ventes@example.org", self.root_file("/etc/hostdeck/mail/aliases").read_text(encoding="utf-8"))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.account.remove", {"address": "ventes@example.org"}, run)
        self.assertEqual(ctx.exception.code, "unknown_account")

    def test_dkim_generate(self):
        run, _state = self.make_run()
        self.configure(run)
        data = self.run_action("mail.dkim.generate", {}, run)
        self.assertEqual(data["domain"], "example.org")
        self.assertEqual(data["selector"], DEFAULT_SELECTOR)
        self.assertEqual(data["p"], PUB_BODY)
        key_file = self.root_file("/etc/hostdeck/mail/dkim/example.org.key")
        self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
        self.assertEqual(key_file.read_text(encoding="utf-8"), PRIV_PEM)
        self.assertEqual(self.root_file("/etc/hostdeck/mail/dkim/example.org.pub").read_text(encoding="utf-8"), PUB_BODY + "\n")
        self.assertIn(f"p={PUB_BODY}", data["dns"]["dkim"]["value"])
        self.assertIn(f"p={PUB_BODY}", data["zone"])
        self.assertIn("hostdeck._domainkey.example.org example.org:/etc/hostdeck/mail/dkim/example.org.key", self.root_file("/etc/hostdeck/mail/dkim/KeyTable").read_text(encoding="utf-8"))
        self.assertEqual(run.count(["systemctl", "restart", "opendkim"]), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.dkim.generate")
        self.assertTrue(entries[-1]["ok"])
        listed = self.run_action("mail.list", {}, run, is_root=False)
        self.assertEqual(listed["dkim_public"]["example.org"], PUB_BODY)
        self.assertIn(f"p={PUB_BODY}", listed["dns"]["dkim"]["value"])

    def test_dkim_not_configured_and_openssl_failure(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.dkim.generate", {}, run)
        self.assertEqual(ctx.exception.code, "mail_not_configured")
        self.configure(run)
        run.state["openssl_fail"] = True
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.dkim.generate", {}, run)
        self.assertEqual(ctx.exception.code, "openssl_failed")
        self.assertFalse(self.root_file("/etc/hostdeck/mail/dkim/example.org.key").exists())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("mail.dkim.generate", {"domain": "autre.org"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_dns_verify_all_ok(self):
        run, _state = self.make_run()
        self.configure(run)
        dkim = self.run_action("mail.dkim.generate", {}, run)
        run.state["dig"] = {
            "MX example.org": ["10 mail.example.org."],
            "A mail.example.org": ["203.0.113.10"],
            "-x 203.0.113.10": ["mail.example.org."],
            "TXT example.org": ['"v=spf1 mx a:mail.example.org -all"'],
            "TXT hostdeck._domainkey.example.org": [f'"v=DKIM1; k=rsa; p={dkim["p"]}"'],
            "TXT _dmarc.example.org": ['"v=DMARC1; p=quarantine; rua=mailto:postmaster@example.org"'],
        }
        data = self.run_action("mail.dns.verify", {}, run)
        self.assertTrue(data["all_ok"], data["checks"])
        self.assertEqual(data["ip"], "203.0.113.10")
        for key in ("mx", "a", "ptr", "spf", "dkim", "dmarc"):
            self.assertTrue(data["checks"][key]["ok"], key)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "mail.dns.verify")
        self.assertTrue(entries[-1]["ok"])

    def test_dns_verify_partial_and_dig_missing(self):
        run, _state = self.make_run()
        self.configure(run)
        dkim = self.run_action("mail.dkim.generate", {}, run)
        run.state["dig"] = {
            "MX example.org": ["10 mail.example.org."],
            "TXT example.org": ['"v=spf1 mx -all"'],
        }
        data = self.run_action("mail.dns.verify", {}, run)
        self.assertFalse(data["all_ok"])
        self.assertTrue(data["checks"]["mx"]["ok"])
        self.assertTrue(data["checks"]["spf"]["ok"])
        self.assertFalse(data["checks"]["a"]["ok"])
        self.assertFalse(data["checks"]["dkim"]["ok"])
        self.assertFalse(data["checks"]["dmarc"]["ok"])
        self.assertFalse(self.journal_entries()[-1]["ok"])
        self.assertIn(dkim["p"], data["dns"]["dkim"]["value"])
        with mock.patch.object(mail_actions, "DIG_FALLBACK", "/nonexistent/dig"):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("mail.dns.verify", {}, run, which={k: v for k, v in WHICH.items() if k != "dig"})
        self.assertEqual(ctx.exception.code, "dig_unavailable")


if __name__ == "__main__":
    unittest.main()
