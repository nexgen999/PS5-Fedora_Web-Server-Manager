import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine import domains as dom
from hostdeck.engine import sites as sites_mod
from hostdeck.engine.demo import DEMO_WARNING
from hostdeck.engine.domains import demo_access
from hostdeck.engine.sites import (
    SiteValidationError,
    normalize_proxies,
    normalize_proxy_location,
    normalize_site,
    render_apache_vhost,
    render_nginx_vhost,
)
from hostdeck.helper.server import ActionError, CommandResult, execute

APACHE_BIN = "/usr/sbin/httpd"
NGINX_BIN = "/usr/sbin/nginx"
OPENSSL = "/usr/bin/openssl"
CURL = "/usr/bin/curl"
CERTBOT = "/usr/bin/certbot"
DNF = "/usr/bin/dnf"
GETENT = "/usr/bin/getent"
SS = "/usr/bin/ss"
IP = "/usr/sbin/ip"
RESTORECON = "/usr/sbin/restorecon"

WHICH = {
    "httpd": APACHE_BIN,
    "nginx": NGINX_BIN,
    "openssl": OPENSSL,
    "curl": CURL,
    "certbot": CERTBOT,
    "dnf": DNF,
    "getent": GETENT,
    "ss": SS,
    "ip": IP,
    "restorecon": RESTORECON,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler=None, default: CommandResult | None = None) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []
        self.handler = handler
        self.default = default or res()

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        self.inputs.append(input_text)
        if self.handler is not None:
            answer = self.handler(list(argv), input_text)
            if answer is not None:
                return answer
        return self.default

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]

    def input_for(self, argv_start: list[str]) -> str:
        for call, text in zip(self.calls, self.inputs):
            if call[: len(argv_start)] == argv_start:
                return text or ""
        return ""


