#!/usr/bin/env python3
"""Stand-in for docker and curl used by the resilience-check tests.

Not a test. Containers, files and databases live in a temp folder. A program
started by docker exec or docker run lives in its own session and goes on when
its client dies. docker rm -f ends it. A container name can be taken only once.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

DUMP_VOLUME = "/var/lib/postgresql/data/notaire-backup.dump"
DUMP_TMP = "/tmp/notaire-backup.dump"
DEFAULT_IMAGE = "postgres:16.15"
LATE_WORK = 0.25


def _state_dir() -> Path:
    raw = os.environ.get("RESILIENCE_STANDIN_STATE")
    if not raw:
        raise SystemExit("RESILIENCE_STANDIN_STATE is not set")
    return Path(raw)


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.lock_path = root / "lock"
        self.state_path = root / "state.json"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "workers").mkdir(exist_ok=True)
        (self.root / "files").mkdir(exist_ok=True)
        if not self.lock_path.exists():
            self.lock_path.write_text("", encoding="utf-8")

    def locked(self):
        return _Lock(self.lock_path)

    def load(self) -> dict:
        if not self.state_path.is_file():
            return default_state()
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, state: dict) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_path)

    def control(self) -> dict:
        path = self.root / "control.json"
        if not path.is_file():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def log(self, kind: str, argv: list[str], extra: dict | None = None) -> None:
        row = {"t": time.time(), "kind": kind, "argv": argv}
        if extra:
            row.update(extra)
        with (self.root / "calls.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def file_event(self, action: str, path: str) -> None:
        with (self.root / "files.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": time.time(), "action": action, "path": path}) + "\n")


class _Lock:
    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def __enter__(self):
        self.fh = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        self.fh.close()


def default_state() -> dict:
    records = {
        "people": [{"id": 1, "name": "Ada"}, {"id": 2, "name": "Lin"}],
        "deeds": [{"id": 10, "office": "north"}],
        "payments": [{"id": 20, "amount": 40}],
        "audit": [{"id": 30, "event": "open"}],
    }
    app = {
        "flyway_success": 4,
        "records": records,
        "partial": False,
    }
    return {
        "image": DEFAULT_IMAGE,
        "health": "UP",
        "postgres_ready": True,
        "containers": {
            "notary-postgres": {
                "name": "notary-postgres",
                "status": "running",
                "image": DEFAULT_IMAGE,
                "network": "bridge",
                "kind": "postgres",
            },
            "notary-backend": {
                "name": "notary-backend",
                "status": "running",
                "image": "notaire-backend",
                "network": "bridge",
                "kind": "backend",
            },
        },
        "databases": {
            "notaire": app,
            "postgres": {"flyway_success": 0, "records": {}, "partial": False},
            "template0": {"flyway_success": 0, "records": {}, "partial": False},
            "template1": {"flyway_success": 0, "records": {}, "partial": False},
        },
        "files": {},
        "sessions": [],
        "workers": {},
    }


def write_control(root: Path, **values) -> None:
    path = root / "control.json"
    current = {}
    if path.is_file():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            current = {}
    current.update(values)
    path.write_text(json.dumps(current), encoding="utf-8")


def paused_path(root: Path) -> Path:
    return root / "paused"


def wait_paused(root: Path, step: str, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    marker = paused_path(root)
    while time.time() < deadline:
        if marker.is_file() and marker.read_text(encoding="utf-8").strip() == step:
            return
        time.sleep(0.02)
    raise TimeoutError(f"stand-in did not pause at {step}")


def release_pause(root: Path) -> None:
    write_control(root, pause_at="", released=True)
    marker = paused_path(root)
    if marker.exists():
        marker.unlink()


def _maybe_pause(store: Store, step: str) -> None:
    control = store.control()
    if control.get("pause_at") != step:
        return
    paused_path(store.root).write_text(step, encoding="utf-8")
    while True:
        control = store.control()
        if control.get("released") or control.get("abort"):
            break
        time.sleep(0.02)
    marker = paused_path(store.root)
    if marker.exists():
        marker.unlink()


def _fail_here(store: Store, step: str) -> bool:
    return store.control().get("fail_at") == step


def _disk_full(store: Store) -> bool:
    return bool(store.control().get("disk_full"))


def _refuse(store: Store, key: str) -> bool:
    return bool(store.control().get(key))


def _pg_silent(store: Store) -> bool:
    return bool(store.control().get("postgres_silent"))


def _host_file(store: Store, container_path: str) -> Path:
    safe = container_path.strip("/").replace("/", "__")
    return store.root / "files" / safe


def _read_calls(root: Path) -> list[dict]:
    path = root / "calls.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _read_file_events(root: Path) -> list[dict]:
    path = root / "files.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


class Harness:
    """Test-side handle: PATH wrappers, state, and process cleanup."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.store = Store(self.root)
        self.bin = self.root / "bin"
        self.bin.mkdir(exist_ok=True)
        self._write_wrapper("docker", "docker")
        self._write_wrapper("curl", "curl")
        with self.store.locked():
            if not self.store.state_path.is_file():
                self.store.save(default_state())
        self.started: list[int] = []

    def _write_wrapper(self, name: str, role: str) -> None:
        path = self.bin / name
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"os.environ.setdefault('RESILIENCE_STANDIN_STATE', {str(self.root)!r})\n"
            f"sys.argv = [{role!r}] + sys.argv[1:]\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            "import resilience_standin\n"
            f"raise SystemExit(resilience_standin.main_{role}(sys.argv))\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    def env(self, extra: dict | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["RESILIENCE_STANDIN_STATE"] = str(self.root)
        env["TMPDIR"] = str(self.root / "tmpdir")
        Path(env["TMPDIR"]).mkdir(exist_ok=True)
        env["NOTAIRE_POSTGRES_CONTAINER_NAME"] = "notary-postgres"
        env["NOTAIRE_BACKEND_CONTAINER_NAME"] = "notary-backend"
        env["BACKEND_HEALTH_URL"] = "http://127.0.0.1:8080/actuator/health"
        if extra:
            env.update(extra)
        return env

    def control(self, **values) -> None:
        if values.get("pause_at"):
            values = {**values, "released": False}
        write_control(self.root, **values)

    def state(self) -> dict:
        with self.store.locked():
            return self.store.load()

    def calls(self) -> list[dict]:
        return _read_calls(self.root)

    def file_events(self) -> list[dict]:
        return _read_file_events(self.root)

    def databases(self) -> dict:
        return self.state()["databases"]

    def files(self) -> dict:
        return dict(self.state().get("files") or {})

    def containers(self) -> dict:
        return self.state()["containers"]

    def copies(self) -> dict:
        state = self.state()
        files = state.get("files") or {}
        dbs = [
            name
            for name in state["databases"]
            if name not in {"notaire", "postgres", "template0", "template1"}
        ]
        helpers = [
            name
            for name, info in state["containers"].items()
            if name.endswith("-resilience-copy") or name.endswith("-resilience-lock")
        ]
        return {
            "dump_volume": DUMP_VOLUME in files,
            "dump_tmp": DUMP_TMP in files,
            "databases": dbs,
            "helpers": helpers,
            "files": files,
        }

    def plant_dump(self, where: str = "volume") -> None:
        path = DUMP_VOLUME if where == "volume" else DUMP_TMP
        host = _host_file(self.store, path)
        host.write_bytes(b" leftover-dump-from-older-check ")
        with self.store.locked():
            state = self.store.load()
            state.setdefault("files", {})[path] = {"size": host.stat().st_size, "partial": False}
            self.store.save(state)
        self.store.file_event("plant", path)

    def plant_container(self, name: str, status: str) -> None:
        with self.store.locked():
            state = self.store.load()
            state["containers"][name] = {
                "name": name,
                "status": status,
                "image": DEFAULT_IMAGE,
                "network": "none",
                "kind": "helper",
            }
            self.store.save(state)

    def plant_database(self, name: str) -> None:
        with self.store.locked():
            state = self.store.load()
            source = state["databases"]["notaire"]
            state["databases"][name] = {
                "flyway_success": source["flyway_success"],
                "records": json.loads(json.dumps(source["records"])),
                "partial": False,
            }
            self.store.save(state)

    def app_snapshot(self) -> dict:
        db = self.databases()["notaire"]
        return json.loads(json.dumps(db))

    def wait_paused(self, step: str, timeout: float = 8.0) -> None:
        wait_paused(self.root, step, timeout)

    def release(self) -> None:
        release_pause(self.root)

    def stop_workers(self) -> None:
        workers = self.root / "workers"
        if not workers.is_dir():
            return
        for path in workers.iterdir():
            try:
                pid = int(path.read_text(encoding="utf-8").strip())
            except (ValueError, OSError):
                continue
            _kill_group(pid)
            try:
                path.unlink()
            except OSError:
                pass

    def close(self) -> None:
        if self.root.is_dir():
            try:
                self.control(abort=True, pause_at="", released=True)
            except OSError:
                pass
        self.stop_workers()


