"""Conteneurs Podman (étape 8).

Ce module ne dépend ni de GTK ni de l'assistant : il valide les paramètres,
construit les listes d'arguments podman (jamais de shell), estime la mémoire,
lit les sorties JSON de podman et prépare les données de la page Conteneurs.
Le même rendu sert à l'aperçu et à l'assistant.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from datetime import datetime, timezone

from hostdeck.engine.sites import (
    SiteValidationError,
    normalize_proxy_location,
)

PACKAGES = ("podman", "slirp4netns", "fuse-overlayfs")
OPTIONAL_PACKAGES = ("podman-docker",)
DEFAULT_RESTART = "unless-stopped"
ALLOWED_RESTART = ("no", "on-failure", "always", "unless-stopped")
MAX_LOGS = 200
MAX_PORTS = 32
MAX_ENV = 50
MAX_VOLUMES = 32
RUNNING_MEMORY_MB = 256
STOPPED_MEMORY_MB = 64
CONTAINER_MODES = ("rootless", "rootful")
DEFAULT_MODE = "rootless"
ROOTFUL_WARNING = (
    "Le mode rootful lance les conteneurs avec les droits de root : "
    "un conteneur compromis peut contrôler toute la machine. "
    "Le mode rootless, sans droits root, est recommandé."
)
HOST_VOLUME_ROOTS = ("/srv/", "/var/lib/hostdeck/")
SEARCH_LIMIT = 20
META_MARKER = "hostdeck-containers"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
IMAGE_RE = re.compile(
    r"^[a-z0-9]+([._-][a-z0-9]+)*(:[0-9]+)?"
    r"(/[a-z0-9]+([._-][a-z0-9]+)*)*"
    r"(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?"
    r"(@sha256:[a-f0-9]{64})?$"
)
SEARCH_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,99}$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
SECRET_KEY_RE = re.compile(r"(PASS|SECRET|TOKEN|KEY|CREDENTIAL|AUTH)", re.IGNORECASE)

CATALOG = (
    {"id": "nginx", "name": "nginx", "description": "Serveur web et proxy inverse"},
    {"id": "wordpress", "name": "wordpress", "description": "Blog et site WordPress"},
    {"id": "mariadb", "name": "mariadb", "description": "Base de données MariaDB"},
    {"id": "postgres", "name": "postgres", "description": "Base de données PostgreSQL"},
    {"id": "redis", "name": "redis", "description": "Cache et file de messages"},
    {"id": "httpd", "name": "httpd", "description": "Serveur web Apache"},
)


class ContainerValidationError(ValueError):
    """Paramètre de conteneur refusé ; le message est lisible par l'utilisateur."""


# -- validation -------------------------------------------------------------


def validate_mode(value: object) -> str:
    if value in (None, ""):
        return DEFAULT_MODE
    if not isinstance(value, str) or value not in CONTAINER_MODES:
        raise ContainerValidationError("Mode Podman invalide : rootless ou rootful.")
    return value


def validate_container_name(value: object) -> str:
    if not isinstance(value, str):
        raise ContainerValidationError("Nom de conteneur invalide.")
    name = value.strip()
    if not name or not NAME_RE.match(name):
        raise ContainerValidationError(
            "Nom de conteneur invalide : lettres, chiffres, « _ », « . » et « - » "
            "(63 caractères au plus, commence par une lettre ou un chiffre)."
        )
    return name


def validate_image(value: object) -> str:
    if not isinstance(value, str):
        raise ContainerValidationError("Nom d'image invalide.")
    image = value.strip()
    if not image or len(image) > 300:
        raise ContainerValidationError("Nom d'image invalide.")
    if ".." in image.split("/") or image.startswith("/") or image.endswith("/") or "//" in image:
        raise ContainerValidationError("Nom d'image invalide : chemin refusé.")
    if not IMAGE_RE.match(image):
        raise ContainerValidationError(
            "Nom d'image invalide : minuscules, chiffres, « . _ - / » et un tag ou une empreinte "
            "(exemple nginx:latest ou docker.io/library/nginx:1.27)."
        )
    return image


