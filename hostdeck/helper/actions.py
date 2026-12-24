"""Liste fermée des actions que l'assistant accepte.

Tout ce qui n'est pas déclaré ici est refusé. Les unités systemd, les verbes,
les serveurs web et les types de sauvegarde sont limités par des listes blanches.
"""

from __future__ import annotations

from dataclasses import dataclass

HELPER_DEFAULT_PATH = "/usr/libexec/hostdeck/hostdeck-helper"
POLKIT_ACTION_ID = "org.nexgen999.HostDeck.helper"


@dataclass(frozen=True)
class ActionSpec:
    name: str
    needs_root: bool
    privileged: bool  # écrit dans le journal système


# unité systemd -> binaire principal (pour détecter une installation sans systemd)
UNIT_WHITELIST: dict[str, str] = {
    "httpd": "httpd",
    "nginx": "nginx",
    "php-fpm": "php-fpm",
    "php83-php-fpm": "php83",
    "php84-php-fpm": "php84",
    "php86-php-fpm": "php86",
    "mariadb": "mariadbd",
    "postfix": "postfix",
    "dovecot": "dovecot",
    "vsftpd": "vsftpd",
    "firewalld": "firewall-cmd",
    "hostdeck-ddns.service": "hostdeck-helper",
    "hostdeck-ddns.timer": "hostdeck-helper",
    "certbot-renew.service": "certbot",
    "certbot-renew.timer": "certbot",
}

SERVICE_VERBS = ("start", "stop", "restart", "reload")
MAX_UNITS_PER_CALL = 20

# services firewalld que HostDeck sait ouvrir
FIREWALL_SERVICES = ("http", "https")

# sauvegardes de configuration : type -> chemins relatifs à la racine
BACKUP_SOURCES: dict[str, tuple[str, ...]] = {
    "webserver": (
        "etc/httpd/conf/httpd.conf",
        "etc/httpd/conf.d",
        "etc/nginx/nginx.conf",
        "etc/nginx/conf.d",
        "etc/hostdeck/settings.json",
    ),
    "sites": (
        "etc/httpd/conf.d",
        "etc/nginx/conf.d",
        "etc/php-fpm.d",
        "etc/opt/remi",
    ),
    "php": (
        "etc/php.d",
        "etc/php-fpm.d",
        "etc/opt/remi",
        "etc/hostdeck/php",
    ),
    "mariadb": (
        "etc/my.cnf",
        "etc/my.cnf.d",
        "etc/hostdeck/db",
    ),
    "domains": (
        "etc/hostdeck/ddns",
        "etc/hostdeck/secrets/ddns.txt",
        "etc/hostdeck/sites",
    ),
    "apps": (
        "etc/hostdeck/apps",
        "etc/hostdeck/sites",
        "etc/httpd/conf.d",
        "etc/nginx/conf.d",
    ),
    "containers": (
        "etc/hostdeck/containers",
    ),
    "ftp": (
        "etc/hostdeck/ftp",
        "etc/hostdeck/secrets",
        "etc/systemd/system/vsftpd.service.d",
        "etc/ssh/sshd_config.d/hostdeck-sftp.conf",
    ),
    "mail": (
        "etc/hostdeck/mail",
        "etc/hostdeck/secrets",
        "etc/postfix/main.cf",
        "etc/postfix/master.cf",
        "etc/dovecot/local.conf",
        "etc/opendkim.conf",
    ),
}
MAX_BACKUPS_PER_SCOPE = 10