def _kill_group(pid: int) -> None:
    if pid <= 1:
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
    time.sleep(0.05)
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _record_worker(store: Store, pid: int) -> None:
    (store.root / "workers" / str(pid)).write_text(str(pid), encoding="utf-8")
    with store.locked():
        state = store.load()
        state.setdefault("workers", {})[str(pid)] = pid
        store.save(state)


def _forget_worker(store: Store, pid: int) -> None:
    path = store.root / "workers" / str(pid)
    if path.exists():
        path.unlink()
    with store.locked():
        state = store.load()
        state.get("workers", {}).pop(str(pid), None)
        store.save(state)


def _spawn_worker(store: Store, job: dict) -> subprocess.Popen:
    job_path = store.root / f"job-{os.getpid()}-{time.time_ns()}.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--worker", str(store.root), str(job_path)],
        stdin=job.get("stdin_fd", subprocess.DEVNULL) if job.get("pass_stdin") else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, "RESILIENCE_STANDIN_STATE": str(store.root)},
    )
    _record_worker(store, proc.pid)
    return proc


def _wait_client(proc: subprocess.Popen, store: Store) -> int:
    try:
        out, err = proc.communicate()
    except Exception:
        _forget_worker(store, proc.pid)
        raise
    if out:
        sys.stdout.buffer.write(out)
        sys.stdout.buffer.flush()
    if err:
        sys.stderr.buffer.write(err)
        sys.stderr.buffer.flush()
    _forget_worker(store, proc.pid)
    return proc.returncode if proc.returncode is not None else 1