class Common(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc-hostdeck"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.root = base / "root"
        (self.root / "run/systemd/system").mkdir(parents=True)
        (self.root / "etc/httpd/conf.d").mkdir(parents=True)
        (self.root / "etc/nginx/conf.d").mkdir(parents=True)
        (self.root / "etc/php-fpm.d").mkdir(parents=True)
        (self.root / "srv/www/hostdeck/blog").mkdir(parents=True)
        (self.root / "etc/pki/tls/certs").mkdir(parents=True)
        (self.root / "etc/pki/tls/private").mkdir(parents=True)

    def run_action(self, action: str, params: dict, run: FakeRun, *, which=None, is_root: bool = True):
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

    def write_site(self, *, name="blog", cert="selfsigned", enabled=True, docroot="/srv/www/hostdeck/blog"):
        payload = {
            "hostdeck_site": "hostdeck-site",
            "name": name,
            "domains": [f"{name}.example.org"],
            "docroot": docroot,
            "server": "apache",
            "php": "none",
            "php_pool": "site",
            "redirect_https": False,
            "cert": cert,
            "enabled": enabled,
            "proxies": [],
        }
        self.paths.sites_dir.mkdir(parents=True, exist_ok=True)
        (self.paths.sites_dir / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    def live_files(self, name="blog"):
        base = self.root / "etc/letsencrypt/live" / f"hostdeck-{name}"
        base.mkdir(parents=True, exist_ok=True)
        (base / "fullchain.pem").write_text("-----BEGIN CERTIFICATE-----\nLE\n-----END CERTIFICATE-----\n", encoding="utf-8")
        (base / "privkey.pem").write_text("-----BEGIN PRIVATE KEY-----\nLE\n-----END PRIVATE KEY-----\n", encoding="utf-8")
        return base


def ddns_handler(*, remote_ip="203.0.113.5", local_ip="192.168.1.20", update_reply="good 192.168.1.20", dns_ok=True, ss_ok=True, certbot_rc=0, certbot_err="", certbot_out="Successfully received certificate.\n"):
    def handler(argv, input_text):
        if argv[:2] == ["systemctl", "is-active"]:
            return res(0, "active\n")
        if argv[:2] == ["systemctl", "is-enabled"]:
            return res(0, "enabled\n")
        if argv[:3] == ["systemctl", "enable", "--now"]:
            return res(0)
        if argv[:2] == ["systemctl", "disable", "--now"]:
            return res(0)
        if argv[:2] == ["systemctl", "daemon-reload"]:
            return res(0)
        if argv[:2] == ["systemctl", "reload"]:
            return res(0)
        if argv[0] in (APACHE_BIN, NGINX_BIN) and argv[1:] == ["-t"]:
            return res(0, "Syntax OK\n")
        if argv[0] == IP:
            if "addr" in argv:
                return res(0, f"2: enp3s0    inet {local_ip}/24 scope global enp3s0\n")
            return res(0, f"1.1.1.1 via 192.168.1.1 dev enp3s0 src {local_ip} uid 0\n")
        if argv[0] == CURL:
            text = input_text or ""
            if "ip.changeip.com" in text or "dns.example.net/ip" in text:
                return res(0, remote_ip + "\n")
            if "nic.changeip.com/nic/update" in text:
                return res(0, update_reply + "\n")
            return res(0, "OK\n")
        if argv[0] == GETENT:
            if dns_ok:
                return res(0, "203.0.113.5 STREAM blog.example.org\n")
            return res(2, "", "getent: no result\n")
        if argv[0] == SS and ss_ok:
            return res(0, "LISTEN 0 511 0.0.0.0:80 0.0.0.0:*\nLISTEN 0 511 [::]:80 [::]:*\n")
        if argv[0] == SS:
            return res(0, "LISTEN 0 511 0.0.0.0:22 0.0.0.0:*\n")
        if argv[0] == OPENSSL and "x509" in argv:
            return res(0, "notAfter=Mar  4 12:00:00 2027 GMT\n")
        if argv[0] == CERTBOT:
            return res(certbot_rc, certbot_out, certbot_err)
        if argv[0] == DNF:
            return res(0, "Installed\n")
        return None

    return handler


class EngineTest(unittest.TestCase):
    def test_normalize_ddns_changeip(self):
        config = dom.normalize_ddns(
            {"provider": "changeip", "hostname": "Maison.ChangeIP.net", "username": "bob@example.org", "interface": "enp3s0"}
        )
        self.assertEqual(config["hostname"], "maison.changeip.net")
        self.assertEqual(config["provider"], "changeip")
        self.assertEqual(config["interface"], "enp3s0")
        with self.assertRaises(dom.DomainValidationError):
            dom.normalize_ddns({"provider": "ovh", "hostname": "a.example.org", "username": "bob"})
        with self.assertRaises(dom.DomainValidationError):
            dom.normalize_ddns({"provider": "changeip", "hostname": "pas un hôte", "username": "bob"})
        with self.assertRaises(dom.DomainValidationError):
            dom.normalize_ddns({"provider": "changeip", "hostname": "a.example.org", "username": ""})
        with self.assertRaises(dom.DomainValidationError):
            dom.normalize_ddns({"provider": "changeip", "hostname": "a.example.org", "username": "bob", "interface": "enp3s0; rm -rf /"})

    def test_normalize_ddns_custom_template(self):
        config = dom.normalize_ddns(
            {
                "provider": "custom",
                "hostname": "a.example.org",
                "url_template": "https://dns.example.net/update?host={hostname}&ip={ip}&user={username}&pass={password}",
                "check_url": "https://dns.example.net/ip",
            }
        )
        self.assertEqual(config["provider"], "custom")
        self.assertEqual(config["username"], "")
        self.assertEqual(config["check_url"], "https://dns.example.net/ip")
        for bad in (
            "ftp://example.net/update",
            "https://example.net/update?x={inconnu}",
            "https://example.net/update?x=1 2",
            "https://example.net/update?a=\"b\"",
            "pas une url",
        ):
            with self.assertRaises(dom.DomainValidationError, msg=bad):
                dom.normalize_ddns({"provider": "custom", "hostname": "a.example.org", "url_template": bad})

    def test_build_urls_and_secret_handling(self):
        config = dom.normalize_ddns({"provider": "changeip", "hostname": "home.changeip.net", "username": "bob"})
        url = dom.build_update_url(config, "203.0.113.5", "s3cr3t")
        self.assertEqual(url, "https://nic.changeip.com/nic/update?hostname=home.changeip.net&myip=203.0.113.5")
        self.assertEqual(dom.build_check_url(config, "s3cr3t"), "https://ip.changeip.com/")
        stdin_text = dom.curl_request_config(url, "bob", 'p"a\\ss')
        self.assertIn('user = "bob:p\\"a\\\\ss"', stdin_text)
        self.assertIn(f'url = "{url}"', stdin_text)
        custom = dom.normalize_ddns(
            {"provider": "custom", "hostname": "a.example.org", "url_template": "https://dns.example.net/u?h={hostname}&i={ip}&u={username}&p={password}"}
        )
        self.assertEqual(
            dom.build_update_url(custom, "203.0.113.5", "a b&c"),
            "https://dns.example.net/u?h=a.example.org&i=203.0.113.5&u=&p=a%20b%26c",
        )
        self.assertEqual(dom.build_check_url(custom, "x"), "")

    def test_parse_responses_and_compare(self):
        self.assertTrue(dom.parse_update_response("changeip", 0, "good 203.0.113.5")["ok"])
        self.assertEqual(dom.parse_update_response("changeip", 0, "nochg 203.0.113.5")["status"], "unchanged")
        self.assertEqual(dom.parse_update_response("changeip", 0, "badauth")["code"], "auth_failed")
        self.assertEqual(dom.parse_update_response("changeip", 0, "nohost")["code"], "host_unknown")
        self.assertEqual(dom.parse_update_response("changeip", 0, "911")["code"], "provider_error")
        self.assertFalse(dom.parse_update_response("changeip", 7, "")["ok"])
        self.assertTrue(dom.parse_update_response("custom", 0, "ok")["ok"])
        self.assertEqual(dom.compare_ips("1.2.3.4", "1.2.3.4"), "up_to_date")
        self.assertEqual(dom.compare_ips("1.2.3.4", "1.2.3.5"), "update_needed")
        self.assertEqual(dom.compare_ips("", "1.2.3.5"), "unknown")
        self.assertEqual(dom.parse_ipv4("203.0.113.5\n"), "203.0.113.5")
        self.assertEqual(dom.parse_ipv4("999.1.1.1"), "")

    def test_cert_expiry_and_classification(self):
        now = datetime(2027, 2, 1, 12, 0, tzinfo=timezone.utc)
        info = dom.cert_expiry_info("notAfter=Mar  4 12:00:00 2027 GMT\n", now)
        self.assertTrue(info["valid"])
        self.assertEqual(info["days_left"], 31)
        self.assertFalse(info["expired"])
        self.assertEqual(datetime.fromisoformat(info["expires_at"]).day, 4)
        expired = dom.cert_expiry_info("notAfter=Jan  1 12:00:00 2027 GMT", now)
        self.assertTrue(expired["expired"])
        self.assertFalse(dom.cert_expiry_info("n'importe quoi", now)["valid"])
        self.assertEqual(dom.classify_certbot_failure("Timeout during connect (likely firewall problem)")[0], "port80_blocked")
        self.assertEqual(dom.classify_certbot_failure("DNS problem: NXDOMAIN looking up A")[0], "dns_failed")
        self.assertEqual(dom.classify_certbot_failure("DNSSEC bogus")[0], "dns_failed")
        self.assertEqual(dom.classify_certbot_failure("autre erreur")[0], "certbot_failed")
        self.assertEqual(dom.format_days_left(31), "31 j")
        self.assertEqual(dom.format_days_left(-2), "expiré depuis 2 j")
        self.assertEqual(dom.format_days_left(None), "—")

    def test_systemd_units(self):
        service = dom.render_ddns_service()
        self.assertIn("ExecStart=/usr/libexec/hostdeck/hostdeck-helper ddns.update", service)
        self.assertIn("Type=oneshot", service)
        timer = dom.render_ddns_timer()
        self.assertIn("OnUnitActiveSec=5min", timer)
        self.assertIn("Unit=hostdeck-ddns.service", timer)
        self.assertIn("WantedBy=timers.target", timer)

    def test_demo_access(self):
        data = demo_access()
        self.assertEqual(data["warnings"], [DEMO_WARNING])
        self.assertTrue(data["ddns_configured"])
        self.assertEqual(data["sites"][0]["cert"], "letsencrypt")


class ProxyEngineTest(unittest.TestCase):
    def site(self, **overrides):
        proxies = overrides.pop("proxies", None)
        site = normalize_site(
            {
                "name": "blog",
                "domains": ["blog.example.org"],
                "server": "apache",
                "cert": "none",
                **overrides,
            }
        )
        if proxies is not None:
            site["proxies"] = normalize_proxies(proxies)
        return site

    def test_validate_proxy(self):
        loc = normalize_proxy_location({"path": "api/", "target": "http://127.0.0.1:8080/", "websocket": True})
        self.assertEqual(loc, {"path": "/api", "target": "http://127.0.0.1:8080", "websocket": True})
        loc2 = normalize_proxy_location({"path": "/v1", "target": "https://backend.example.org/ws"})
        self.assertEqual(loc2["target"], "https://backend.example.org/ws")
        self.assertFalse(loc2["websocket"] is False)
        for bad in (
            {"path": "/", "target": "http://127.0.0.1:8080"},
            {"path": "/api/../x", "target": "http://127.0.0.1:8080"},
            {"path": "/api", "target": "ftp://127.0.0.1:8080"},
            {"path": "/api", "target": "http://127.0.0.1:99999"},
            {"path": "/api", "target": "http://127.0.0.1:abc"},
            {"path": "/api", "target": "http://user:pass@127.0.0.1:8080"},
            {"path": "/api", "target": "http://[::1]:8080"},
            {"path": "/api", "target": "http://127.0.0.1:8080/a b"},
            {"path": "/api", "target": ""},
        ):
            with self.assertRaises(SiteValidationError, msg=str(bad)):
                normalize_proxy_location(bad)
        with self.assertRaises(SiteValidationError):
            normalize_proxies([
                {"path": "/api", "target": "http://127.0.0.1:8080"},
                {"path": "/api", "target": "http://127.0.0.1:9090"},
            ])

    def test_apache_proxy_block(self):
        site = self.site(proxies=[{"path": "/api", "target": "http://127.0.0.1:8080", "websocket": True}])
        text = render_apache_vhost(site)
        self.assertIn("ProxyPreserveHost On", text)
        self.assertIn('ProxyPass "/api" "http://127.0.0.1:8080/api" retry=0 upgrade=websocket', text)
        self.assertIn('ProxyPassReverse "/api" "http://127.0.0.1:8080/api"', text)
        self.assertIn('RequestHeader set X-Forwarded-For "expr=%{REMOTE_ADDR}"', text)
        self.assertIn('RequestHeader set X-Forwarded-Proto "expr=%{REQUEST_SCHEME}"', text)
        self.assertIn('RequestHeader set Upgrade "expr=%{HTTP:Upgrade}"', text)
        self.assertNotIn("ProxyPass", render_apache_vhost(self.site()))

    def test_nginx_proxy_block(self):
        site = self.site(
            server="nginx",
            cert="selfsigned",
            proxies=[{"path": "/api", "target": "http://127.0.0.1:8080", "websocket": True}],
        )
        text = render_nginx_vhost(site)
        self.assertEqual(text.count("location /api {"), 2)
        self.assertIn("proxy_pass http://127.0.0.1:8080;", text)
        self.assertIn("proxy_http_version 1.1;", text)
        self.assertIn("proxy_set_header Host $host;", text)
        self.assertIn("proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;", text)
        self.assertIn("proxy_set_header X-Forwarded-Proto $scheme;", text)
        self.assertIn("proxy_set_header Upgrade $http_upgrade;", text)
        self.assertIn('proxy_set_header Connection "upgrade";', text)
        plain = render_nginx_vhost(
            self.site(server="nginx", proxies=[{"path": "/api", "target": "http://127.0.0.1:8080", "websocket": False}])
        )
        self.assertNotIn("Upgrade $http_upgrade", plain)
        self.assertNotIn("location /api", render_nginx_vhost(self.site(server="nginx")))

    def test_letsencrypt_cert_choice(self):
        site = self.site(cert="letsencrypt")
        self.assertEqual(site["cert"], "letsencrypt")
        text = render_apache_vhost(site)
        self.assertIn("<VirtualHost *:443>", text)
        self.assertIn("SSLCertificateFile /etc/pki/tls/certs/hostdeck-blog.crt", text)
        self.assertIn("HTTPS : Let's Encrypt", text)


class DdnsActionsTest(Common):
    def setUp(self) -> None:
        super().setUp()
        self.params = {
            "provider": "changeip",
            "hostname": "home.changeip.net",
            "username": "bob",
            "password": "Sup3r-Secret!",
            "interface": "enp3s0",
        }

    def test_save_writes_config_and_secret_0600(self):
        run = FakeRun(handler=ddns_handler())
        data = self.run_action("ddns.save", self.params, run)
        self.assertTrue(data["configured"])
        config_file = dom.ddns_config_file(self.paths)
        secret_file = dom.ddns_secret_file(self.paths)
        self.assertTrue(config_file.is_file())
        self.assertTrue(secret_file.is_file())
        self.assertEqual(stat.S_IMODE(secret_file.stat().st_mode), 0o600)
        self.assertEqual(secret_file.read_text(encoding="utf-8"), "Sup3r-Secret!\n")
        config_text = config_file.read_text(encoding="utf-8")
        self.assertNotIn("Sup3r-Secret!", config_text)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "ddns.save")
        self.assertTrue(entry["ok"])
        self.assertNotIn("Sup3r-Secret!", json.dumps(entry))
        # Relecture non-root : le secret n'est jamais renvoyé.
        listed = self.run_action("ddns.list", {}, run, is_root=False)
        self.assertTrue(listed["has_secret"])
        self.assertEqual(listed["config"]["hostname"], "home.changeip.net")
        self.assertNotIn("Sup3r-Secret!", json.dumps(listed))
        self.assertNotIn("password", listed["config"])

    def test_save_keeps_existing_secret_when_empty(self):
        run = FakeRun(handler=ddns_handler())
        self.run_action("ddns.save", self.params, run)
        params = dict(self.params, password="", hostname="autre.changeip.net")
        self.run_action("ddns.save", params, run)
        secret_file = dom.ddns_secret_file(self.paths)
        self.assertEqual(secret_file.read_text(encoding="utf-8"), "Sup3r-Secret!\n")
        self.assertIn("autre.changeip.net", dom.ddns_config_file(self.paths).read_text(encoding="utf-8"))

    def test_save_requires_password_first_time(self):
        run = FakeRun(handler=ddns_handler())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ddns.save", dict(self.params, password=""), run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_check_up_to_date_and_to_correct(self):
        self.run_action("ddns.save", self.params, FakeRun(handler=ddns_handler()))
        run = FakeRun(handler=ddns_handler(remote_ip="192.168.1.20"))
        data = self.run_action("ddns.check", {}, run)
        self.assertEqual(data["local_ip"], "192.168.1.20")
        self.assertEqual(data["remote_ip"], "192.168.1.20")
        self.assertEqual(data["status"], "up_to_date")
        self.assertTrue(data["up_to_date"])
        run2 = FakeRun(handler=ddns_handler(remote_ip="198.51.100.9"))
        data2 = self.run_action("ddns.check", {}, run2)
        self.assertEqual(data2["status"], "update_needed")
        self.assertFalse(data2["up_to_date"])
        # curl reçoit l'URL et les identifiants sur stdin, jamais dans argv.
        curl_calls = run.find([CURL])
        self.assertEqual(len(curl_calls), 1)
        stdin_text = run.input_for([CURL])
        self.assertIn("ip.changeip.com", stdin_text)
        self.assertIn("user = \"bob:Sup3r-Secret!\"", stdin_text)
        self.assertNotIn("Sup3r-Secret!", json.dumps(curl_calls))

    def test_update_good_nocg_and_error(self):
        self.run_action("ddns.save", self.params, FakeRun(handler=ddns_handler()))
        run = FakeRun(handler=ddns_handler(update_reply="good 192.168.1.20"))
        data = self.run_action("ddns.update", {}, run)
        self.assertEqual(data["status"], "updated")
        self.assertEqual(data["ip"], "192.168.1.20")
        self.assertEqual(self.journal_entries()[-1]["action"], "ddns.update")
        nocg = self.run_action("ddns.update", {}, FakeRun(handler=ddns_handler(update_reply="nochg 192.168.1.20")))
        self.assertEqual(nocg["status"], "unchanged")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ddns.update", {}, FakeRun(handler=ddns_handler(update_reply="badauth")))
        self.assertEqual(ctx.exception.code, "auth_failed")
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertNotIn("Sup3r-Secret!", json.dumps(entry))

    def test_update_local_ip_failure(self):
        self.run_action("ddns.save", self.params, FakeRun(handler=ddns_handler()))

        def handler(argv, input_text):
            if argv[0] == IP:
                return res(1, "", "Device \"enp3s0\" does not exist.\n")
            return ddns_handler()(argv, input_text)

        with self.assertRaises(ActionError) as ctx:
            self.run_action("ddns.update", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "ip_failed")
        self.assertIn("enp3s0", ctx.exception.message)

    def test_update_not_configured(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("ddns.update", {}, FakeRun(handler=ddns_handler()))
        self.assertEqual(ctx.exception.code, "not_configured")

    def test_custom_provider_update_and_check(self):
        params = {
            "provider": "custom",
            "hostname": "home.example.org",
            "username": "bob",
            "password": "tok&en",
            "interface": "",
            "url_template": "https://dns.example.net/update?host={hostname}&ip={ip}&token={password}",
            "check_url": "https://dns.example.net/ip?host={hostname}",
        }
        self.run_action("ddns.save", params, FakeRun(handler=ddns_handler()))
        run = FakeRun(handler=ddns_handler(update_reply="ok"))
        data = self.run_action("ddns.update", {}, run)
        self.assertEqual(data["status"], "updated")
        stdin_text = run.input_for([CURL])
        self.assertIn("https://dns.example.net/update?host=home.example.org&ip=192.168.1.20&token=tok%26en", stdin_text)
        self.assertNotIn("user = ", stdin_text)
        check = self.run_action("ddns.check", {}, FakeRun(handler=ddns_handler(remote_ip="192.168.1.20")))
        self.assertTrue(check["up_to_date"])

    def test_enable_and_disable_service(self):
        self.run_action("ddns.save", self.params, FakeRun(handler=ddns_handler()))
        run = FakeRun(handler=ddns_handler())
        data = self.run_action("ddns.enable", {}, run)
        self.assertTrue(data["enabled"])
        self.assertTrue(data["active"])
        service = self.root / "etc/systemd/system/hostdeck-ddns.service"
        timer = self.root / "etc/systemd/system/hostdeck-ddns.timer"
        self.assertTrue(service.is_file())
        self.assertIn("OnUnitActiveSec=5min", timer.read_text(encoding="utf-8"))
        self.assertEqual(run.count(["systemctl", "daemon-reload"]), 1)
        self.assertEqual(run.count(["systemctl", "enable", "--now", "hostdeck-ddns.timer"]), 1)
        self.assertEqual(self.journal_entries()[-1]["action"], "ddns.enable")
        run2 = FakeRun(handler=ddns_handler())
        off = self.run_action("ddns.disable", {}, run2)
        self.assertFalse(off["enabled"])
        self.assertFalse(service.exists())
        self.assertFalse(timer.exists())
        self.assertEqual(run2.count(["systemctl", "disable", "--now", "hostdeck-ddns.timer"]), 1)

    def test_enable_rolls_back_units_on_failure(self):
        self.run_action("ddns.save", self.params, FakeRun(handler=ddns_handler()))

        def handler(argv, input_text):
            if argv[:3] == ["systemctl", "enable", "--now"]:
                return res(1, "", "Failed to enable unit\n")
            return ddns_handler()(argv, input_text)

        with self.assertRaises(ActionError) as ctx:
            self.run_action("ddns.enable", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertFalse((self.root / "etc/systemd/system/hostdeck-ddns.timer").exists())
        self.assertFalse((self.root / "etc/systemd/system/hostdeck-ddns.service").exists())


class CertActionsTest(Common):
    def test_cert_list_reports_expiry(self):
        self.write_site(cert="letsencrypt")
        crt, key = sites_mod.cert_paths("blog")
        (self.root / crt.lstrip("/")).write_text("cert", encoding="utf-8")
        (self.root / key.lstrip("/")).write_text("key", encoding="utf-8")
        run = FakeRun(handler=ddns_handler())
        data = self.run_action("cert.list", {}, run, is_root=False)
        self.assertTrue(data["certbot_installed"])
        self.assertEqual(len(data["sites"]), 1)
        site = data["sites"][0]
        self.assertEqual(site["cert"], "letsencrypt")
        self.assertTrue(site["has_cert"])
        self.assertTrue(site["expires_at"].startswith("2027-03-04"))
        self.assertIsInstance(site["days_left"], int)

    def test_cert_install_traps_timer(self):
        run = FakeRun(handler=ddns_handler())
        data = self.run_action("cert.install", {}, run)
        self.assertTrue(data["certbot_installed"])
        self.assertEqual(data["packages"], ["certbot", "python3-certbot-nginx", "python3-certbot-apache"])
        install = run.find([DNF, "install", "-y"])
        self.assertEqual(len(install), 1)
        self.assertIn("certbot", install[0])
        self.assertIn("python3-certbot-nginx", install[0])
        self.assertIn("python3-certbot-apache", install[0])
        self.assertEqual(self.journal_entries()[-1]["action"], "cert.install")

    def test_cert_issue_success(self):
        self.write_site(cert="selfsigned")
        run_holder = {}

        def handler(argv, input_text):
            if argv[0] == CERTBOT and "certonly" in argv:
                self.live_files("blog")
            return ddns_handler()(argv, input_text)

        run = FakeRun(handler=handler)
        run_holder["r"] = run
        data = self.run_action("cert.issue", {"name": "blog", "email": ""}, run)
        self.assertEqual(data["cert"], "letsencrypt")
        certbot_calls = run.find([CERTBOT, "certonly"])
        self.assertEqual(len(certbot_calls), 1)
        args = certbot_calls[0]
        self.assertIn("--webroot", args)
        self.assertIn(str(self.root / "srv/www/hostdeck/blog"), args)
        self.assertIn("hostdeck-blog", args)
        self.assertIn("blog.example.org", args)
        self.assertIn("--register-unsafely-without-email", args)
        self.assertTrue((self.root / "srv/www/hostdeck/blog/.well-known/acme-challenge").is_dir())
        crt, key = sites_mod.cert_paths("blog")
        crt_file = self.root / crt.lstrip("/")
        key_file = self.root / key.lstrip("/")
        self.assertIn("BEGIN CERTIFICATE", crt_file.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
        meta = json.loads((self.paths.sites_dir / "blog.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["cert"], "letsencrypt")
        conf = (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("<VirtualHost *:443>", conf)
        self.assertIn("SSLEngine on", conf)
        self.assertEqual(run.count(["systemctl", "reload", "httpd"]), 1)
        self.assertEqual(self.journal_entries()[-1]["action"], "cert.issue")
        self.assertTrue(self.journal_entries()[-1]["ok"])

    def test_cert_issue_uses_email_when_given(self):
        self.write_site(cert="none")

        def handler(argv, input_text):
            if argv[0] == CERTBOT and "certonly" in argv:
                self.live_files("blog")
            return ddns_handler()(argv, input_text)

        run = FakeRun(handler=handler)
        self.run_action("cert.issue", {"name": "blog", "email": "bob@example.org"}, run)
        args = run.find([CERTBOT, "certonly"])[0]
        self.assertIn("--email", args)
        self.assertIn("bob@example.org", args)

    def test_cert_issue_dns_failure_message(self):
        self.write_site(cert="selfsigned")
        run = FakeRun(handler=ddns_handler(dns_ok=False))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.issue", {"name": "blog"}, run)
        self.assertEqual(ctx.exception.code, "dns_failed")
        self.assertIn("DNSSEC", ctx.exception.message)
        self.assertEqual(run.count([CERTBOT, "certonly"]), 0)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_cert_issue_port80_blocked_preflight(self):
        self.write_site(cert="selfsigned")
        run = FakeRun(handler=ddns_handler(ss_ok=False))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.issue", {"name": "blog"}, run)
        self.assertEqual(ctx.exception.code, "port80_blocked")
        self.assertIn("port 80", ctx.exception.message)
        self.assertEqual(run.count([CERTBOT, "certonly"]), 0)

    def test_cert_issue_server_inactive(self):
        self.write_site(cert="selfsigned")

        def handler(argv, input_text):
            if argv[:3] == ["systemctl", "is-active", "httpd"]:
                return res(3, "inactive\n")
            return ddns_handler()(argv, input_text)

        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.issue", {"name": "blog"}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "port80_blocked")

    def test_cert_issue_certbot_failure_classified(self):
        self.write_site(cert="selfsigned")
        run = FakeRun(handler=ddns_handler(certbot_rc=1, certbot_err="Detail: Timeout during connect (likely firewall problem)\n"))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.issue", {"name": "blog"}, run)
        self.assertEqual(ctx.exception.code, "port80_blocked")
        self.assertIn("probable", ctx.exception.message)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_cert_issue_requires_certbot(self):
        self.write_site(cert="selfsigned")
        which = dict(WHICH)
        which.pop("certbot")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.issue", {"name": "blog"}, FakeRun(handler=ddns_handler()), which=which)
        self.assertEqual(ctx.exception.code, "certbot_missing")

    def test_cert_renew_copies_and_reloads(self):
        self.write_site(cert="letsencrypt")
        self.live_files("blog")
        run = FakeRun(handler=ddns_handler())
        data = self.run_action("cert.renew", {}, run)
        self.assertEqual(data["renewed"], ["blog"])
        self.assertEqual(data["reloaded"], ["httpd"])
        crt, key = sites_mod.cert_paths("blog")
        self.assertIn("LE", (self.root / crt.lstrip("/")).read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE((self.root / key.lstrip("/")).stat().st_mode), 0o600)
        self.assertIn("blog", data["expires"])
        self.assertEqual(run.count([CERTBOT, "renew", "--non-interactive"]), 1)
        self.assertEqual(self.journal_entries()[-1]["action"], "cert.renew")

    def test_cert_renew_failure_classified(self):
        run = FakeRun(handler=ddns_handler(certbot_rc=1, certbot_err="DNS problem: SERVFAIL looking up A\n"))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("cert.renew", {}, run)
        self.assertEqual(ctx.exception.code, "dns_failed")


class ProxyActionTest(Common):
    def site_params(self, **overrides):
        params = {
            "name": "blog",
            "domains": ["blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "none",
            "php_pool": "site",
            "redirect_https": False,
            "cert": "none",
            "enabled": True,
        }
        params.update(overrides)
        return params

    def test_proxy_save_renders_and_keeps_on_site_apply(self):
        run = FakeRun(handler=ddns_handler())
        self.run_action("sites.apply", self.site_params(), run)
        proxies = [{"path": "/api", "target": "http://127.0.0.1:8080", "websocket": True}]
        data = self.run_action("proxy.save", {"name": "blog", "proxies": proxies}, run)
        self.assertEqual(data["site"]["proxies"], proxies)
        conf = (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn('ProxyPass "/api" "http://127.0.0.1:8080/api" retry=0 upgrade=websocket', conf)
        self.assertEqual(self.journal_entries()[-1]["action"], "proxy.save")
        # Un sites.apply sans proxies conserve les emplacements existants.
        self.run_action("sites.apply", self.site_params(domains=["blog.example.org", "www.example.org"]), run)
        self.assertIn("ProxyPass", (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8"))
        listed = self.run_action("sites.list", {}, run, is_root=False)
        self.assertEqual(listed["sites"][0]["proxies"], proxies)
        # Retrait des emplacements.
        self.run_action("proxy.save", {"name": "blog", "proxies": []}, run)
        self.assertNotIn("ProxyPass", (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8"))

    def test_proxy_save_rejects_invalid_target(self):
        run = FakeRun(handler=ddns_handler())
        self.run_action("sites.apply", self.site_params(), run)
        with self.assertRaises(ActionError) as ctx:
            self.run_action(
                "proxy.save",
                {"name": "blog", "proxies": [{"path": "/api", "target": "http://127.0.0.1:70000"}]},
                run,
            )
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_proxy_save_rolls_back_on_config_failure(self):
        self.run_action("sites.apply", self.site_params(), FakeRun(handler=ddns_handler()))
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        before = conf.read_bytes()
        meta_before = (self.paths.sites_dir / "blog.json").read_bytes()

        failing = FakeRun(
            handler=lambda argv, input_text: res(1, "", "httpd: Syntax error\n")
            if argv == [APACHE_BIN, "-t"]
            else ddns_handler()(argv, input_text)
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action(
                "proxy.save",
                {"name": "blog", "proxies": [{"path": "/api", "target": "http://127.0.0.1:8080"}]},
                failing,
            )
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertEqual(conf.read_bytes(), before)
        self.assertEqual((self.paths.sites_dir / "blog.json").read_bytes(), meta_before)
        self.assertEqual(failing.count(["systemctl", "reload", "httpd"]), 0)

    def test_sites_apply_letsencrypt_requires_cert(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(cert="letsencrypt"), FakeRun(handler=ddns_handler()))
        self.assertEqual(ctx.exception.code, "cert_missing")


if __name__ == "__main__":
    unittest.main()
