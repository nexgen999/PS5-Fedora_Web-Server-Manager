import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.containers import (
    ContainerValidationError,
    DEFAULT_MODE,
    DEFAULT_RESTART,
    ROOTFUL_WARNING,
    RUNNING_MEMORY_MB,
    STOPPED_MEMORY_MB,
    build_run_argv,
    collect_containers,
    demo_containers,
    estimate_container_memory,
    image_in_use,
    image_ref_matches,
    memory_summary,
    normalize_container,
    normalize_env,
    normalize_ports,
    normalize_volumes,
    parse_containers,
    parse_images,
    parse_pull_progress,
    parse_search_results,
    preview_command,
    proxy_prefill,
    render_command,
    validate_container_name,
    validate_image,
    validate_mode,
    validate_search_term,
)
from hostdeck.engine.demo import DEMO_WARNING, demo_journal_entries  # noqa: F401
from hostdeck.engine.runner import Result
from hostdeck.helper import container_actions
from hostdeck.helper.server import ActionError, CommandResult, execute

PODMAN = "/usr/bin/podman"
DNF = "/usr/bin/dnf"
RUNUSER = "/usr/bin/runuser"

WHICH = {
    "podman": PODMAN,
    "dnf": DNF,
    "runuser": RUNUSER,
}

RAW_CONTAINERS = [
    {
        "Id": "a" * 64,
        "Names": ["site-nginx"],
        "Image": "docker.io/library/nginx:latest",
        "ImageID": "sha256:" + "1" * 64,
        "State": "running",
        "Status": "Up 2 hours",
        "Ports": [{"host_ip": "0.0.0.0", "host_port": 8080, "container_port": 80, "protocol": "tcp", "range": 1}],
        "Created": "2 hours ago",
        "CreatedAt": "2026-12-24T01:15:00+01:00",
        "Size": "1.2kB",
    },
    {
        "Id": "b" * 64,
        "Names": ["cache-redis"],
        "Image": "docker.io/library/redis:7",
        "ImageID": "sha256:" + "2" * 64,
        "State": "exited",
        "Status": "Exited (0) 3 hours ago",
        "Ports": [],
        "Created": "3 hours ago",
        "Size": "0B",
    },
]

RAW_IMAGES = [
    {
        "Id": "sha256:" + "1" * 64,
        "RepoTags": ["docker.io/library/nginx:latest"],
        "Created": 1766200000,
        "Size": 196293427,
        "Digest": "sha256:aaaa",
    },
    {
        "Id": "sha256:" + "2" * 64,
        "RepoTags": ["docker.io/library/redis:7"],
        "Created": 1766100000,
        "Size": 149422080,
        "Digest": "sha256:bbbb",
    },
]


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler=None) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []
        self.handler = handler

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        self.inputs.append(input_text)
        if self.handler is not None:
            answer = self.handler(list(argv), input_text)
            if answer is not None:
                return answer
        return res()

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]