def _container(state: dict, name: str) -> dict | None:
    return state["containers"].get(name)


def _need_running(state: dict, name: str) -> dict:
    info = _container(state, name)
    if info is None:
        raise CommandError(f"Error: No such container: {name}", 1)
    if info.get("status") != "running":
        raise CommandError(f"Error: Container {name} is not running", 1)
    return info


class CommandError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.message = message
        self.code = code


def _parse_exec(args: list[str]) -> tuple[str, list[str], dict]:
    env = {}
    i = 0
    while i < len(args):
        token = args[i]
        if token in {"-i", "-t", "-d", "-it", "-ti"}:
            i += 1
            continue
        if token in {"-e", "--env"}:
            key, _, value = args[i + 1].partition("=")
            env[key] = value
            i += 2
            continue
        if token.startswith("-e") and token != "-e":
            key, _, value = token[2:].partition("=")
            env[key] = value
            i += 1
            continue
        if token in {"-u", "--user", "-w", "--workdir"}:
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        break
    if i >= len(args):
        raise CommandError("docker exec: missing container", 1)
    return args[i], args[i + 1 :], env


def _parse_run(args: list[str]) -> dict:
    parsed = {
        "rm": False,
        "interactive": False,
        "pull": "",
        "network": "",
        "name": "",
        "user": "",
        "cap_drop": [],
        "security": [],
        "tmpfs": [],
        "volumes": [],
        "publish": [],
        "env": {},
        "image": "",
        "command": [],
    }
    i = 0
    while i < len(args):
        token = args[i]
        if token in {"-i", "--interactive"}:
            parsed["interactive"] = True
            i += 1
            continue
        if token in {"-d", "--detach"}:
            i += 1
            continue
        if token == "--rm":
            parsed["rm"] = True
            i += 1
            continue
        if token == "--pull":
            parsed["pull"] = args[i + 1]
            i += 2
            continue
        if token.startswith("--pull="):
            parsed["pull"] = token.split("=", 1)[1]
            i += 1
            continue
        if token == "--network":
            parsed["network"] = args[i + 1]
            i += 2
            continue
        if token.startswith("--network="):
            parsed["network"] = token.split("=", 1)[1]
            i += 1
            continue
        if token == "--name":
            parsed["name"] = args[i + 1]
            i += 2
            continue
        if token in {"--user", "-u"}:
            parsed["user"] = args[i + 1]
            i += 2
            continue
        if token == "--cap-drop":
            parsed["cap_drop"].append(args[i + 1])
            i += 2
            continue
        if token == "--security-opt":
            parsed["security"].append(args[i + 1])
            i += 2
            continue
        if token == "--tmpfs":
            parsed["tmpfs"].append(args[i + 1])
            i += 2
            continue
        if token in {"-v", "--volume"}:
            parsed["volumes"].append(args[i + 1])
            i += 2
            continue
        if token in {"-p", "--publish"}:
            parsed["publish"].append(args[i + 1])
            i += 2
            continue
        if token in {"-e", "--env"}:
            key, _, value = args[i + 1].partition("=")
            parsed["env"][key] = value
            i += 2
            continue
        if token.startswith("-"):
            if i + 1 < len(args) and not args[i + 1].startswith("-") and token in {
                "--cpus",
                "--memory",
                "--entrypoint",
            }:
                i += 2
            else:
                i += 1
            continue
        parsed["image"] = token
        parsed["command"] = args[i + 1 :]
        break
    return parsed


def _inspect_format(info: dict, fmt: str) -> str:
    mapping = {
        "{{.Image}}": info.get("image", ""),
        "{{.State.Status}}": info.get("status", ""),
        "{{.Name}}": "/" + info.get("name", ""),
        "{{.Config.Image}}": info.get("image", ""),
    }
    return mapping.get(fmt, json.dumps(info))