ACTIONS: dict[str, ActionSpec] = {
    "system.info": ActionSpec("system.info", needs_root=False, privileged=False),
    "systemd.status": ActionSpec("systemd.status", needs_root=False, privileged=False),
    "systemd.control": ActionSpec("systemd.control", needs_root=True, privileged=True),
    "webserver.test": ActionSpec("webserver.test", needs_root=True, privileged=True),
    "webserver.install": ActionSpec("webserver.install", needs_root=True, privileged=True),
    "webserver.switch": ActionSpec("webserver.switch", needs_root=True, privileged=True),
    "firewall.web_status": ActionSpec("firewall.web_status", needs_root=False, privileged=False),
    "firewall.open_web": ActionSpec("firewall.open_web", needs_root=True, privileged=True),
    "backup.list": ActionSpec("backup.list", needs_root=False, privileged=False),
    "backup.create": ActionSpec("backup.create", needs_root=True, privileged=True),
    "sites.list": ActionSpec("sites.list", needs_root=False, privileged=False),
    "sites.apply": ActionSpec("sites.apply", needs_root=True, privileged=True),
    "sites.remove": ActionSpec("sites.remove", needs_root=True, privileged=True),
    "site.test": ActionSpec("site.test", needs_root=True, privileged=True),
    "php85.install": ActionSpec("php85.install", needs_root=True, privileged=True),
    "selinux.fcontext": ActionSpec("selinux.fcontext", needs_root=True, privileged=True),
    "php.list": ActionSpec("php.list", needs_root=False, privileged=False),
    "php.install": ActionSpec("php.install", needs_root=True, privileged=True),
    "php.configure": ActionSpec("php.configure", needs_root=True, privileged=True),
    "php.extensions.install": ActionSpec("php.extensions.install", needs_root=True, privileged=True),
    "php.test": ActionSpec("php.test", needs_root=True, privileged=True),
    "db.list": ActionSpec("db.list", needs_root=False, privileged=False),
    "db.install": ActionSpec("db.install", needs_root=True, privileged=True),
    "db.start": ActionSpec("db.start", needs_root=True, privileged=True),
    "db.harden": ActionSpec("db.harden", needs_root=True, privileged=True),
    "db.create": ActionSpec("db.create", needs_root=True, privileged=True),
    "db.dump": ActionSpec("db.dump", needs_root=True, privileged=True),
    "db.drop": ActionSpec("db.drop", needs_root=True, privileged=True),
    "db.link": ActionSpec("db.link", needs_root=True, privileged=True),
    "ddns.list": ActionSpec("ddns.list", needs_root=False, privileged=False),
    "ddns.save": ActionSpec("ddns.save", needs_root=True, privileged=True),
    "ddns.check": ActionSpec("ddns.check", needs_root=True, privileged=True),
    "ddns.update": ActionSpec("ddns.update", needs_root=True, privileged=True),
    "ddns.enable": ActionSpec("ddns.enable", needs_root=True, privileged=True),
    "ddns.disable": ActionSpec("ddns.disable", needs_root=True, privileged=True),
    "cert.list": ActionSpec("cert.list", needs_root=False, privileged=False),
    "cert.install": ActionSpec("cert.install", needs_root=True, privileged=True),
    "cert.issue": ActionSpec("cert.issue", needs_root=True, privileged=True),
    "cert.renew": ActionSpec("cert.renew", needs_root=True, privileged=True),
    "proxy.save": ActionSpec("proxy.save", needs_root=True, privileged=True),
    "apps.list": ActionSpec("apps.list", needs_root=False, privileged=False),
    "apps.install_wordpress": ActionSpec("apps.install_wordpress", needs_root=True, privileged=True),
    "apps.install_h5ai": ActionSpec("apps.install_h5ai", needs_root=True, privileged=True),
    "containers.list": ActionSpec("containers.list", needs_root=True, privileged=True),
    "containers.install": ActionSpec("containers.install", needs_root=True, privileged=True),
    "containers.set_mode": ActionSpec("containers.set_mode", needs_root=True, privileged=True),
    "containers.search": ActionSpec("containers.search", needs_root=False, privileged=False),
    "containers.pull": ActionSpec("containers.pull", needs_root=True, privileged=True),
    "containers.create": ActionSpec("containers.create", needs_root=True, privileged=True),
    "containers.action": ActionSpec("containers.action", needs_root=True, privileged=True),
    "containers.logs": ActionSpec("containers.logs", needs_root=True, privileged=True),
    "containers.remove_image": ActionSpec("containers.remove_image", needs_root=True, privileged=True),
    "ftp.list": ActionSpec("ftp.list", needs_root=False, privileged=False),
    "ftp.install": ActionSpec("ftp.install", needs_root=True, privileged=True),
    "ftp.configure": ActionSpec("ftp.configure", needs_root=True, privileged=True),
    "ftp.account.create": ActionSpec("ftp.account.create", needs_root=True, privileged=True),
    "sftp.account.create": ActionSpec("sftp.account.create", needs_root=True, privileged=True),
    "ftp.account.password": ActionSpec("ftp.account.password", needs_root=True, privileged=True),
    "ftp.account.remove": ActionSpec("ftp.account.remove", needs_root=True, privileged=True),
    "mail.list": ActionSpec("mail.list", needs_root=False, privileged=False),
    "mail.diagnose": ActionSpec("mail.diagnose", needs_root=True, privileged=True),
    "mail.install": ActionSpec("mail.install", needs_root=True, privileged=True),
    "mail.configure": ActionSpec("mail.configure", needs_root=True, privileged=True),
    "mail.account.create": ActionSpec("mail.account.create", needs_root=True, privileged=True),
    "mail.account.password": ActionSpec("mail.account.password", needs_root=True, privileged=True),
    "mail.account.remove": ActionSpec("mail.account.remove", needs_root=True, privileged=True),
    "mail.dkim.generate": ActionSpec("mail.dkim.generate", needs_root=True, privileged=True),
    "mail.dns.verify": ActionSpec("mail.dns.verify", needs_root=True, privileged=True),
}