def validate_search_term(value: object) -> str:
    if not isinstance(value, str):
        raise ContainerValidationError("Terme de recherche invalide.")
    term = value.strip().lower()
    if not term or not SEARCH_RE.match(term) or ".." in term.split("/"):
        raise ContainerValidationError(
            "Terme de recherche invalide : lettres minuscules, chiffres, « . _ - / » (100 caractères au plus)."
        )
    return term


def _split_lines(value: object) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.replace(",", "\n").splitlines() if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    raise ContainerValidationError("Liste invalide.")


def _port_number(text: str, label: str) -> int:
    if not text.isdigit():
        raise ContainerValidationError(f"{label} invalide : nombre entier de 1 à 65535 attendu.")
    number = int(text)
    if not (1 <= number <= 65535):
        raise ContainerValidationError(f"{label} invalide : nombre entier de 1 à 65535 attendu.")
    return number


def normalize_ports(value: object) -> list[dict]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        parts = [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    elif isinstance(value, (list, tuple)):
        parts = [str(part).strip() for part in value if str(part).strip()]
    else:
        raise ContainerValidationError("Ports invalides.")
    ports: list[dict] = []
    seen_host: set[int] = set()
    for raw in parts:
        if raw.count(":") != 1:
            raise ContainerValidationError(
                f"Port invalide : {raw!r}. Format attendu : port_hôte:port_conteneur (exemple 8080:80)."
            )
        host_text, container_text = raw.split(":", 1)
        host = _port_number(host_text, "Port hôte")
        container = _port_number(container_text, "Port conteneur")
        if host in seen_host:
            raise ContainerValidationError(f"Port hôte en double : {host}.")
        seen_host.add(host)
        ports.append({"host": host, "container": container})
    if len(ports) > MAX_PORTS:
        raise ContainerValidationError(f"Trop de ports (maximum {MAX_PORTS}).")
    return ports


def normalize_env(value: object) -> list[dict]:
    entries = _split_lines(value)
    env: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if "=" not in entry:
            raise ContainerValidationError(
                f"Variable d'environnement invalide : {entry!r}. Format attendu : CLE=valeur."
            )
        key, val = entry.split("=", 1)
        key = key.strip()
        if not ENV_KEY_RE.match(key):
            raise ContainerValidationError(
                f"Nom de variable invalide : {key!r} (lettres, chiffres et « _ », sans commencer par un chiffre)."
            )
        if key in seen:
            raise ContainerValidationError(f"Variable en double : {key}.")
        if len(val) > 4096 or any(ch in val for ch in ("\x00", "\r", "\n")):
            raise ContainerValidationError(f"Valeur invalide pour {key} (4096 caractères au plus, sans saut de ligne).")
        seen.add(key)
        env.append({"key": key, "value": val})
    if len(env) > MAX_ENV:
        raise ContainerValidationError(f"Trop de variables d'environnement (maximum {MAX_ENV}).")
    return env


def _normalize_volume_path(raw: str, label: str, *, host: bool) -> str:
    if not raw.startswith("/") or "\x00" in raw:
        raise ContainerValidationError(f"{label} invalide : chemin absolu attendu.")
    if ".." in raw.split("/"):
        raise ContainerValidationError(f"{label} invalide : « .. » est refusé.")
    if not PATH_RE.match(raw):
        raise ContainerValidationError(
            f"{label} invalide : lettres, chiffres, « . _ - » et « / » seulement."
        )
    path = posixpath.normpath(raw)
    if host:
        if path == "/" or not any(path.startswith(root) for root in HOST_VOLUME_ROOTS):
            raise ContainerValidationError(
                "Chemin hôte invalide : il doit être dans /srv/ ou /var/lib/hostdeck/."
            )
        if path in ("/srv", "/var/lib/hostdeck"):
            raise ContainerValidationError("Chemin hôte trop général.")
    elif path == "/":
        raise ContainerValidationError("Chemin conteneur trop général.")
    if len(path) > 255:
        raise ContainerValidationError(f"{label} trop long.")
    return path


def normalize_volumes(value: object) -> list[dict]:
    entries = _split_lines(value)
    volumes: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        parts = entry.split(":")
        if len(parts) not in (2, 3):
            raise ContainerValidationError(
                f"Volume invalide : {entry!r}. Format attendu : chemin_hôte:chemin_conteneur[:ro]."
            )
        host = _normalize_volume_path(parts[0].strip(), "Chemin hôte", host=True)
        container = _normalize_volume_path(parts[1].strip(), "Chemin conteneur", host=False)
        mode = parts[2].strip().lower() if len(parts) == 3 else ""
        if mode not in ("", "ro", "rw"):
            raise ContainerValidationError("Mode de volume invalide : « ro » ou « rw » seulement.")
        if container in seen:
            raise ContainerValidationError(f"Chemin conteneur en double : {container}.")
        seen.add(container)
        volumes.append({"host": host, "container": container, "mode": mode})
    if len(volumes) > MAX_VOLUMES:
        raise ContainerValidationError(f"Trop de volumes (maximum {MAX_VOLUMES}).")
    return volumes


def normalize_container(params: dict) -> dict:
    """Valide la création d'un conteneur (sans effet de bord)."""
    if not isinstance(params, dict):
        raise ContainerValidationError("Paramètres de conteneur invalides.")
    restart = params.get("restart", DEFAULT_RESTART)
    if restart not in ALLOWED_RESTART:
        raise ContainerValidationError("Politique de redémarrage invalide.")
    if restart != DEFAULT_RESTART:
        raise ContainerValidationError("La politique de redémarrage de HostDeck est unless-stopped.")
    return {
        "image": validate_image(params.get("image")),
        "name": validate_container_name(params.get("name")),
        "ports": normalize_ports(params.get("ports")),
        "env": normalize_env(params.get("env")),
        "volumes": normalize_volumes(params.get("volumes")),
        "restart": DEFAULT_RESTART,
    }


# -- construction des commandes --------------------------------------------


def _env_is_secret(key: str) -> bool:
    return bool(SECRET_KEY_RE.search(key or ""))


def build_run_argv(clean: dict, *, podman: str = "podman", mask_secrets: bool = False) -> list[str]:
    """Liste d'arguments pour ``podman run`` (jamais passée par un shell)."""
    argv = [podman, "run", "-d", "--name", clean["name"], f"--restart={clean['restart']}"]
    for port in clean.get("ports", []):
        argv += ["-p", f"{port['host']}:{port['container']}"]
    for item in clean.get("env", []):
        value = "***" if mask_secrets and _env_is_secret(item["key"]) else item["value"]
        argv += ["-e", f"{item['key']}={value}"]
    for volume in clean.get("volumes", []):
        spec = f"{volume['host']}:{volume['container']}"
        if volume.get("mode"):
            spec += f":{volume['mode']}"
        argv += ["-v", spec]
    argv.append(clean["image"])
    return argv


def render_command(argv: list[str]) -> str:
    """Commande lisible équivalente, pour l'aperçu et le journal."""
    return shlex.join(argv)


def preview_command(params: dict) -> str:
    """Commande équivalente à partir de paramètres bruts (aperçu avant validation)."""
    clean = normalize_container(params)
    return render_command(build_run_argv(clean, mask_secrets=True))


def image_ref_matches(left: str, right: str) -> bool:
    def canon(value: str) -> str:
        text = (value or "").strip()
        if text.startswith("docker.io/library/"):
            text = text[len("docker.io/library/"):]
        if "@" not in text and ":" not in text.split("/")[-1]:
            text += ":latest"
        return text

    return canon(left) == canon(right)


def _strip_sha(value: str) -> str:
    return (value or "").strip().removeprefix("sha256:")


def image_in_use(image: dict, containers: list[dict]) -> bool:
    """Vrai si un conteneur (même arrêté) utilise cette image."""
    image_id = _strip_sha(str(image.get("id") or ""))
    names = [str(image.get("name") or "")]
    names += [str(tag) for tag in image.get("repo_tags", []) if tag]
    for container in containers:
        cid = _strip_sha(str(container.get("image_id") or ""))
        cname = str(container.get("image") or "")
        if any(name and image_ref_matches(name, cname) for name in names):
            return True
        if image_id and cid and (image_id.startswith(cid) or cid.startswith(image_id)):
            return True
    return False


def proxy_prefill(container: dict) -> dict | None:
    """Emplacement proxy prêt à l'emploi vers 127.0.0.1:<port hôte publié>."""
    ports = container.get("ports") or []
    if not ports:
        return None
    host_port = int(ports[0].get("host_port") or 0)
    if not host_port:
        return None
    name = str(container.get("name") or "app")
    path = "/" + re.sub(r"[^A-Za-z0-9._~-]", "-", name).strip("/")
    if path == "/":
        return None
    try:
        return normalize_proxy_location(
            {"path": path, "target": f"http://127.0.0.1:{host_port}", "websocket": True}
        )
    except SiteValidationError:
        return None


# -- lecture des sorties podman --------------------------------------------


def human_size(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return "—"
    size = float(value)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if size < 1024 or unit == "To":
            if unit == "o":
                return f"{int(size)} o"
            return f"{size:.1f} {unit}"
        size /= 1024
    return "—"


def _timestamp(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            return datetime.fromtimestamp(value, timezone.utc).astimezone().isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return ""
    return str(value or "").strip()


def _load_json_list(text: str) -> list:
    try:
        data = json.loads(text or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def _normalize_ports_field(raw: object) -> list[dict]:
    ports: list[dict] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                host = int(item.get("host_port") or item.get("HostPort") or 0)
                container = int(item.get("container_port") or item.get("ContainerPort") or 0)
            except (TypeError, ValueError):
                continue
            if not (1 <= host <= 65535 and 1 <= container <= 65535):
                continue
            protocol = str(item.get("protocol") or "tcp")
            ports.append({"host_port": host, "container_port": container, "protocol": protocol})
    elif isinstance(raw, str):
        for part in raw.split(","):
            piece = part.strip().split("->")
            if len(piece) != 2:
                continue
            try:
                host = int(piece[0].strip().rsplit(":", 1)[-1])
                container = int(piece[1].strip().split("/")[0])
            except ValueError:
                continue
            if 1 <= host <= 65535 and 1 <= container <= 65535:
                ports.append({"host_port": host, "container_port": container, "protocol": "tcp"})
    return ports


def estimate_container_memory(container: dict) -> int:
    known = container.get("memory_mb")
    if isinstance(known, (int, float)) and not isinstance(known, bool) and known > 0:
        return int(known)
    state = str(container.get("state") or "").lower()
    if state in ("running", "paused", "restarting"):
        return RUNNING_MEMORY_MB
    return STOPPED_MEMORY_MB


def parse_containers(text: str) -> list[dict]:
    """Normalise la sortie de ``podman ps -a --size --format json``."""
    items: list[dict] = []
    for raw in _load_json_list(text):
        if not isinstance(raw, dict):
            continue
        names = raw.get("Names")
        if isinstance(names, list):
            name = str(names[0]) if names else ""
        else:
            name = str(names or raw.get("Name") or "")
        name = name.lstrip("/")
        if not name:
            continue
        state = str(raw.get("State") or raw.get("Status") or "").lower()
        ports = _normalize_ports_field(raw.get("Ports"))
        size_raw = raw.get("Size")
        if size_raw in (None, ""):
            size_raw = raw.get("SizeRw")
        container = {
            "id": str(raw.get("Id") or raw.get("ID") or ""),
            "name": name,
            "image": str(raw.get("Image") or ""),
            "image_id": str(raw.get("ImageID") or raw.get("ImageId") or ""),
            "state": state,
            "status": str(raw.get("Status") or state),
            "ports": ports,
            "created": str(raw.get("Created") or ""),
            "created_at": _timestamp(raw.get("CreatedAt")),
            "size": human_size(size_raw),
            "memory_mb": 0,
        }
        container["memory_mb"] = estimate_container_memory(container)
        items.append(container)
    items.sort(key=lambda item: item["name"].lower())
    return items


def parse_images(text: str) -> list[dict]:
    """Normalise la sortie de ``podman images --format json``."""
    items: list[dict] = []
    for raw in _load_json_list(text):
        if not isinstance(raw, dict):
            continue
        repoTags = raw.get("RepoTags") or raw.get("Names") or []
        if isinstance(repoTags, str):
            repoTags = [repoTags]
        tags = [str(tag) for tag in repoTags if tag and str(tag) != "<none>"]
        name = tags[0] if tags else (f"{raw.get('Repository')}:{raw.get('Tag')}" if raw.get("Repository") else "<none>")
        repository = raw.get("Repository") or ""
        tag = raw.get("Tag") or ""
        if not repository and name != "<none>":
            base = name.rsplit("/", 1)[-1]
            if ":" in base:
                repository, tag = name.rsplit(":", 1)
            else:
                repository, tag = name, "latest"
        items.append(
            {
                "id": str(raw.get("Id") or raw.get("ID") or ""),
                "name": name,
                "repo_tags": tags,
                "repository": str(repository),
                "tag": str(tag),
                "digest": str(raw.get("Digest") or ""),
                "size": human_size(raw.get("Size")),
                "size_bytes": int(raw.get("Size") or 0) if str(raw.get("Size") or "0").isdigit() else 0,
                "created": _timestamp(raw.get("Created")),
            }
        )
    items.sort(key=lambda item: item["name"].lower())
    return items


def parse_search_results(text: str) -> list[dict]:
    """Normalise ``podman search --format json`` (ou texte brut en repli)."""
    out: list[dict] = []
    raw = (text or "").strip()
    data = None
    try:
        data = json.loads(raw) if raw else []
    except (TypeError, json.JSONDecodeError):
        data = None
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or item.get("name") or "").strip()
            if not name:
                continue
            out.append(
                {
                    "name": name,
                    "description": str(item.get("Description") or ""),
                    "official": bool(item.get("Official") or item.get("official")),
                    "stars": int(item.get("StarCount") or item.get("stars") or 0),
                }
            )
        return out[:SEARCH_LIMIT]
    if raw:
        for line in raw.splitlines():
            cols = line.split()
            if cols:
                out.append(
                    {
                        "name": cols[0].split("/", 1)[-1] if "/" in cols[0] else cols[0],
                        "description": " ".join(cols[1:])[:200],
                        "official": False,
                        "stars": 0,
                    }
                )
    return out[:SEARCH_LIMIT]


def parse_pull_progress(text: str) -> list[str]:
    """Étapes lisibles extraites de la sortie de ``podman pull``."""
    steps: list[str] = []
    for line in (text or "").splitlines():
        clean = line.strip()
        if not clean:
            continue
        if any(
            marker in clean.lower()
            for marker in ("trying to pull", "copying blob", "copying config", "writing manifest", "completed", "downloading")
        ) or len(steps) == 0:
            steps.append(clean[:200])
    return steps[-50:]


def memory_summary(containers: list[dict], mem_available_kb: int | None, mem_total_kb: int | None = None) -> dict:
    """Somme des estimations mémoire et comparaison à la RAM disponible."""
    total = 0
    for container in containers:
        total += estimate_container_memory(container)
    reference_kb = mem_available_kb or mem_total_kb or 0
    available_mb = int(reference_kb // 1024) if reference_kb else 0
    return {
        "total_mb": total,
        "available_mb": available_mb,
        "exceeds": bool(available_mb and total > available_mb),
    }


# -- lecture pour l'interface ----------------------------------------------


def collect_containers(paths, runner) -> dict:
    """Interroge l'assistant pour la page Conteneurs. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("containers.list", {}, timeout=120)
    if result.ok:
        data = dict(result.data)
        warnings.extend(str(item) for item in data.get("warnings", []) if item)
    else:
        data = {
            "installed": False,
            "version": "",
            "mode": DEFAULT_MODE,
            "containers": [],
            "images": [],
            "mem_total_kb": None,
            "mem_available_kb": None,
        }
        warnings.append("containers_list_failed")
    sites_result = runner.call("sites.list")
    data["sites"] = sites_result.data.get("sites", []) if sites_result.ok else []
    if not sites_result.ok:
        warnings.append("sites_list_failed")
    data["memory"] = memory_summary(
        data.get("containers", []),
        data.get("mem_available_kb"),
        data.get("mem_total_kb"),
    )
    data["warnings"] = warnings
    return data


def demo_containers(paths=None) -> dict:
    """Données d'exemple de la page Conteneurs (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    containers = [
        {
            "id": "a1b2c3d4e5f6a7b8c9d0",
            "name": "site-nginx",
            "image": "docker.io/library/nginx:latest",
            "image_id": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
            "state": "running",
            "status": "Up 2 hours",
            "ports": [{"host_port": 8080, "container_port": 80, "protocol": "tcp"}],
            "created": "2 hours ago",
            "created_at": "2026-12-24T01:15:00+01:00",
            "size": "1.2 kB",
            "memory_mb": RUNNING_MEMORY_MB,
        },
        {
            "id": "b2c3d4e5f6a7b8c9d0e1",
            "name": "cache-redis",
            "image": "docker.io/library/redis:7",
            "image_id": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
            "state": "exited",
            "status": "Exited (0) 3 hours ago",
            "ports": [],
            "created": "3 hours ago",
            "created_at": "2026-12-24T00:20:00+01:00",
            "size": "0 B",
            "memory_mb": STOPPED_MEMORY_MB,
        },
    ]
    images = [
        {
            "id": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
            "name": "docker.io/library/nginx:latest",
            "repo_tags": ["docker.io/library/nginx:latest"],
            "repository": "docker.io/library/nginx",
            "tag": "latest",
            "digest": "sha256:aaaa",
            "size": "187.2 Mo",
            "size_bytes": 196293427,
            "created": "2026-12-20T10:00:00+01:00",
        },
        {
            "id": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
            "name": "docker.io/library/redis:7",
            "repo_tags": ["docker.io/library/redis:7"],
            "repository": "docker.io/library/redis",
            "tag": "7",
            "digest": "sha256:bbbb",
            "size": "142.5 Mo",
            "size_bytes": 149422080,
            "created": "2026-12-19T18:30:00+01:00",
        },
    ]
    mem_total_kb = 14680064
    mem_available_kb = 9646899
    memory = memory_summary(containers, mem_available_kb, mem_total_kb)
    return {
        "installed": True,
        "version": "podman version 5.5.2",
        "mode": DEFAULT_MODE,
        "containers": containers,
        "images": images,
        "mem_total_kb": mem_total_kb,
        "mem_available_kb": mem_available_kb,
        "memory": memory,
        "sites": [
            {
                "name": "blog",
                "domains": ["blog.example.org"],
                "docroot": "/srv/www/hostdeck/blog",
                "server": "apache",
                "php": "8.5",
                "php_pool": "site",
                "redirect_https": True,
                "cert": "selfsigned",
                "enabled": True,
                "proxies": [],
            }
        ],
        "warnings": [DEMO_WARNING],
    }