def main_docker(argv: list[str]) -> int:
    store = Store(_state_dir())
    args = argv[1:]
    store.log("docker", argv)
    if not args:
        sys.stderr.write("docker: missing command\n")
        return 1
    cmd = args[0]
    try:
        if cmd == "inspect":
            return _cmd_inspect(store, args[1:])
        if cmd == "exec":
            return _cmd_exec(store, args[1:])
        if cmd == "restart":
            return _cmd_restart(store, args[1:])
        if cmd == "run":
            return _cmd_run(store, args[1:])
        if cmd == "rm":
            return _cmd_rm(store, args[1:])
        if cmd == "kill":
            return _cmd_kill(store, args[1:])
        if cmd == "ps":
            return _cmd_ps(store, args[1:])
        sys.stderr.write(f"docker: unknown command {cmd}\n")
        return 1
    except CommandError as exc:
        sys.stderr.write(exc.message + "\n")
        return exc.code


def _cmd_inspect(store: Store, args: list[str]) -> int:
    fmt = None
    names = []
    i = 0
    while i < len(args):
        if args[i] in {"-f", "--format"}:
            fmt = args[i + 1]
            i += 2
            continue
        if args[i].startswith("-"):
            i += 1
            continue
        names.append(args[i])
        i += 1
    if not names:
        raise CommandError("docker inspect: missing name", 1)
    with store.locked():
        state = store.load()
        info = _container(state, names[0])
    if info is None:
        raise CommandError(f"Error: No such object: {names[0]}", 1)
    if fmt:
        sys.stdout.write(_inspect_format(info, fmt) + "\n")
    return 0


def _cmd_exec(store: Store, args: list[str]) -> int:
    container, command, env = _parse_exec(args)
    with store.locked():
        state = store.load()
        _need_running(state, container)
    job = {
        "op": "exec",
        "container": container,
        "command": command,
        "env": env,
        "client_pid": os.getpid(),
    }
    proc = _spawn_worker(store, job)
    return _wait_client(proc, store)


def _cmd_restart(store: Store, args: list[str]) -> int:
    names = [a for a in args if not a.startswith("-")]
    if not names:
        raise CommandError("docker restart: missing name", 1)
    name = names[0]
    step = "restart_backend" if "backend" in name else "restart_postgres"
    _maybe_pause(store, step)
    if _fail_here(store, step):
        raise CommandError(f"restart failed for {name}", 1)
    _stop_container_workers(store, name)
    with store.locked():
        state = store.load()
        info = _need_running(state, name)
        info["status"] = "running"
        if info.get("kind") == "backend":
            state["health"] = "UP"
        if info.get("kind") == "postgres":
            state["postgres_ready"] = True
        store.save(state)
    sys.stdout.write(name + "\n")
    return 0


def _cmd_run(store: Store, args: list[str]) -> int:
    parsed = _parse_run(args)
    name = parsed["name"]
    if not name:
        name = f"anon-{os.getpid()}-{time.time_ns()}"
    with store.locked():
        state = store.load()
        if name in state["containers"]:
            raise CommandError(
                f'docker: Conflict. The container name "/{name}" is already in use',
                125,
            )
        state["containers"][name] = {
            "name": name,
            "status": "created",
            "image": parsed["image"] or DEFAULT_IMAGE,
            "network": parsed["network"],
            "kind": "helper",
            "run": parsed,
        }
        store.save(state)
    # Pause while the lock is still being taken, before the script can set HOLDING_LOCK=1.
    if name.endswith("-resilience-lock"):
        _maybe_pause(store, "lock")
    with store.locked():
        state = store.load()
        state["containers"][name]["status"] = "running"
        store.save(state)
    job = {
        "op": "run",
        "container": name,
        "parsed": parsed,
        "client_pid": os.getpid(),
        "pass_stdin": parsed["interactive"],
    }
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--worker", str(store.root),
         str(_write_job(store, job))],
        stdin=sys.stdin if parsed["interactive"] else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, "RESILIENCE_STANDIN_STATE": str(store.root)},
    )
    _record_worker(store, proc.pid)
    code = _wait_client(proc, store)
    if parsed["rm"]:
        _remove_container(store, name, force=True, missing_ok=True)
    return code


def _write_job(store: Store, job: dict) -> Path:
    path = store.root / f"job-{os.getpid()}-{time.time_ns()}.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    return path


