import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from hostdeck import i18n
from hostdeck.core.paths import Paths
from hostdeck.engine import sites as sites_mod
from hostdeck.engine.demo import DEMO_WARNING, demo_sites
from hostdeck.engine.runner import Result
from hostdeck.engine.sites import (
    GENERATED_POOL_HEADER,
    GENERATED_VHOST_HEADER,
    SiteValidationError,
    collect_sites,
    has_generated_header,
    normalize_domains,
    normalize_site,
    render_apache_vhost,
    render_nginx_vhost,
    render_pool,
    site_url,
    validate_docroot,
    validate_name,
)
from hostdeck.helper import sites_actions
from hostdeck.helper.server import ActionError, CommandResult, execute

APACHE_BIN = "/usr/sbin/httpd"
NGINX_BIN = "/usr/sbin/nginx"
PHP_BIN = "/usr/sbin/php-fpm"
DNF = "/usr/bin/dnf"
OPENSSL = "/usr/bin/openssl"
SEMANAGE = "/usr/sbin/semanage"
RESTORECON = "/usr/sbin/restorecon"

WHICH = {
    "httpd": APACHE_BIN,
    "nginx": NGINX_BIN,
    "php-fpm": PHP_BIN,
    "dnf": DNF,
    "openssl": OPENSSL,
    "semanage": SEMANAGE,
    "restorecon": RESTORECON,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler=None, default: CommandResult | None = None) -> None:
        self.calls: list[list[str]] = []
        self.handler = handler
        self.default = default or res()

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        if self.handler is not None:
            answer = self.handler(list(argv))
            if answer is not None:
                return answer
        return self.default

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]


def active_handler(httpd: str = "active", nginx: str = "inactive", php: str = "active", test_rc: int = 0, reload_rc: int = 0, rule=None):
    def handler(argv):
        if rule is not None:
            answer = rule(argv)
            if answer is not None:
                return answer
        if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3:
            states = {"httpd": httpd, "nginx": nginx, "php-fpm": php}
            state = states.get(argv[2], "inactive")
            if state == "active":
                return res(0, "active\n")
            return res(3, "inactive\n")
        if argv[:2] == ["systemctl", "is-enabled"] and len(argv) == 3:
            return res(0, "enabled\n")
        if argv[:2] == ["systemctl", "reload"] or argv[:2] == ["systemctl", "reload-or-restart"]:
            return res(reload_rc, "", "" if reload_rc == 0 else "reload failed\n")
        if argv and argv[0] in (APACHE_BIN, NGINX_BIN, PHP_BIN) and argv[1:] == ["-t"]:
            if test_rc == 0:
                return res(0, f"{Path(argv[0]).name}: configuration test is successful\n")
            return res(1, "", f"{Path(argv[0]).name}: configuration test failed\n")
        return None

    return handler