def make_handler(state: dict):
    def handler(argv, input_text):
        if not argv:
            return None
        if argv[0] == DNF:
            state.setdefault("dnf_calls", []).append(list(argv))
            if state.get("dnf_fail"):
                return res(1, "", "paquet introuvable\n")
            return res(0)
        if argv[0] != "podman":
            return None
        args = argv[1:]
        if args == ["--version"]:
            return res(0, "podman version 5.5.2\n")
        if args[:1] == ["ps"]:
            if state.get("ps_fail"):
                return res(125, "", "erreur ps\n")
            return res(0, json.dumps(state.setdefault("containers", [])))
        if args[:1] == ["images"]:
            if state.get("images_fail"):
                return res(125, "", "erreur images\n")
            return res(0, json.dumps(state.setdefault("images", [])))
        if args[:1] == ["search"]:
            if state.get("search_fail"):
                return res(125, "", "registre injoignable\n")
            return res(
                0,
                json.dumps(
                    [
                        {"Name": "docker.io/library/nginx", "Description": "Official build", "Official": True, "StarCount": 100},
                        {"Name": "docker.io/library/redis", "Description": "Cache", "Official": True, "StarCount": 80},
                    ]
                ),
            )
        if args[:1] == ["pull"]:
            image = args[-1] if len(args) > 1 else ""
            if state.get("pull_fail"):
                return res(125, "", "Error: manifest unknown\n")
            digest = hashlib.sha256(image.encode()).hexdigest()
            images = state.setdefault("images", [])
            if not any(item["Id"] == "sha256:" + digest for item in images):
                images.append({"Id": "sha256:" + digest, "RepoTags": [image], "Created": 1766200000, "Size": 1000})
            return res(0, f"Trying to pull {image}...\nCopying blob abc123\nCopying config def456\nWriting manifest to image destination\n")
        if args[:1] == ["run"]:
            if state.get("run_fail"):
                return res(125, "", "Erreur de création\n")
            name = ""
            ports = []
            env = []
            volumes = []
            index = 1
            while index < len(args) - 1:
                token = args[index]
                if token == "--name":
                    name = args[index + 1]
                    index += 2
                elif token == "-p":
                    host, container = args[index + 1].split(":")
                    ports.append({"host_port": int(host), "container_port": int(container), "protocol": "tcp"})
                    index += 2
                elif token == "-e":
                    env.append(args[index + 1])
                    index += 2
                elif token == "-v":
                    volumes.append(args[index + 1])
                    index += 2
                else:
                    index += 1
            image = args[-1]
            containers = state.setdefault("containers", [])
            if any(item["Names"] == [name] for item in containers):
                return res(125, "", "name already in use\n")
            if state.get("create_silent_fail"):
                return res(0)
            containers.append(
                {
                    "Id": hashlib.sha256(name.encode()).hexdigest(),
                    "Names": [name],
                    "Image": image,
                    "ImageID": "sha256:" + hashlib.sha256(image.encode()).hexdigest(),
                    "State": "running",
                    "Status": "Up",
                    "Ports": ports,
                    "Created": "now",
                    "CreatedAt": "2026-12-24T03:00:00+01:00",
                    "Size": "0B",
                }
            )
            state["created_env"] = env
            state["created_volumes"] = volumes
            return res(0, hashlib.sha256(name.encode()).hexdigest() + "\n")
        if args[:1] == ["rm"]:
            name = args[-1]
            containers = state.setdefault("containers", [])
            before = len(containers)
            state["containers"] = [item for item in containers if item["Names"] != [name]]
            return res(0 if len(state["containers"]) != before else 1)
        if args[:1] in (["start"], ["stop"], ["restart"]):
            verb, name = args[0], args[-1]
            for item in state.setdefault("containers", []):
                if item["Names"] == [name]:
                    if not state.get("verify_fail"):
                        item["State"] = "exited" if verb == "stop" else "running"
                        item["Status"] = "Exited (0)" if verb == "stop" else "Up"
                    return res(0, name + "\n")
            return res(125, "", "no such container\n")
        if args[:2] == ["container", "exists"]:
            name = args[2]
            exists = any(item["Names"] == [name] for item in state.setdefault("containers", []))
            return res(0 if exists else 1)
        if args[:2] == ["container", "inspect"]:
            name = args[-1]
            for item in state.setdefault("containers", []):
                if item["Names"] == [name]:
                    return res(0, item["State"] + "\n")
            return res(125, "", "no such container\n")
        if args[:1] == ["logs"]:
            name = args[-1]
            state.setdefault("log_calls", []).append(list(args))
            return res(0, f"ligne 1 de {name}\nligne 2 de {name}\n", "avertissement stderr\n")
        if args[:1] == ["rmi"]:
            image = args[-1]
            images = state.setdefault("images", [])
            before = len(images)
            state["images"] = [item for item in images if image not in item.get("RepoTags", [])]
            return res(0 if len(state["images"]) != before else 1)
        return None

    return handler