def _cmd_rm(store: Store, args: list[str]) -> int:
    force = "-f" in args or "--force" in args
    names = [a for a in args if not a.startswith("-")]
    if not names:
        raise CommandError("docker rm: missing name", 1)
    name = names[0]
    if name.endswith("-resilience-copy") and _refuse(store, "refuse_rm_copy"):
        raise CommandError(f"cannot remove container {name}", 1)
    with store.locked():
        state = store.load()
        info = _container(state, name)
        if info is None:
            raise CommandError(f"Error: No such container: {name}", 1)
        if not force and info.get("status") == "running":
            raise CommandError(
                f"Error response from daemon: You cannot remove a running container {name}. Stop the container before attempting removal or force remove",
                1,
            )
    _stop_container_workers(store, name)
    _remove_container(store, name, force=True, missing_ok=True)
    sys.stdout.write(name + "\n")
    return 0


def _cmd_kill(store: Store, args: list[str]) -> int:
    names = [a for a in args if not a.startswith("-")]
    if not names:
        raise CommandError("docker kill: missing name", 1)
    name = names[0]
    _stop_container_workers(store, name)
    with store.locked():
        state = store.load()
        info = _container(state, name)
        if info is None:
            raise CommandError(f"Error: No such container: {name}", 1)
        info["status"] = "exited"
        if info.get("kind") == "postgres":
            state["postgres_ready"] = False
            state["health"] = "DOWN"
        store.save(state)
    sys.stdout.write(name + "\n")
    return 0


def _cmd_ps(store: Store, args: list[str]) -> int:
    fmt = None
    show_all = False
    i = 0
    while i < len(args):
        token = args[i]
        if token in {"-a", "--all"}:
            show_all = True
            i += 1
            continue
        if token in {"-f", "--format"} and i + 1 < len(args):
            fmt = args[i + 1]
            i += 2
            continue
        if token.startswith("--format="):
            fmt = token.split("=", 1)[1]
            i += 1
            continue
        i += 1
    with store.locked():
        state = store.load()
        rows = [
            (name, info)
            for name, info in state["containers"].items()
            if show_all or info.get("status") == "running"
        ]
    if fmt and "Names" in fmt:
        for name, _info in rows:
            sys.stdout.write(name + "\n")
        return 0
    # Real Docker prints a table. A bare name never appears as a whole line.
    sys.stdout.write("CONTAINER ID   IMAGE     COMMAND   CREATED   STATUS    PORTS     NAMES\n")
    for name, info in rows:
        status = info.get("status", "running")
        shown = "Up" if status == "running" else status
        sys.stdout.write(
            f"standinid     image     \"cmd\"     now       {shown}              {name}\n"
        )
    return 0


def _remove_container(store: Store, name: str, force: bool, missing_ok: bool) -> None:
    with store.locked():
        state = store.load()
        if name not in state["containers"]:
            if missing_ok:
                return
            raise CommandError(f"Error: No such container: {name}", 1)
        del state["containers"][name]
        store.save(state)