class SitesCommon(unittest.TestCase):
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
        (self.root / "srv/www/hostdeck").mkdir(parents=True)

    def enable_selinux(self, value: str = "1") -> None:
        (self.root / "sys/fs/selinux").mkdir(parents=True, exist_ok=True)
        (self.root / "sys/fs/selinux/enforce").write_text(value + "\n", encoding="utf-8")

    def run_action(self, action: str, params: dict, run: FakeRun, *, which=None):
        return execute(
            action,
            params,
            paths=self.paths,
            is_root=True,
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

    def site_params(self, **overrides) -> dict:
        params = {
            "name": "blog",
            "domains": ["blog.example.org", "www.blog.example.org"],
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


class ValidationTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(validate_name("Blog"), "blog")
        self.assertEqual(validate_name("mon-site-2"), "mon-site-2")
        for bad in ("", "-blog", "blog-", "a" * 33, "blog.fr", "bl g", "blog;rm", None, 12):
            with self.assertRaises(SiteValidationError):
                validate_name(bad)

    def test_domains(self):
        self.assertEqual(
            normalize_domains("Blog.Example.org, www.blog.example.org, blog.example.org"),
            ["blog.example.org", "www.blog.example.org"],
        )
        self.assertEqual(normalize_domains(["example.org"]), ["example.org"])
        for bad in ("", " ", ["bad domain"], ["-x.org"], ["http://x.org"], ["a/b"], 12):
            with self.assertRaises(SiteValidationError):
                normalize_domains(bad)

    def test_docroot(self):
        self.assertEqual(validate_docroot("", "blog"), "/srv/www/hostdeck/blog")
        self.assertEqual(validate_docroot(None, "blog"), "/srv/www/hostdeck/blog")
        self.assertEqual(validate_docroot("/srv/www/hostdeck/blog/", "blog"), "/srv/www/hostdeck/blog")
        for bad in ("relative/path", "/srv/www/../etc", "/etc/passwd", "/usr/share", "/", "/srv/www/hostdeck", "/var/lib/mysql", "/tmp/a b", "/tmp/a;b"):
            with self.assertRaises(SiteValidationError):
                validate_docroot(bad, "blog")

    def test_normalize_site(self):
        site = normalize_site({"name": "Blog", "domains": "blog.example.org", "server": "nginx"})
        self.assertEqual(
            site,
            {
                "name": "blog",
                "domains": ["blog.example.org"],
                "docroot": "/srv/www/hostdeck/blog",
                "server": "nginx",
                "php": "none",
                "php_pool": "site",
                "redirect_https": False,
                "cert": "none",
                "enabled": True,
            },
        )
        with self.assertRaises(SiteValidationError):
            normalize_site({"name": "blog", "domains": "blog.example.org", "server": "lighttpd"})
        with self.assertRaises(SiteValidationError):
            normalize_site({"name": "blog", "domains": "blog.example.org", "server": "apache", "php": "7.4"})
        with self.assertRaises(SiteValidationError):
            normalize_site({"name": "blog", "domains": "blog.example.org", "server": "apache", "php_pool": "autre"})
        with self.assertRaises(SiteValidationError):
            normalize_site({"name": "blog", "domains": "blog.example.org", "server": "apache", "cert": "letsencrypt"})
        with self.assertRaises(SiteValidationError):
            normalize_site(
                {"name": "blog", "domains": "blog.example.org", "server": "apache", "redirect_https": True}
            )


class RenderTest(unittest.TestCase):
    def render(self, **overrides) -> dict:
        return normalize_site({"name": "blog", "domains": ["blog.example.org", "www.blog.example.org"], "server": "apache", **overrides})

    def test_apache_simple(self):
        text = render_apache_vhost(self.render())
        self.assertTrue(text.startswith(GENERATED_VHOST_HEADER))
        self.assertIn("ServerName blog.example.org", text)
        self.assertIn("ServerAlias www.blog.example.org", text)
        self.assertIn('DocumentRoot "/srv/www/hostdeck/blog"', text)
        self.assertIn("Require all granted", text)
        self.assertIn("Options -Indexes +FollowSymLinks", text)
        self.assertNotIn("SSLEngine", text)
        self.assertNotIn("FilesMatch", text)
        self.assertNotIn("Redirect", text)
        self.assertNotIn(":443", text)

    def test_apache_php_https(self):
        text = render_apache_vhost(
            self.render(php="8.5", php_pool="site", cert="selfsigned", redirect_https=True)
        )
        self.assertIn("Redirect permanent / https://blog.example.org/", text)
        self.assertIn("<VirtualHost *:443>", text)
        self.assertIn("SSLEngine on", text)
        self.assertIn("SSLCertificateFile /etc/pki/tls/certs/hostdeck-blog.crt", text)
        self.assertIn("SSLCertificateKeyFile /etc/pki/tls/private/hostdeck-blog.key", text)
        self.assertIn('SetHandler "proxy:unix:/run/php-fpm/hostdeck-blog.sock|fcgi://localhost"', text)
        self.assertEqual(text.count("SSLEngine on"), 1)
        self.assertEqual(text.count("<VirtualHost *:80>"), 1)

    def test_apache_shared_pool_socket(self):
        text = render_apache_vhost(self.render(php="8.5", php_pool="shared"))
        self.assertIn("proxy:unix:/run/php-fpm/hostdeck-shared.sock|fcgi://localhost", text)

    def test_nginx_simple(self):
        site = self.render(server="nginx")
        text = render_nginx_vhost(site)
        self.assertTrue(text.startswith(GENERATED_VHOST_HEADER))
        self.assertIn("listen 80;", text)
        self.assertIn("server_name blog.example.org www.blog.example.org;", text)
        self.assertIn("root /srv/www/hostdeck/blog;", text)
        self.assertNotIn("443", text)
        self.assertNotIn("fastcgi_pass", text)
        self.assertEqual(text.count("server {"), 1)

    def test_nginx_php_https_redirect(self):
        site = self.render(server="nginx", php="8.5", php_pool="shared", cert="selfsigned", redirect_https=True)
        text = render_nginx_vhost(site)
        self.assertEqual(text.count("server {"), 2)
        self.assertIn("return 301 https://$host$request_uri;", text)
        self.assertIn("listen 443 ssl;", text)
        self.assertIn("ssl_certificate /etc/pki/tls/certs/hostdeck-blog.crt;", text)
        self.assertIn("ssl_certificate_key /etc/pki/tls/private/hostdeck-blog.key;", text)
        self.assertIn("fastcgi_pass unix:/run/php-fpm/hostdeck-shared.sock;", text)
        self.assertEqual(text.count("fastcgi_pass"), 1)
        # Bloc 80 : redirection seulement, pas de racine.
        first = text.split("server {")[1]
        self.assertNotIn("root /srv", first)

    def test_pool_per_site_apache(self):
        site = self.render(php="8.5", php_pool="site")
        text = render_pool(site)
        self.assertTrue(text.startswith(GENERATED_POOL_HEADER))
        self.assertIn("[hostdeck-blog]", text)
        self.assertIn("listen = /run/php-fpm/hostdeck-blog.sock", text)
        self.assertIn("listen.mode = 0660", text)
        self.assertNotIn("listen.acl_users", text)
        self.assertIn("security.limit_extensions = .php", text)

    def test_pool_nginx_has_acl_users(self):
        site = self.render(server="nginx", php="8.5", php_pool="site")
        text = render_pool(site)
        self.assertIn("listen.acl_users = apache,nginx", text)
        shared = render_pool(self.render(server="nginx", php="8.5", php_pool="shared"), shared=True)
        self.assertIn("[hostdeck-shared]", shared)
        self.assertIn("listen = /run/php-fpm/hostdeck-shared.sock", shared)
        self.assertIn("listen.acl_users = apache,nginx", shared)

    def test_headers_and_url(self):
        self.assertTrue(has_generated_header(render_apache_vhost(self.render())))
        self.assertTrue(has_generated_header(render_pool(self.render(php="8.5")), pool=True))
        self.assertFalse(has_generated_header("# fichier utilisateur\n"))
        self.assertFalse(has_generated_header(""))
        self.assertEqual(site_url(self.render()), "http://blog.example.org/")
        self.assertEqual(site_url(self.render(cert="selfsigned")), "https://blog.example.org/")


class SitesApplyTest(SitesCommon):
    def test_apply_creates_site_files(self):
        self.enable_selinux()
        run = FakeRun(handler=active_handler())
        data = self.run_action(
            "sites.apply",
            self.site_params(php="8.5", php_pool="site", cert="selfsigned", redirect_https=True),
            run,
        )
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        self.assertTrue(conf.is_file())
        text = conf.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(GENERATED_VHOST_HEADER))
        self.assertIn("SSLEngine on", text)
        pool = self.root / "etc/php-fpm.d/hostdeck-blog.conf"
        self.assertTrue(pool.is_file())
        self.assertIn("listen = /run/php-fpm/hostdeck-blog.sock", pool.read_text(encoding="utf-8"))
        meta = self.paths.sites_dir / "blog.json"
        self.assertTrue(meta.is_file())
        stored = json.loads(meta.read_text(encoding="utf-8"))
        self.assertEqual(stored["hostdeck_site"], "hostdeck-site")
        self.assertEqual(stored["name"], "blog")
        self.assertEqual(stored["php"], "8.5")
        docroot = self.root / "srv/www/hostdeck/blog"
        self.assertTrue(docroot.is_dir())
        self.assertEqual(stat.S_IMODE(docroot.stat().st_mode), 0o755)
        # Sauvegarde, certificat, SELinux, tests, rechargement.
        self.assertTrue(data["backup"].startswith("sites-"))
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())
        self.assertEqual(run.count([OPENSSL, "req"]), 1)
        self.assertEqual(data["conf_path"], "/etc/httpd/conf.d/hostdeck-blog.conf")
        self.assertEqual(data["pool_path"], "/etc/php-fpm.d/hostdeck-blog.conf")
        semanage_calls = run.find([SEMANAGE, "fcontext", "-a"])
        self.assertEqual(len(semanage_calls), 1)
        self.assertIn("httpd_sys_content_t", semanage_calls[0])
        self.assertIn("/srv/www/hostdeck/blog(/.*)?", semanage_calls[0])
        self.assertEqual(run.count([RESTORECON, "-R"]), 1)
        # php-fpm -t puis httpd -t, puis rechargements.
        self.assertEqual(run.count([PHP_BIN, "-t"]), 1)
        self.assertEqual(run.count([APACHE_BIN, "-t"]), 1)
        self.assertEqual(run.count(["systemctl", "reload", "httpd"]), 1)
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php-fpm"]), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "sites.apply")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["user"], "alice")
        self.assertIn("écriture de /etc/httpd/conf.d/hostdeck-blog.conf", entry["command"])
        self.assertIn("semanage fcontext", entry["command"])
        self.assertNotIn("chmod 777", entry["command"])

    def test_apply_nginx_shared_pool_and_acl(self):
        run = FakeRun(handler=active_handler(httpd="inactive", nginx="active"))
        data = self.run_action(
            "sites.apply",
            self.site_params(server="nginx", php="8.5", php_pool="shared"),
            run,
        )
        conf = (self.root / "etc/nginx/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("fastcgi_pass unix:/run/php-fpm/hostdeck-shared.sock;", conf)
        pool = (self.root / "etc/php-fpm.d/hostdeck-shared.conf").read_text(encoding="utf-8")
        self.assertIn("[hostdeck-shared]", pool)
        self.assertIn("listen.acl_users = apache,nginx", pool)
        self.assertEqual(run.count(["systemctl", "reload", "nginx"]), 1)
        self.assertEqual(run.count(["systemctl", "reload", "httpd"]), 0)
        self.assertEqual(data["pool_path"], "/etc/php-fpm.d/hostdeck-shared.conf")
        # SELinux absent dans cet environnement de test : simple avertissement.
        self.assertIn("selinux_disabled", data["warnings"])

    def test_apply_selinux_already_defined_uses_modify(self):
        self.enable_selinux()

        def rule(argv):
            if argv[:3] == [SEMANAGE, "fcontext", "-a"]:
                return res(1, "", "ValueError: File context for /srv/www/hostdeck/blog(/.*)? already defined\n")
            return None

        run = FakeRun(handler=active_handler(rule=rule))
        data = self.run_action("sites.apply", self.site_params(), run)
        self.assertEqual(run.count([SEMANAGE, "fcontext", "-a"]), 1)
        self.assertEqual(run.count([SEMANAGE, "fcontext", "-m"]), 1)
        self.assertNotIn("semanage_failed", data["warnings"])

    def test_apply_rollback_on_config_test_failure(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        before = conf.read_bytes()
        meta = self.paths.sites_dir / "blog.json"
        meta_before = meta.read_bytes()

        failing = FakeRun(handler=active_handler(test_rc=1, rule=lambda argv: res(1, "", "httpd: Syntax error\n") if argv == [APACHE_BIN, "-t"] else None))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(domains="new.example.org"), failing)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertIn("Syntax error", ctx.exception.message)
        self.assertEqual(conf.read_bytes(), before)
        self.assertEqual(meta.read_bytes(), meta_before)
        self.assertEqual(failing.count(["systemctl", "reload", "httpd"]), 0)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["action"], "sites.apply")

    def test_apply_rollback_removes_new_site_on_failure(self):
        failing = FakeRun(handler=active_handler(rule=lambda argv: res(1, "", "boom\n") if argv == [APACHE_BIN, "-t"] else None))
        with self.assertRaises(ActionError):
            self.run_action("sites.apply", self.site_params(), failing)
        self.assertFalse((self.root / "etc/httpd/conf.d/hostdeck-blog.conf").exists())
        self.assertFalse((self.paths.sites_dir / "blog.json").exists())
        self.assertFalse((self.root / "srv/www/hostdeck/blog").exists())

    def test_apply_rollback_on_reload_failure(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        before = conf.read_bytes()
        failing = FakeRun(handler=active_handler(reload_rc=1))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(domains="autre.example.org"), failing)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertEqual(conf.read_bytes(), before)
        # Un second rechargement tente de rétablir la conf précédente.
        self.assertEqual(failing.count(["systemctl", "reload", "httpd"]), 2)

    def test_apply_refuses_foreign_file(self):
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        conf.write_text("# Mon fichier à moi\nServerName blog.example.org\n", encoding="utf-8")
        run = FakeRun(handler=active_handler())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(), run)
        self.assertEqual(ctx.exception.code, "foreign_file")
        self.assertEqual(conf.read_text(encoding="utf-8"), "# Mon fichier à moi\nServerName blog.example.org\n")
        self.assertFalse((self.paths.sites_dir / "blog.json").exists())
        self.assertEqual(self.journal_entries(), [])
        self.assertEqual(run.count([APACHE_BIN, "-t"]), 0)

    def test_apply_refuses_foreign_pool_without_overwrite(self):
        pool = self.root / "etc/php-fpm.d/hostdeck-blog.conf"
        pool.write_text("[www]\nlisten = /run/php-fpm/www.sock\n", encoding="utf-8")
        run = FakeRun(handler=active_handler())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(php="8.5"), run)
        self.assertEqual(ctx.exception.code, "foreign_file")
        self.assertIn("/etc/php-fpm.d/hostdeck-blog.conf", ctx.exception.message)
        self.assertFalse((self.root / "etc/httpd/conf.d/hostdeck-blog.conf").exists())

    def test_apply_php_not_installed(self):
        which = dict(WHICH)
        which.pop("php-fpm")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(php="8.5"), FakeRun(handler=active_handler()), which=which)
        self.assertEqual(ctx.exception.code, "not_installed")
        self.assertEqual(self.journal_entries(), [])

    def test_apply_server_not_installed(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(), FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_apply_invalid_params_is_rejected(self):
        for params in (
            self.site_params(name="../etc"),
            self.site_params(domains=""),
            self.site_params(docroot="/etc/hostdeck"),
            self.site_params(cert="none", redirect_https=True),
            self.site_params(server="lighttpd"),
            self.site_params(php="5.6"),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("sites.apply", params, FakeRun(handler=active_handler()))
            self.assertEqual(ctx.exception.code, "invalid_params")

    def test_apply_inactive_server_skips_reload(self):
        run = FakeRun(handler=active_handler(httpd="inactive", nginx="inactive", php="inactive"))
        data = self.run_action("sites.apply", self.site_params(), run)
        self.assertIn("server_inactive", data["warnings"])
        self.assertFalse(data["reloaded"])
        self.assertEqual(run.count(["systemctl", "reload", "httpd"]), 0)
        self.assertTrue((self.root / "etc/httpd/conf.d/hostdeck-blog.conf").is_file())

    def test_disable_then_enable(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        enabled = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        disabled = self.root / "etc/httpd/conf.d/hostdeck-blog.conf.disabled"
        data = self.run_action("sites.apply", self.site_params(enabled=False), run)
        self.assertFalse(enabled.exists())
        self.assertTrue(disabled.is_file())
        self.assertEqual(data["conf_path"], "/etc/httpd/conf.d/hostdeck-blog.conf.disabled")
        stored = json.loads((self.paths.sites_dir / "blog.json").read_text(encoding="utf-8"))
        self.assertFalse(stored["enabled"])
        data = self.run_action("sites.apply", self.site_params(enabled=True), run)
        self.assertTrue(enabled.is_file())
        self.assertFalse(disabled.exists())

    def test_switch_server_replaces_vhost(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        apache_conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        self.assertTrue(apache_conf.is_file())
        data = self.run_action("sites.apply", self.site_params(server="nginx"), run)
        self.assertFalse(apache_conf.exists())
        nginx_conf = self.root / "etc/nginx/conf.d/hostdeck-blog.conf"
        self.assertTrue(nginx_conf.is_file())
        self.assertIn("listen 80;", nginx_conf.read_text(encoding="utf-8"))
        self.assertEqual(data["site"]["server"], "nginx")

    def test_repair_missing_conf_on_update(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        conf.unlink()
        self.run_action("sites.apply", self.site_params(), run)
        self.assertTrue(conf.is_file())

    def test_remove_site_keeps_docroot(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(php="8.5"), run)
        docroot = self.root / "srv/www/hostdeck/blog"
        (docroot / "index.html").write_text("bonjour", encoding="utf-8")
        data = self.run_action("sites.remove", {"name": "blog"}, run)
        self.assertFalse((self.root / "etc/httpd/conf.d/hostdeck-blog.conf").exists())
        self.assertFalse((self.root / "etc/php-fpm.d/hostdeck-blog.conf").exists())
        self.assertFalse((self.paths.sites_dir / "blog.json").exists())
        self.assertTrue((docroot / "index.html").is_file())
        self.assertTrue(data["docroot_kept"])
        self.assertTrue(data["backup"].startswith("sites-"))
        self.assertEqual(run.count(["systemctl", "reload", "httpd"]), 2)  # 1 pour apply, 1 pour remove
        self.assertEqual(self.journal_entries()[-1]["action"], "sites.remove")
        self.assertTrue(self.journal_entries()[-1]["ok"])

    def test_remove_rollback_on_test_failure(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        before = conf.read_bytes()
        failing = FakeRun(handler=active_handler(rule=lambda argv: res(1, "", "httpd: bad\n") if argv == [APACHE_BIN, "-t"] else None))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.remove", {"name": "blog"}, failing)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertEqual(conf.read_bytes(), before)
        self.assertTrue((self.paths.sites_dir / "blog.json").is_file())

    def test_remove_unknown_site(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.remove", {"name": "absent"}, FakeRun(handler=active_handler()))
        self.assertEqual(ctx.exception.code, "unknown_site")

    def test_remove_refuses_foreign_conf(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(), run)
        conf = self.root / "etc/httpd/conf.d/hostdeck-blog.conf"
        conf.write_text("# fichier remplacé à la main\n", encoding="utf-8")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.remove", {"name": "blog"}, run)
        self.assertEqual(ctx.exception.code, "foreign_file")
        self.assertTrue(conf.is_file())

    def test_remove_invalid_name(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.remove", {"name": "../x"}, FakeRun())
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_list_sites_read_only(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(php="8.5"), run)
        listed = execute("sites.list", {}, paths=self.paths, is_root=False, root=self.root, run=run, which=WHICH.get)
        self.assertTrue(listed["readable"])
        self.assertTrue(listed["php85_installed"])
        self.assertEqual(len(listed["sites"]), 1)
        site = listed["sites"][0]
        self.assertEqual(site["name"], "blog")
        self.assertEqual(site["domains"], ["blog.example.org", "www.blog.example.org"])
        self.assertTrue(site["conf_exists"])
        self.assertTrue(site["pool_exists"])
        self.assertEqual(site["socket"], "/run/php-fpm/hostdeck-blog.sock")
        self.assertEqual(site["conf_path"], "/etc/httpd/conf.d/hostdeck-blog.conf")

    def test_list_missing_directory(self):
        listed = execute("sites.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
        self.assertEqual(listed["sites"], [])
        self.assertTrue(listed["readable"])
        self.assertTrue(listed["php85_installed"])
        self.assertEqual(listed["php_versions"]["8.5"], True)
        self.assertEqual(listed["php_versions"]["8.4"], False)
        self.assertEqual(listed["selinux"], "disabled")


class SiteTestActionTest(SitesCommon):
    def test_test_by_name(self):
        run = FakeRun(handler=active_handler())
        self.run_action("sites.apply", self.site_params(server="nginx", php="8.5"), run)
        run.calls.clear()
        data = self.run_action("site.test", {"name": "blog"}, run)
        self.assertTrue(data["passed"])
        self.assertEqual(data["server"], "nginx")
        self.assertIn("successful", data["output"])
        self.assertEqual(run.count([NGINX_BIN, "-t"]), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "site.test")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["command"], f"{NGINX_BIN} -t")

    def test_test_failure_logged(self):
        run = FakeRun(handler=active_handler(rule=lambda argv: res(1, "", "nginx: [emerg] bad\n") if argv == [NGINX_BIN, "-t"] else None))
        data = self.run_action("site.test", {"server": "nginx"}, run)
        self.assertFalse(data["passed"])
        self.assertIn("bad", data["output"])
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertIn("bad", entry["error"])

    def test_test_unknown_and_invalid(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("site.test", {"name": "absent"}, FakeRun())
        self.assertEqual(ctx.exception.code, "unknown_site")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("site.test", {"server": "lighttpd"}, FakeRun())
        self.assertEqual(ctx.exception.code, "invalid_params")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("site.test", {"server": "nginx"}, FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "not_installed")


class PhpInstallTest(SitesCommon):
    def test_install_php85(self):
        run = FakeRun(handler=active_handler(php="inactive"))
        data = self.run_action("php85.install", {}, run)
        install_call = run.calls[0]
        self.assertEqual(install_call[:3], [DNF, "install", "-y"])
        self.assertIn("php-cli", install_call)
        self.assertIn("php-fpm", install_call)
        for ext in ("php-mbstring", "php-xml", "php-gd", "php-mysqlnd", "php-opcache"):
            self.assertIn(ext, install_call)
        self.assertEqual(run.count([PHP_BIN, "-t"]), 1)
        self.assertTrue(data["started"])
        self.assertEqual(run.count(["systemctl", "enable", "--now", "php-fpm"]), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "php85.install")
        self.assertTrue(entry["ok"])
        self.assertIn("dnf install -y php-cli php-fpm", entry["command"])

    def test_install_already_active(self):
        run = FakeRun(handler=active_handler(php="active"))
        data = self.run_action("php85.install", {}, run)
        self.assertFalse(data["started"])
        self.assertEqual(data["note"], "already_active")
        self.assertEqual(run.count(["systemctl", "enable", "--now", "php-fpm"]), 0)

    def test_install_dnf_failure(self):
        run = FakeRun(handler=lambda argv: res(1, "", "Error: no package\n") if argv[:1] == [DNF] else None)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php85.install", {}, run)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertIn("no package", ctx.exception.message)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_install_start_failure_disables(self):
        def rule(argv):
            if argv[:4] == ["systemctl", "enable", "--now", "php-fpm"]:
                return res(1, "", "job failed\n")
            return None

        run = FakeRun(handler=active_handler(php="inactive", rule=rule))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php85.install", {}, run)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "php-fpm"]), 1)

    def test_install_without_dnf(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php85.install", {}, FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "install_failed")


class SelinuxActionTest(SitesCommon):
    def test_selinux_disabled(self):
        (self.root / "srv/www/hostdeck/blog").mkdir(parents=True)
        run = FakeRun(handler=active_handler())
        data = self.run_action("selinux.fcontext", {"path": "/srv/www/hostdeck/blog"}, run)
        self.assertFalse(data["applied"])
        self.assertEqual(data["reason"], "selinux_disabled")
        self.assertEqual(run.count([SEMANAGE]), 0)

    def test_selinux_applied(self):
        self.enable_selinux("1")
        (self.root / "srv/www/hostdeck/blog").mkdir(parents=True)
        run = FakeRun()
        data = self.run_action("selinux.fcontext", {"path": "/srv/www/hostdeck/blog"}, run)
        self.assertTrue(data["applied"])
        self.assertEqual(data["pattern"], "/srv/www/hostdeck/blog(/.*)?")
        semanage = run.find([SEMANAGE, "fcontext", "-a", "-t", "httpd_sys_content_t"])
        self.assertEqual(len(semanage), 1)
        restore = run.find([RESTORECON, "-R"])
        self.assertEqual(len(restore), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "selinux.fcontext")
        self.assertTrue(entry["ok"])
        self.assertIn("semanage fcontext -a -t httpd_sys_content_t", entry["command"])

    def test_selinux_missing_tools(self):
        self.enable_selinux()
        (self.root / "srv/www/hostdeck/blog").mkdir(parents=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("selinux.fcontext", {"path": "/srv/www/hostdeck/blog"}, FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertIn("semanage", ctx.exception.message)

    def test_selinux_invalid_path(self):
        for params in ({}, {"path": "/etc"}, {"path": "relatif"}, {"path": "/srv/www/hostdeck/absent"}):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("selinux.fcontext", params, FakeRun())
            self.assertEqual(ctx.exception.code, "invalid_params")


class CollectSitesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.default(env={"HOME": self._tmp.name}, home=self._tmp.name)

    def test_collect_ok(self):
        class Runner:
            def __init__(self) -> None:
                self.calls = []

            def call(self, action, params=None, **_kwargs):
                self.calls.append((action, params))
                if action == "sites.list":
                    return Result(True, {"sites": [{"name": "blog"}], "readable": True, "php85_installed": True})
                if action == "systemd.status":
                    return Result(
                        True,
                        {
                            "systemd": True,
                            "units": {
                                "httpd": {"installed": True, "active": "inactive"},
                                "nginx": {"installed": True, "active": "active"},
                                "php-fpm": {"installed": True, "active": "active"},
                            },
                        },
                    )
                return Result(False, code="unknown_action")

        runner = Runner()
        data = collect_sites(self.paths, runner)
        self.assertEqual([s["name"] for s in data["sites"]], ["blog"])
        self.assertEqual(data["active"], ["nginx"])
        self.assertTrue(data["php85_installed"])
        self.assertTrue(data["php_fpm_active"])
        self.assertEqual(data["warnings"], [])
        self.assertEqual(runner.calls[1], ("systemd.status", {"units": ["httpd", "nginx", "php-fpm"]}))

    def test_collect_failures(self):
        class Runner:
            def call(self, action, params=None, **_kwargs):
                return Result(False, code="internal_error", message="boom")

        data = collect_sites(self.paths, Runner())
        self.assertEqual(data["sites"], [])
        self.assertIn("sites_list_failed", data["warnings"])
        self.assertIn("systemd_status_failed", data["warnings"])
        self.assertFalse(data["systemd"])
        self.assertFalse(data["php85_installed"])

    def test_collect_unreadable(self):
        class Runner:
            def call(self, action, params=None, **_kwargs):
                if action == "sites.list":
                    return Result(True, {"sites": [], "readable": False, "php85_installed": False})
                return Result(True, {"systemd": True, "units": {}})

        data = collect_sites(self.paths, Runner())
        self.assertIn("sites_unreadable", data["warnings"])

    def test_demo_sites_shape(self):
        data = demo_sites()
        self.assertIn(DEMO_WARNING, data["warnings"])
        self.assertEqual([s["name"] for s in data["sites"]], ["blog", "boutique"])
        self.assertEqual(data["active"], ["apache"])
        self.assertTrue(data["php85_installed"])
        for site in data["sites"]:
            self.assertIn(site["server"], ("apache", "nginx"))
            self.assertIn("conf_path", site)


class TranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.install("fr")

    def test_new_site_strings_translated(self):
        self.assertEqual(i18n.install("en"), "en")
        self.assertEqual(i18n._("Nouveau site"), "New site")
        self.assertEqual(i18n._("Aperçu du fichier de configuration"), "Configuration file preview")
        self.assertEqual(i18n.install("fr"), "fr")
        self.assertEqual(i18n._("Nouveau site"), "Nouveau site")


if __name__ == "__main__":
    unittest.main()