class ContainersCommon(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.addCleanup(self._cleanup, base)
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
        self.root = base / "root"
        (self.root / "proc").mkdir(parents=True)
        (self.root / "proc/meminfo").write_text("MemTotal:       14336 kB\nMemAvailable:    8192 kB\n", encoding="utf-8")
        (self.root / "etc/hostdeck").mkdir(parents=True)
        (self.root / "srv").mkdir(parents=True)

    @staticmethod
    def _cleanup(base: Path) -> None:
        shutil.rmtree(base, ignore_errors=True)

    def make_run(self, **state_init):
        state = {
            "containers": json.loads(json.dumps(RAW_CONTAINERS)),
            "images": json.loads(json.dumps(RAW_IMAGES)),
        }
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

    def create_params(self, **overrides):
        params = {
            "image": "docker.io/library/nginx:latest",
            "name": "mon-site",
            "ports": "9090:80",
            "env": "APP_ENV=production\nDB_PASSWORD=topsecret",
            "volumes": "/srv/data/mon-site:/data:ro\n/var/lib/hostdeck/uploads:/uploads",
            "restart": DEFAULT_RESTART,
        }
        params.update(overrides)
        return params

    def journal_entries(self) -> list[dict]:
        path = self.paths.journal_system
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class ContainersEngineTest(unittest.TestCase):
    def test_name_validation(self):
        self.assertEqual(validate_container_name(" mon-site.1 "), "mon-site.1")
        for bad in ("", "-x", "a b", "a/b", "x" * 64, None):
            with self.assertRaises(ContainerValidationError):
                validate_container_name(bad)

    def test_image_validation(self):
        for good in ("nginx", "nginx:latest", "docker.io/library/nginx:1.27", "ghcr.io/owner/app:v1", "registry.local:5000/app"):
            self.assertEqual(validate_image(good), good)
        for bad in ("", "NGINX", "a b", "../x", "nginx:", "nginx//x", "/nginx", "a" * 301, None):
            with self.assertRaises(ContainerValidationError):
                validate_image(bad)

    def test_mode_validation(self):
        self.assertEqual(validate_mode(None), DEFAULT_MODE)
        self.assertEqual(validate_mode("rootful"), "rootful")
        with self.assertRaises(ContainerValidationError):
            validate_mode("docker")

    def test_search_term(self):
        self.assertEqual(validate_search_term(" Nginx "), "nginx")
        for bad in ("", "a b", "../x", "x" * 101, None):
            with self.assertRaises(ContainerValidationError):
                validate_search_term(bad)

    def test_ports_validation(self):
        self.assertEqual(normalize_ports("8080:80, 8443:443"), [{"host": 8080, "container": 80}, {"host": 8443, "container": 443}])
        self.assertEqual(normalize_ports(""), [])
        for bad in ("8080", "abc:80", "0:80", "80:70000", "8080:80,8080:81", "1:2:3"):
            with self.assertRaises(ContainerValidationError):
                normalize_ports(bad)

    def test_env_validation(self):
        self.assertEqual(
            normalize_env("A=1\nB=deux=2"),
            [{"key": "A", "value": "1"}, {"key": "B", "value": "deux=2"}],
        )
        for bad in ("PAS_DE_EQUAL", "1KEY=x", "A=1\nA=2", "A=" + "x" * 4097, "A=x\nB"):
            with self.assertRaises(ContainerValidationError):
                normalize_env(bad)

    def test_volumes_validation(self):
        vols = normalize_volumes("/srv/data:/data:ro\n/var/lib/hostdeck/up:/up")
        self.assertEqual(vols[0], {"host": "/srv/data", "container": "/data", "mode": "ro"})
        self.assertEqual(vols[1], {"host": "/var/lib/hostdeck/up", "container": "/up", "mode": ""})
        for bad in ("/etc/passwd:/etc/passwd", "/srv/../etc:/data", "/srv/data:/data:z", "rel:/data", "/srv:/data", "/srv/data:/"):
            with self.assertRaises(ContainerValidationError):
                normalize_volumes(bad)

    def test_normalize_and_argv(self):
        clean = normalize_container(
            {"image": "nginx:latest", "name": "web", "ports": "8080:80", "env": "A=1\nAPI_TOKEN=secret", "volumes": "/srv/web:/usr/share/nginx/html:ro"}
        )
        self.assertEqual(clean["restart"], "unless-stopped")
        argv = build_run_argv(clean)
        self.assertEqual(argv[:6], ["podman", "run", "-d", "--name", "web", "--restart=unless-stopped"])
        self.assertIn("8080:80", argv)
        self.assertIn("A=1", argv)
        self.assertIn("API_TOKEN=secret", argv)
        self.assertIn("/srv/web:/usr/share/nginx/html:ro", argv)
        self.assertEqual(argv[-1], "nginx:latest")
        masked = build_run_argv(clean, mask_secrets=True)
        self.assertIn("A=1", masked)
        self.assertIn("API_TOKEN=***", masked)
        self.assertNotIn("API_TOKEN=secret", masked)
        self.assertNotIn("secret", render_command(masked))
        preview = preview_command({"image": "nginx:latest", "name": "web", "env": "API_TOKEN=secret"})
        self.assertIn("API_TOKEN=***", preview)
        self.assertNotIn("secret", preview)
        with self.assertRaises(ContainerValidationError):
            normalize_container({"image": "nginx", "name": "web", "restart": "always"})

    def test_image_ref_matches_and_in_use(self):
        self.assertTrue(image_ref_matches("nginx", "docker.io/library/nginx:latest"))
        self.assertTrue(image_ref_matches("nginx:latest", "nginx"))
        self.assertFalse(image_ref_matches("nginx:1.27", "nginx:latest"))
        image = {"id": "sha256:" + "1" * 64, "name": "nginx:latest", "repo_tags": ["docker.io/library/nginx:latest"]}
        containers = parse_containers(json.dumps(RAW_CONTAINERS))
        self.assertTrue(image_in_use(image, containers))
        other = {"id": "sha256:" + "9" * 64, "name": "alpine:latest", "repo_tags": ["alpine:latest"]}
        self.assertFalse(image_in_use(other, containers))
        by_id = {"id": "sha256:" + "2" * 64, "name": "redis:7", "repo_tags": ["redis:7"]}
        self.assertTrue(image_in_use(by_id, containers))

    def test_proxy_prefill(self):
        new_container = {"name": "mon_site.1", "ports": [{"host_port": 9090, "container_port": 80}]}
        prefill = proxy_prefill(new_container)
        self.assertEqual(prefill, {"path": "/mon_site.1", "target": "http://127.0.0.1:9090", "websocket": True})
        self.assertIsNone(proxy_prefill({"name": "sans-port", "ports": []}))

    def test_parse_containers(self):
        items = parse_containers(json.dumps(RAW_CONTAINERS))
        self.assertEqual([item["name"] for item in items], ["cache-redis", "site-nginx"])
        nginx = items[1]
        self.assertEqual(nginx["state"], "running")
        self.assertEqual(nginx["ports"], [{"host_port": 8080, "container_port": 80, "protocol": "tcp"}])
        self.assertEqual(nginx["memory_mb"], RUNNING_MEMORY_MB)
        self.assertEqual(items[0]["memory_mb"], STOPPED_MEMORY_MB)
        self.assertEqual(parse_containers("pas du json"), [])
        string_ports = parse_containers(json.dumps([{"Id": "x", "Names": ["web"], "Ports": "0.0.0.0:8080->80/tcp", "State": "exited"}]))
        self.assertEqual(string_ports[0]["ports"][0]["host_port"], 8080)

    def test_parse_images(self):
        items = parse_images(json.dumps(RAW_IMAGES))
        self.assertEqual([item["name"] for item in items], ["docker.io/library/nginx:latest", "docker.io/library/redis:7"])
        self.assertEqual(items[0]["repository"], "docker.io/library/nginx")
        self.assertEqual(items[0]["tag"], "latest")
        self.assertEqual(items[0]["size"], "187.2 Mo")
        repo_only = parse_images(json.dumps([{"Id": "sha256:abc", "Names": ["alpine:3.20"], "Size": 0}]))
        self.assertEqual(repo_only[0]["name"], "alpine:3.20")
        self.assertEqual(repo_only[0]["tag"], "3.20")
        self.assertEqual(parse_images(""), [])

    def test_parse_search_and_progress(self):
        results = parse_search_results(json.dumps([{"Name": "docker.io/library/nginx", "Description": "web", "Official": True, "StarCount": 3}]))
        self.assertEqual(results[0]["name"], "docker.io/library/nginx")
        self.assertTrue(results[0]["official"])
        fallback = parse_search_results("nginx official web server\nredis cache")
        self.assertEqual([item["name"] for item in fallback], ["nginx", "redis"])
        steps = parse_pull_progress("Trying to pull nginx...\nCopying blob abc\nCopying config def\nWriting manifest\n")
        self.assertEqual(len(steps), 4)
        self.assertIn("Writing manifest", steps[-1])

    def test_memory_summary(self):
        containers = [{"state": "running", "memory_mb": 256}, {"state": "exited", "memory_mb": 64}]
        self.assertEqual(estimate_container_memory(containers[0]), 256)
        ok = memory_summary(containers, 8192 * 1024, 14336 * 1024)
        self.assertEqual(ok["total_mb"], 320)
        self.assertEqual(ok["available_mb"], 8192)
        self.assertFalse(ok["exceeds"])
        over = memory_summary([{"memory_mb": 9000}, {"memory_mb": 100}], 8192 * 1024)
        self.assertTrue(over["exceeds"])
        self.assertFalse(memory_summary([{"memory_mb": 10}], None, None)["exceeds"])

    def test_collect_and_demo(self):
        class FakeRunner:
            def __init__(self, ok=True):
                self.ok = ok
                self.calls = []

            def call(self, action, params=None, **kwargs):
                self.calls.append((action, params))
                if action == "containers.list":
                    if not self.ok:
                        return Result(False, code="x", message="erreur")
                    return Result(
                        True,
                        {
                            "installed": True,
                            "version": "podman version 5.5.2",
                            "mode": "rootless",
                            "containers": [{"name": "web", "state": "running", "memory_mb": 9000}],
                            "images": [],
                            "mem_total_kb": 14336 * 1024,
                            "mem_available_kb": 8192 * 1024,
                            "warnings": [],
                        },
                    )
                if action == "sites.list":
                    return Result(True, {"sites": [{"name": "blog", "domains": ["blog.example.org"]}]})
                return Result(False, code="x", message="?")

        data = collect_containers(Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"}), FakeRunner())
        self.assertTrue(data["installed"])
        self.assertTrue(data["memory"]["exceeds"])
        self.assertEqual(data["sites"][0]["name"], "blog")
        self.assertEqual(data["warnings"], [])
        failed = collect_containers(Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"}), FakeRunner(ok=False))
        self.assertIn("containers_list_failed", failed["warnings"])
        self.assertFalse(failed["installed"])
        demo = demo_containers()
        self.assertIn(DEMO_WARNING, demo["warnings"])
        self.assertEqual(len(demo["containers"]), 2)
        self.assertEqual(len(demo["images"]), 2)
        self.assertFalse(demo["memory"]["exceeds"])
        self.assertEqual(demo["sites"][0]["name"], "blog")


class ContainersActionsTest(ContainersCommon):
    def test_list_rootless(self):
        run, _state = self.make_run()
        data = self.run_action("containers.list", {}, run)
        self.assertTrue(data["installed"])
        self.assertEqual(data["version"], "podman version 5.5.2")
        self.assertEqual(data["mode"], "rootless")
        self.assertEqual(len(data["containers"]), 2)
        self.assertEqual(len(data["images"]), 2)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["mem_available_kb"], 8192)
        self.assertEqual(run.count(["podman", "--version"]), 1)

    def test_list_podman_missing(self):
        run, _state = self.make_run()
        data = self.run_action("containers.list", {}, run, which={})
        self.assertFalse(data["installed"])
        self.assertEqual(data["containers"], [])
        self.assertEqual(data["mode"], "rootless")

    def test_list_warnings(self):
        run, _state = self.make_run(ps_fail=True, images_fail=True)
        data = self.run_action("containers.list", {}, run)
        self.assertIn("containers_ps_failed", data["warnings"])
        self.assertIn("containers_images_failed", data["warnings"])

    def test_root_required(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(), run, is_root=False)
        self.assertEqual(ctx.exception.code, "root_required")

    def test_install_success_with_optional_docker(self):
        run, state = self.make_run()
        data = self.run_action("containers.install", {"podman_docker": True}, run)
        self.assertIn("podman-docker", data["packages"])
        self.assertIn("slirp4netns", data["packages"])
        self.assertIn("fuse-overlayfs", data["packages"])
        self.assertEqual(data["version"], "podman version 5.5.2")
        self.assertEqual(run.count([DNF, "install", "-y"]), 1)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.install")
        self.assertTrue(entries[-1]["ok"])
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())

    def test_install_without_docker(self):
        run, _state = self.make_run()
        data = self.run_action("containers.install", {}, run)
        self.assertNotIn("podman-docker", data["packages"])
        self.assertEqual(len(data["packages"]), 3)

    def test_install_failure(self):
        run, _state = self.make_run(dnf_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.install", {}, run)
        self.assertEqual(ctx.exception.code, "install_failed")
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])

    def test_set_mode_rootful_and_back(self):
        run, _state = self.make_run()
        data = self.run_action("containers.set_mode", {"mode": "rootful"}, run)
        self.assertTrue(data["changed"])
        self.assertEqual(data["mode"], "rootful")
        self.assertEqual(data["warning"], ROOTFUL_WARNING)
        config = json.loads((self.paths.etc / "containers/config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["hostdeck_containers"], "hostdeck-containers")
        self.assertEqual(config["mode"], "rootful")
        listing = self.run_action("containers.list", {}, run)
        self.assertEqual(listing["mode"], "rootful")
        same = self.run_action("containers.set_mode", {"mode": "rootful"}, run)
        self.assertFalse(same["changed"])
        back = self.run_action("containers.set_mode", {"mode": "rootless"}, run)
        self.assertTrue(back["changed"])
        self.assertEqual(back["warning"], "")
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.set_mode")
        self.assertTrue((self.paths.backups_dir / back["backup"] / "manifest.json").is_file())

    def test_set_mode_invalid(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.set_mode", {"mode": "docker"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_podman_prefix(self):
        from types import SimpleNamespace

        def lookup_ok(name):
            if name == "alice":
                return SimpleNamespace(pw_uid=1000)
            raise KeyError(name)

        self.assertEqual(
            container_actions.podman_prefix(mode="rootless", euid=0, root_user="alice", which=WHICH.get, lookup=lookup_ok),
            [RUNUSER, "-u", "alice", "--"],
        )
        self.assertEqual(container_actions.podman_prefix(mode="rootful", euid=0, root_user="alice", which=WHICH.get, lookup=lookup_ok), [])
        self.assertEqual(container_actions.podman_prefix(mode="rootless", euid=1000, root_user="alice", which=WHICH.get, lookup=lookup_ok), [])
        self.assertEqual(container_actions.podman_prefix(mode="rootless", euid=0, root_user="root", which=WHICH.get, lookup=lookup_ok), [])
        self.assertEqual(container_actions.podman_prefix(mode="rootless", euid=0, root_user="inconnu", which=WHICH.get, lookup=lookup_ok), [])
        self.assertEqual(container_actions.podman_prefix(mode="rootless", euid=0, root_user="alice", which=lambda _n: None, lookup=lookup_ok), [])

    def test_search(self):
        run, _state = self.make_run()
        data = self.run_action("containers.search", {"term": "nginx"}, run, is_root=False)
        self.assertEqual(data["term"], "nginx")
        self.assertEqual([item["name"] for item in data["results"]], ["docker.io/library/nginx", "docker.io/library/redis"])
        call = run.find(["podman", "search"])[0]
        self.assertEqual(call[:5], ["podman", "search", "--limit", "20", "--format"])
        self.assertEqual(call[-1], "nginx")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.search", {"term": "a b"}, run, is_root=False)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_search_failure(self):
        run, _state = self.make_run(search_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.search", {"term": "nginx"}, run, is_root=False)
        self.assertEqual(ctx.exception.code, "command_failed")

    def test_pull_success_with_progress(self):
        run, state = self.make_run()
        data = self.run_action("containers.pull", {"image": "alpine:3.20"}, run)
        self.assertEqual(data["image"], "alpine:3.20")
        self.assertGreaterEqual(data["steps"], 4)
        self.assertTrue(any("Writing manifest" in step for step in data["progress"]))
        self.assertTrue(any(item["RepoTags"] == ["alpine:3.20"] for item in state["images"]))
        call = run.find(["podman", "pull"])[0]
        self.assertEqual(call, ["podman", "pull", "alpine:3.20"])
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.pull")
        self.assertTrue(entries[-1]["ok"])

    def test_pull_failure(self):
        run, _state = self.make_run(pull_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.pull", {"image": "inconnue:latest"}, run)
        self.assertEqual(ctx.exception.code, "pull_failed")
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])
        self.assertIn("inconnue:latest", entries[-1]["command"])

    def test_create_success(self):
        run, state = self.make_run()
        params = self.create_params()
        data = self.run_action("containers.create", params, run)
        self.assertEqual(data["name"], "mon-site")
        self.assertEqual(data["image"], "docker.io/library/nginx:latest")
        self.assertIn("--restart=unless-stopped", data["command"])
        self.assertIn("9090:80", data["command"])
        self.assertIn("DB_PASSWORD=***", data["command"])
        self.assertNotIn("topsecret", data["command"])
        self.assertIn("--restart=unless-stopped", run.find(["podman", "run"])[0])
        self.assertIn("DB_PASSWORD=topsecret", state["created_env"])
        self.assertIn("/srv/data/mon-site:/data:ro", state["created_volumes"])
        self.assertTrue(any(item["Names"] == ["mon-site"] for item in state["containers"]))
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.create")
        self.assertTrue(entries[-1]["ok"])
        self.assertNotIn("topsecret", json.dumps(entries))
        self.assertEqual(entries[-1]["params"]["env_keys"], ["APP_ENV", "DB_PASSWORD"])

    def test_create_invalid_params(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(volumes="/etc:/etc"), run)
        self.assertEqual(ctx.exception.code, "invalid_params")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(ports="80"), run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_create_existing_name_refused(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(name="site-nginx"), run)
        self.assertEqual(ctx.exception.code, "container_exists")
        self.assertEqual(run.count(["podman", "run"]), 0)

    def test_create_failure_and_rollback(self):
        run, _state = self.make_run(run_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(), run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertGreaterEqual(run.count(["podman", "rm", "-f", "mon-site"]), 1)
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])

    def test_create_verify_failure_rolls_back(self):
        run, state = self.make_run(create_silent_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.create", self.create_params(), run)
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertEqual(state["containers"], RAW_CONTAINERS)
        self.assertEqual(run.count(["podman", "rm", "-f", "mon-site"]), 1)

    def test_action_start_stop_restart_remove(self):
        run, state = self.make_run()
        started = self.run_action("containers.action", {"name": "cache-redis", "verb": "start"}, run)
        self.assertEqual(started["state"], "running")
        self.assertEqual(run.find(["podman", "start"])[0], ["podman", "start", "cache-redis"])
        stopped = self.run_action("containers.action", {"name": "site-nginx", "verb": "stop"}, run)
        self.assertEqual(stopped["state"], "exited")
        restarted = self.run_action("containers.action", {"name": "site-nginx", "verb": "restart"}, run)
        self.assertEqual(restarted["state"], "running")
        removed = self.run_action("containers.action", {"name": "cache-redis", "verb": "remove"}, run)
        self.assertEqual(removed["state"], "")
        self.assertTrue((self.paths.backups_dir / removed["backup"] / "manifest.json").is_file())
        self.assertFalse(any(item["Names"] == ["cache-redis"] for item in state["containers"]))
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.action")
        self.assertEqual(entries[-1]["params"]["verb"], "remove")
        self.assertTrue(entries[-1]["ok"])

    def test_action_unknown_and_invalid(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.action", {"name": "absent", "verb": "start"}, run)
        self.assertEqual(ctx.exception.code, "unknown_container")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.action", {"name": "site-nginx", "verb": "kill"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_action_stop_verify_failure_restarts(self):
        run, _state = self.make_run(verify_fail=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.action", {"name": "site-nginx", "verb": "stop"}, run)
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertEqual(run.find(["podman", "start"])[-1], ["podman", "start", "site-nginx"])
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])

    def test_logs(self):
        run, _state = self.make_run()
        data = self.run_action("containers.logs", {"name": "site-nginx"}, run)
        self.assertEqual(data["tail"], 200)
        self.assertIn("ligne 1 de site-nginx", data["output"])
        self.assertIn("avertissement stderr", data["output"])
        call = run.find(["podman", "logs"])[0]
        self.assertEqual(call, ["podman", "logs", "--tail", "200", "site-nginx"])
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.logs")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.logs", {"name": "site-nginx", "tail": 5000}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_remove_image_refused_when_in_use(self):
        run, state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.remove_image", {"image": "docker.io/library/nginx:latest"}, run)
        self.assertEqual(ctx.exception.code, "image_in_use")
        self.assertEqual(run.count(["podman", "rmi"]), 0)
        self.assertIn("site-nginx", ctx.exception.message)
        self.assertEqual(len(state["images"]), 2)
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])

    def test_remove_image_success(self):
        extra = {"Id": "sha256:" + "3" * 64, "RepoTags": ["alpine:3.20"], "Created": 1766000000, "Size": 3000000}
        run, state = self.make_run(images=json.loads(json.dumps(RAW_IMAGES)) + [extra])
        data = self.run_action("containers.remove_image", {"image": "alpine:3.20"}, run)
        self.assertTrue(data["removed"])
        self.assertFalse(any("alpine:3.20" in item.get("RepoTags", []) for item in state["images"]))
        self.assertEqual(run.find(["podman", "rmi"])[0], ["podman", "rmi", "alpine:3.20"])
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "containers.remove_image")
        self.assertTrue(entries[-1]["ok"])

    def test_remove_image_unknown(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.remove_image", {"image": "alpine:latest"}, run)
        self.assertEqual(ctx.exception.code, "unknown_image")

    def test_podman_unavailable(self):
        run, _state = self.make_run()
        which = {key: value for key, value in WHICH.items() if key != "podman"}
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.pull", {"image": "nginx:latest"}, run, which=which)
        self.assertEqual(ctx.exception.code, "podman_unavailable")

    def test_unknown_action(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("containers.inconnue", {}, run)
        self.assertEqual(ctx.exception.code, "unknown_action")


if __name__ == "__main__":
    unittest.main()