def _stop_container_workers(store: Store, name: str) -> None:
    mapping = store.root / "container-workers.json"
    pids = []
    if mapping.is_file():
        try:
            data = json.loads(mapping.read_text(encoding="utf-8"))
            pids = list(data.get(name) or [])
        except json.JSONDecodeError:
            pids = []
    for pid in pids:
        _kill_group(int(pid))
    if mapping.is_file():
        try:
            data = json.loads(mapping.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        data.pop(name, None)
        mapping.write_text(json.dumps(data), encoding="utf-8")


def _bind_worker(store: Store, container: str, pid: int) -> None:
    mapping = store.root / "container-workers.json"
    with store.locked():
        data = {}
        if mapping.is_file():
            try:
                data = json.loads(mapping.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
        data.setdefault(container, []).append(pid)
        mapping.write_text(json.dumps(data), encoding="utf-8")


def main_curl(argv: list[str]) -> int:
    store = Store(_state_dir())
    store.log("curl", argv)
    _maybe_pause(store, "health")
    if _fail_here(store, "health"):
        return 22
    with store.locked():
        state = store.load()
        health = state.get("health", "DOWN")
        backend = _container(state, os.environ.get("NOTAIRE_BACKEND_CONTAINER_NAME", "notary-backend"))
        if backend is None or backend.get("status") != "running":
            health = "DOWN"
    if health != "UP":
        return 22
    sys.stdout.write('{"status":"UP"}\n')
    return 0


def worker_main(root: str, job_path: str) -> int:
    os.environ["RESILIENCE_STANDIN_STATE"] = root
    store = Store(Path(root))
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    _bind_worker(store, job.get("container", ""), os.getpid())
    try:
        if job["op"] == "exec":
            return _worker_exec(store, job)
        if job["op"] == "run":
            return _worker_run(store, job)
        return 1
    finally:
        try:
            Path(job_path).unlink()
        except OSError:
            pass
        _forget_worker(store, os.getpid())


def _client_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _late_if_orphaned(job: dict) -> None:
    client = int(job.get("client_pid") or 0)
    if client and not _client_alive(client):
        time.sleep(LATE_WORK)


def _worker_exec(store: Store, job: dict) -> int:
    command = job.get("command") or []
    if not command:
        return 1
    program = Path(command[0]).name
    args = command[1:]
    try:
        if program == "pg_isready":
            return _do_pg_isready(store)
        if program == "pg_dump":
            return _do_pg_dump(store, args, job)
        if program == "stat":
            return _do_stat(store, args)
        if program == "psql":
            return _do_psql(store, args, job)
        if program == "pg_restore":
            return _do_pg_restore(store, args, job)
        if program == "rm":
            return _do_rm(store, args)
        if program in {"bash", "sh"}:
            return _do_shell(store, command, job)
        sys.stderr.write(f"stand-in: unknown program {program}\n")
        return 127
    except CommandError as exc:
        sys.stderr.write(exc.message + "\n")
        return exc.code


def _worker_run(store: Store, job: dict) -> int:
    parsed = job["parsed"]
    command = parsed.get("command") or []
    name = job["container"]
    if command and Path(command[0]).name == "cat":
        _maybe_pause(store, "lock")
        while True:
            chunk = sys.stdin.buffer.read(1024)
            if not chunk:
                break
        with store.locked():
            state = store.load()
            info = state["containers"].get(name)
            if info:
                info["status"] = "exited"
                store.save(state)
        return 0
    if command and Path(command[0]).name in {"bash", "sh"}:
        return _do_shell(store, command, job)
    if command:
        return _worker_exec(store, {"command": command, "client_pid": job.get("client_pid"), "container": name})
    return 0


def _do_pg_isready(store: Store) -> int:
    if _pg_silent(store):
        return 2
    with store.locked():
        state = store.load()
        ready = state.get("postgres_ready")
        pg = _container(state, "notary-postgres")
        if pg is None or pg.get("status") != "running":
            ready = False
    return 0 if ready else 2


def _flag_value(args: list[str], names: tuple[str, ...]) -> str | None:
    i = 0
    while i < len(args):
        if args[i] in names and i + 1 < len(args):
            return args[i + 1]
        for name in names:
            if args[i].startswith(name) and args[i] != name and name.startswith("-") and len(name) == 2:
                return args[i][len(name) :]
        i += 1
    return None


def _do_pg_dump(store: Store, args: list[str], job: dict) -> int:
    _maybe_pause(store, "dump")
    if _fail_here(store, "dump"):
        raise CommandError("pg_dump failed", 1)
    path = _flag_value(args, ("-f", "--file"))
    db = _flag_value(args, ("-d", "--dbname")) or "notaire"
    with store.locked():
        state = store.load()
        source = state["databases"].get(db)
        if source is None:
            raise CommandError(f'pg_dump: database "{db}" does not exist', 1)
        payload = json.dumps(
            {"flyway_success": source["flyway_success"], "records": source["records"]}
        ).encode("utf-8")
    if path:
        if _disk_full(store):
            _write_container_file(store, path, payload[: max(1, len(payload) // 3)], partial=True)
            _late_if_orphaned(job)
            raise CommandError("pg_dump: No space left on device", 1)
        _write_container_file(store, path, payload, partial=False)
        _late_if_orphaned(job)
        return 0
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()
    _late_if_orphaned(job)
    return 0


def _write_container_file(store: Store, path: str, data: bytes, partial: bool) -> None:
    host = _host_file(store, path)
    host.write_bytes(data)
    with store.locked():
        state = store.load()
        state.setdefault("files", {})[path] = {"size": len(data), "partial": partial}
        store.save(state)
    store.file_event("write", path)


def _do_stat(store: Store, args: list[str]) -> int:
    path = args[-1] if args else ""
    with store.locked():
        state = store.load()
        info = (state.get("files") or {}).get(path)
    if not info:
        raise CommandError(f"stat: cannot stat '{path}'", 1)
    sys.stdout.write(str(info["size"]) + "\n")
    return 0


def _sql_of(args: list[str]) -> tuple[str, str, bool]:
    db = _flag_value(args, ("-d", "--dbname")) or "postgres"
    tuples = "-tAc" in args or "-tA" in args or "-Atc" in args
    sql = _flag_value(args, ("-c", "-tAc", "-Atc"))
    if sql is None:
        sql = args[-1] if args else ""
    return db, sql, tuples or "-tAc" in args


def _unquote_ident(name: str) -> str:
    name = name.strip().rstrip(";")
    if name.startswith('"') and name.endswith('"') and len(name) >= 2:
        return name[1:-1].replace('""', '"')
    return name


def _do_psql(store: Store, args: list[str], job: dict) -> int:
    if _pg_silent(store):
        raise CommandError("psql: could not connect", 2)
    db, sql, tuples = _sql_of(args)
    text = " ".join(sql.strip().split())
    upper = text.upper()
    if upper.startswith("DROP DATABASE"):
        return _sql_drop(store, text)
    if upper.startswith("CREATE DATABASE"):
        return _sql_create(store, text, job)
    if "FLYWAY_SCHEMA_HISTORY" in upper:
        return _sql_flyway(store, db, tuples)
    if "PG_TERMINATE_BACKEND" in upper:
        return _sql_terminate(store)
    if "PG_STAT_ACTIVITY" in upper:
        return _sql_activity(store, tuples)
    if "PG_DATABASE" in upper:
        return _sql_pg_database(store, text, tuples)
    if upper.startswith("SELECT 1"):
        sys.stdout.write("1\n")
        return 0
    sys.stderr.write(f"stand-in: unsupported SQL: {text}\n")
    return 1


def _db_name_from_drop_or_create(sql: str) -> str:
    parts = sql.replace(";", " ").split()
    # DROP DATABASE IF EXISTS name WITH (FORCE)
    # CREATE DATABASE name
    tokens = [p for p in parts if p.upper() not in {"DROP", "DATABASE", "IF", "EXISTS", "CREATE", "WITH", "(FORCE)", "FORCE"}]
    tokens = [t for t in tokens if t not in {"(", ")"}]
    if not tokens:
        raise CommandError("could not parse database name", 1)
    return _unquote_ident(tokens[0])


def _sql_drop(store: Store, sql: str) -> int:
    name = _db_name_from_drop_or_create(sql)
    _maybe_pause(store, "remove")
    if _refuse(store, "refuse_drop") and name not in {"notaire"}:
        raise CommandError(f'DROP DATABASE "{name}" failed', 1)
    with store.locked():
        state = store.load()
        state["databases"].pop(name, None)
        store.save(state)
    if not sql.strip().endswith(";") or True:
        sys.stdout.write("DROP DATABASE\n")
    return 0


def _sql_create(store: Store, sql: str, job: dict) -> int:
    _maybe_pause(store, "create")
    name = _db_name_from_drop_or_create(sql)
    if _fail_here(store, "create"):
        raise CommandError(f'CREATE DATABASE "{name}" failed', 1)
    # CREATE DATABASE can finish after its client is gone.
    _late_if_orphaned(job)
    with store.locked():
        state = store.load()
        if name in state["databases"]:
            raise CommandError(f'database "{name}" already exists', 1)
        state["databases"][name] = {"flyway_success": 0, "records": {}, "partial": False}
        store.save(state)
    sys.stdout.write("CREATE DATABASE\n")
    return 0


def _sql_flyway(store: Store, db: str, tuples: bool) -> int:
    step = "count_source" if db == "notaire" else "count_restored"
    _maybe_pause(store, step)
    _maybe_pause(store, "count")
    if _fail_here(store, step) or _fail_here(store, "count"):
        raise CommandError("query failed", 1)
    with store.locked():
        state = store.load()
        info = state["databases"].get(db)
    if info is None:
        raise CommandError(f'database "{db}" does not exist', 1)
    sys.stdout.write(str(info.get("flyway_success", 0)) + "\n")
    return 0


def _sql_terminate(store: Store) -> int:
    with store.locked():
        state = store.load()
        state["sessions"] = []
        store.save(state)
    sys.stdout.write("pg_terminate_backend\n")
    return 0


def _sql_activity(store: Store, tuples: bool) -> int:
    with store.locked():
        state = store.load()
        sessions = state.get("sessions") or []
    sys.stdout.write(str(len(sessions)) + "\n")
    return 0


def _sql_pg_database(store: Store, sql: str, tuples: bool) -> int:
    with store.locked():
        names = list(store.load()["databases"])
    for name in names:
        sys.stdout.write(name + "\n")
    return 0


def _do_pg_restore(store: Store, args: list[str], job: dict) -> int:
    _maybe_pause(store, "restore")
    db = _flag_value(args, ("-d", "--dbname")) or ""
    path = None
    for token in reversed(args):
        if not token.startswith("-") and token not in {db, _flag_value(args, ("-U", "--username"))}:
            path = token
            break
    if _fail_here(store, "restore"):
        _late_if_orphaned(job)
        raise CommandError("pg_restore exited non-zero", 1)
    payload = b""
    if path and path != "-":
        host = _host_file(store, path)
        if not host.is_file():
            raise CommandError(f"pg_restore: {path}: no such file", 1)
        payload = host.read_bytes()
    else:
        payload = sys.stdin.buffer.read()
    try:
        dump = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CommandError("pg_restore: invalid dump", 1)
    # Fill the database bit by bit.
    records = dump.get("records") or {}
    keys = list(records)
    built = {}
    for index, key in enumerate(keys):
        built[key] = records[key]
        with store.locked():
            state = store.load()
            info = state["databases"].get(db)
            if info is None:
                raise CommandError(f'database "{db}" does not exist', 1)
            info["records"] = json.loads(json.dumps(built))
            info["partial"] = True
            info["flyway_success"] = 0
            state["databases"][db] = info
            store.save(state)
        if _disk_full(store) and index == 0:
            _late_if_orphaned(job)
            raise CommandError("pg_restore: No space left on device", 1)
        time.sleep(0.01)
    with store.locked():
        state = store.load()
        info = state["databases"].get(db)
        if info is None:
            raise CommandError(f'database "{db}" does not exist', 1)
        info["records"] = json.loads(json.dumps(records))
        info["flyway_success"] = int(dump.get("flyway_success") or 0)
        info["partial"] = False
        state["databases"][db] = info
        store.save(state)
    _late_if_orphaned(job)
    return 0


def _do_rm(store: Store, args: list[str]) -> int:
    paths = [a for a in args if not a.startswith("-")]
    _maybe_pause(store, "remove")
    if _refuse(store, "refuse_rm_file"):
        raise CommandError("rm: cannot remove dump", 1)
    with store.locked():
        state = store.load()
        files = state.setdefault("files", {})
        for path in paths:
            files.pop(path, None)
            host = _host_file(store, path)
            if host.exists():
                host.unlink()
            store.file_event("delete", path)
        store.save(state)
    return 0


def _container_file_present(store: Store, path: str) -> bool:
    with store.locked():
        state = store.load()
        return path in (state.get("files") or {})


def _do_tmp_or_dump_shell(store: Store, script: str) -> int:
    if _pg_silent(store):
        sys.stderr.write("container is not answering\n")
        return 1
    if "echo present" in script:
        path = DUMP_TMP if "cd /tmp" in script else DUMP_VOLUME
        sys.stdout.write("present\n" if _container_file_present(store, path) else "absent\n")
        return 0
    if "rm -f notaire-backup.dump" in script and "cd /tmp" in script:
        return _do_rm(store, ["-f", DUMP_TMP])
    sys.stderr.write(f"stand-in: unsupported shell: {script}\n")
    return 1


def _do_shell(store: Store, command: list[str], job: dict) -> int:
    # bash -c '...'
    script = ""
    if "-c" in command:
        script = command[command.index("-c") + 1]
    else:
        script = " ".join(command[1:])
    # Run a tiny subset: CREATE DATABASE, pg_dump | pg_restore, byte count.
    if "CREATE DATABASE" in script.upper() or "pg_dump" in script or "pg_restore" in script:
        return _run_copy_script(store, script, job)
    if "notaire-backup.dump" in script or "cd /tmp" in script:
        return _do_tmp_or_dump_shell(store, script)
    sys.stderr.write(f"stand-in: unsupported shell: {script}\n")
    return 1


def _run_copy_script(store: Store, script: str, job: dict) -> int:
    # The planned copy container runs CREATE DATABASE then pg_dump | count | pg_restore.
    restore_db = os.environ.get("RESTORE_DB", "notaire_restore_check")
    _maybe_pause(store, "create")
    if _fail_here(store, "create"):
        sys.stderr.write("CREATE DATABASE failed\n")
        return 1
    with store.locked():
        state = store.load()
        if restore_db in state["databases"]:
            sys.stderr.write("database already exists\n")
            return 1
        state["databases"][restore_db] = {"flyway_success": 0, "records": {}, "partial": False}
        store.save(state)
    _maybe_pause(store, "dump")
    if _fail_here(store, "dump") or _disk_full(store):
        sys.stderr.write("pg_dump failed\n")
        return 1
    with store.locked():
        source = store.load()["databases"]["notaire"]
        payload = json.dumps(
            {"flyway_success": source["flyway_success"], "records": source["records"]}
        ).encode("utf-8")
    sys.stdout.write(f"dump_bytes={len(payload)}\n")
    _maybe_pause(store, "restore")
    if _fail_here(store, "restore"):
        with store.locked():
            state = store.load()
            info = state["databases"].get(restore_db)
            if info:
                info["partial"] = True
                store.save(state)
        sys.stderr.write("pg_restore failed\n")
        return 1
    with store.locked():
        state = store.load()
        state["databases"][restore_db] = {
            "flyway_success": source["flyway_success"],
            "records": json.loads(json.dumps(source["records"])),
            "partial": False,
        }
        store.save(state)
    _late_if_orphaned(job)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if len(argv) >= 2 and argv[1] == "--worker":
        return worker_main(argv[2], argv[3])
    if argv and Path(argv[0]).name == "curl":
        return main_curl(argv)
    return main_docker(argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(1)
