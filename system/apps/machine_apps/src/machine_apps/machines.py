"""Keep every Studio machine's app list warm.

Each machine's shell already knows its apps and their share links: its
``GET /api/inventory`` on loopback port 8000 (the same document
``workspace-layout list`` prints). This machine's list is read directly. For
every other running workspace the collector asks Imbue Studio for time-limited
SSH access (through the latchkey gateway), holds an ``ssh -L`` tunnel to that
machine's shell port, and polls the inventory through it. Nothing has to be
installed on the other machines.

Results are kept in memory, written to ``DATA_DIR`` (so a restart paints at
once from the last known lists), and pushed to every open page through
``Collector.wait_for_change``.

The same tunnel carries the pasted-links list (``externals.py``) when this
machine follows another one: it is read from that machine's copy of this app and
additions and removals are handed to it.
"""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from machine_apps.externals import ExternalStore

MINDS_API = "http://latchkey-self.invalid/minds-api-proxy/api/v1"
SHELL_PORT = 8000
INVENTORY_PATH = "/api/inventory"
LOCAL_SHELL_URL = os.environ.get("MINDS_WORKSPACE_SERVER_URL", f"http://127.0.0.1:{SHELL_PORT}").rstrip("/")

LOCAL_POLL_SECONDS = 3.0
REMOTE_POLL_SECONDS = 10.0
WORKSPACES_REFRESH_SECONDS = 300.0
# Retry delays after a failure: doubles from the first to the last.
RETRY_MIN_SECONDS = 15.0
RETRY_MAX_SECONDS = 300.0
# A machine that refused access is retried this often (an approval can land any time).
NO_ACCESS_RETRY_SECONDS = 120.0
# Renew SSH access this long before Studio's grant runs out.
RENEW_MARGIN_SECONDS = 3600
TUNNEL_START_SECONDS = 20

READY = "ready"
# What this machine is called until its own shell says otherwise.
THIS_MACHINE = "This machine"
CONNECTING = "connecting"
NO_ACCESS = "no_access"
OFFLINE = "offline"
ERROR = "error"


class ReachError(Exception):
    def __init__(self, detail: str, status: str = OFFLINE) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def icon_hash(svg: str) -> str:
    return hashlib.sha1(svg.encode()).hexdigest()[:16]


def normalize_apps(inventory: dict) -> tuple[list[dict], dict[str, str]]:
    """The rows the page shows, and the icons they use keyed by hash."""
    apps: list[dict] = []
    icons: dict[str, str] = {}
    for row in inventory.get("apps") or []:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        svg = row.get("icon") or ""
        digest = icon_hash(svg) if svg else None
        if digest:
            icons[digest] = svg
        share_url = row.get("share_url")
        apps.append({
            "name": str(row["name"]),
            "display_name": str(row.get("display_name") or row["name"]),
            "icon": digest,
            # Same rule as ``workspace-layout list``: the share link, else the in-workspace address.
            "link": share_url or f"http://{row.get('label') or row['name']}.localhost/",
            "shared": share_url is not None,
            "is_running": bool(row.get("is_running")),
            "internal": bool(row.get("internal")),
        })
    return apps, icons


def _latchkey_json(method: str, path: str, body: dict | None = None) -> dict:
    """Call the Studio API through the latchkey gateway."""
    latchkey = shutil.which("latchkey") or "/usr/local/bin/latchkey"
    command = [latchkey, "curl", "-s", "--max-time", "30", "-X", method, MINDS_API + path]
    if body is not None:
        command += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=40, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReachError("Couldn't reach Imbue Studio.") from exc
    try:
        data = json.loads(result.stdout or "null")
    except json.JSONDecodeError as exc:
        raise ReachError("Imbue Studio gave an unreadable answer.") from exc
    if not isinstance(data, dict):
        raise ReachError("Imbue Studio gave an unreadable answer.")
    failed = ("error" in data or "detail" in data) and not ("agent_id" in data or "workspaces" in data)
    if data.get("latchkeyError") or failed:
        message = str(data.get("error") or data.get("detail") or "request refused")
        if "not permitted" in message.lower() or "permission" in message.lower():
            raise ReachError(message, NO_ACCESS)
        raise ReachError(f"Imbue Studio refused: {message}")
    return data


def list_workspaces() -> list[dict]:
    rows = _latchkey_json("GET", "/workspaces").get("workspaces") or []
    return [
        {"id": str(row["agent_id"]), "name": str(row["name"]), "state": row.get("host_state")}
        for row in rows
        if isinstance(row, dict) and row.get("agent_id") and row.get("name")
    ]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def call_json(method: str, url: str, body: dict | None = None, timeout: float = 15) -> dict:
    """One JSON request to another machine's copy of this app."""
    data = None if body is None else json.dumps(body).encode()
    request = Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            answer = json.load(response)
    except HTTPError as exc:
        try:
            message = str(json.load(exc).get("error") or "")
        except (ValueError, AttributeError):
            message = ""
        raise ReachError(message or f"It answered with an error ({exc.code}).", ERROR if exc.code < 500 else OFFLINE) from exc
    except (URLError, TimeoutError, ConnectionError, OSError, ValueError) as exc:
        raise ReachError("It didn't answer.") from exc
    if not isinstance(answer, dict):
        raise ReachError("It gave an unreadable answer.", ERROR)
    return answer


def fetch_inventory(base_url: str, timeout: float = 15) -> dict:
    try:
        with urlopen(base_url + INVENTORY_PATH, timeout=timeout) as response:
            data = json.load(response)
    except (HTTPError, URLError, TimeoutError, ConnectionError, OSError, ValueError) as exc:
        raise ReachError("The machine's app list didn't answer.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("apps"), list):
        raise ReachError("The machine gave an unreadable app list.", ERROR)
    return data


class Tunnel:
    """One remote machine's SSH tunnel to its shell port."""

    def __init__(self, key_path: Path, public_key: str, self_id: str, machine_id: str, name: str, app_port: int = 0) -> None:
        self.key_path = key_path
        self.public_key = public_key
        self.self_id = self_id
        self.machine_id = machine_id
        self.name = name
        self.process: subprocess.Popen | None = None
        self.local_port = 0
        # Also reach this app on that machine (0: not needed).
        self.app_port = app_port
        self.app_local_port = 0
        self.expires_at = 0.0

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def base_url(self) -> str:
        if not self.alive() or time.time() > self.expires_at - RENEW_MARGIN_SECONDS:
            self._start()
        return f"http://127.0.0.1:{self.local_port}"

    def app_url(self) -> str | None:
        """Where that machine's copy of this app is reachable now, or None if the tunnel is down."""
        return f"http://127.0.0.1:{self.app_local_port}" if self.app_port and self.alive() else None

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    def _start(self) -> None:
        self.stop()
        # Always ask afresh: another app on this machine may have replaced the key Studio holds for us.
        grant = _latchkey_json(
            "POST",
            f"/workspaces/{self.machine_id}/ssh",
            {"public_key": self.public_key, "requester_workspace_id": self.self_id},
        )
        if not grant.get("host") or not grant.get("port"):
            raise ReachError(f"{self.name} isn't reachable right now.")
        expires = grant.get("expires_at")
        try:
            self.expires_at = datetime.fromisoformat(expires).timestamp() if expires else time.time() + 3600
        except ValueError:
            self.expires_at = time.time() + 3600
        self.local_port = _free_port()
        forwards = ["-L", f"127.0.0.1:{self.local_port}:127.0.0.1:{SHELL_PORT}"]
        if self.app_port:
            self.app_local_port = _free_port()
            forwards += ["-L", f"127.0.0.1:{self.app_local_port}:127.0.0.1:{self.app_port}"]
        command = [
            "ssh", "-N",
            "-i", str(self.key_path),
            "-p", str(grant["port"]),
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=15",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            *forwards,
            f"{grant.get('user') or 'root'}@{grant['host']}",
        ]
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.monotonic() + TUNNEL_START_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                detail = (self.process.stderr.read() if self.process.stderr else b"").decode(errors="replace").strip()
                self.process = None
                raise ReachError(f"Couldn't connect to {self.name}." + (f" ({detail[:160]})" if detail else ""))
            if _port_open(self.local_port):
                return
            time.sleep(0.2)
        self.stop()
        raise ReachError(f"Connecting to {self.name} timed out.")


@dataclass
class Machine:
    id: str
    name: str
    is_self: bool
    status: str = CONNECTING
    detail: str = ""
    fetched_at: str | None = None
    apps: list[dict] = field(default_factory=list)
    digest: str = ""
    version: int = 0
    wake: threading.Event = field(default_factory=threading.Event)
    started: bool = False
    stopped: bool = False

    def public(self) -> dict:
        return {
            "id": self.id, "name": self.name, "self": self.is_self, "status": self.status,
            "detail": self.detail, "fetched_at": self.fetched_at, "apps": self.apps,
        }


class Collector:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.self_id = os.environ.get("MNGR_AGENT_ID", "")
        self.key_path = data_dir / "ssh" / "id_ed25519"
        self.cond = threading.Condition()
        self.machines: dict[str, Machine] = {}
        self.icons: dict[str, str] = {}
        self.version = 0
        self.self_name = ""
        # Whether this machine's name came from its own shell. That answer is the one
        # this machine can trust about itself, so Studio's list must not overwrite it.
        self.name_from_shell = False
        self._save_timer: threading.Timer | None = None
        self._key_lock = threading.Lock()
        self._storage_lock = threading.Lock()
        self.externals = ExternalStore(data_dir, on_change=self.nudge)
        if self.externals.master and self.externals.master["id"] == self.self_id:
            self.externals.master = None  # This machine is the one that keeps the list.
        # The tunnel to the machine that keeps the pasted-links list, while this machine follows it.
        self.master_tunnel: Tunnel | None = None
        self._load()

    # ---- state the page reads ------------------------------------------------

    def snapshot(self) -> dict:
        externals = self.externals.snapshot()
        with self.cond:
            return {
                "self": self.self_name,
                "icons": dict(self.icons),
                "machines": [machine.public() for machine in self._ordered()],
                "externals": externals,
                "version": self.version,
            }

    def _ordered(self) -> list[Machine]:
        rows = list(self.machines.values())
        return sorted(rows, key=lambda machine: (not machine.is_self, machine.name.lower()))

    def nudge(self) -> None:
        """Wake every open page (something outside the machine lists changed)."""
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    def wait_for_change(self, seen: int, timeout: float) -> int:
        with self.cond:
            self.cond.wait_for(lambda: self.version > seen, timeout=timeout)
            return self.version

    def changed_since(self, seen: int) -> tuple[list[dict], dict[str, str], list[str]]:
        """Machines updated after version ``seen``, the icons they use, and every current machine name."""
        with self.cond:
            rows = [machine for machine in self._ordered() if machine.version > seen]
            used = {app["icon"] for machine in rows for app in machine.apps if app["icon"]}
            return (
                [machine.public() for machine in rows],
                {digest: self.icons[digest] for digest in used if digest in self.icons},
                [machine.name for machine in self._ordered()],
            )

    def freshness(self) -> dict:
        with self.cond:
            return {machine.name: {"fetched_at": machine.fetched_at, "status": machine.status} for machine in self.machines.values()}

    def knows_link(self, url: str) -> bool:
        """Whether ``url`` is the share link of an app on a machine this collector reads."""
        if not url:
            return False
        with self.cond:
            return any(app["shared"] and app["link"] == url for machine in self.machines.values() for app in machine.apps)

    def raw(self, name: str) -> dict | None:
        path = self._raw_path(name)
        try:
            return json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def poke(self, name: str) -> None:
        """Check one machine now (the page just switched to it)."""
        with self.cond:
            machine = self.machines.get(name)
        if machine:
            machine.wake.set()

    # ---- recording results ---------------------------------------------------

    def _bump(self, machine: Machine) -> None:
        self.version += 1
        machine.version = self.version
        self.cond.notify_all()

    def _record(self, machine: Machine, inventory: dict) -> None:
        apps, icons = normalize_apps(inventory)
        digest = hashlib.sha1(json.dumps(apps, sort_keys=True).encode()).hexdigest()
        with self.cond:
            if machine.is_self:
                # Its own shell says what this machine is called, so the page can name it
                # even when Studio's workspace list does not mention this machine at all.
                self._name_self(str(inventory.get("workspace_name") or ""))
            fresh = machine.digest != digest or machine.status != READY
            machine.fetched_at = now_iso()
            if fresh:
                self.icons.update(icons)
                machine.apps = apps
                machine.digest = digest
                machine.status = READY
                machine.detail = ""
                self._bump(machine)
            self._prune_icons()
        # Preserve the latest source even when only non-app inventory fields changed.
        self._write_raw(machine, inventory)
        if fresh:
            self._save_soon()

    def _fail(self, machine: Machine, error: ReachError) -> None:
        with self.cond:
            if machine.status != error.status or machine.detail != error.detail:
                machine.status = error.status
                machine.detail = error.detail
                self._bump(machine)
        self._save_soon()

    # ---- persistence ---------------------------------------------------------

    def _raw_path(self, name: str) -> Path:
        safe = "".join(char if char.isalnum() or char in "-_." else "_" for char in name)
        return self.data_dir / "raw" / f"{safe}.json"

    def _write_raw(self, machine: Machine, inventory: dict) -> None:
        """Keep the machine's untouched inventory and where it came from."""
        record = {
            "machine": machine.name,
            "workspace_id": machine.id,
            "source": f"{LOCAL_SHELL_URL if machine.is_self else 'shell on ' + machine.name + ' (port 8000)'}{INVENTORY_PATH}",
            "fetched_at": machine.fetched_at,
            "inventory": inventory,
        }
        with self._storage_lock:
            with self.cond:
                if self.machines.get(machine.name) is not machine:
                    return
            path = self._raw_path(machine.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(record, indent=2) + "\n")
            temporary.replace(path)

    def _prune_icons(self) -> None:
        """Caller holds cond; retain only icons referenced by current apps."""
        used = {app["icon"] for machine in self.machines.values() for app in machine.apps if app["icon"]}
        self.icons = {digest: svg for digest, svg in self.icons.items() if digest in used}

    def _save_soon(self) -> None:
        with self.cond:
            if self._save_timer is not None:
                return
            self._save_timer = threading.Timer(1.0, self._save)
            self._save_timer.daemon = True
            self._save_timer.start()

    def _save(self) -> None:
        # Serialize writers: a slow timer must not overwrite a newer save or race
        # another writer's atomic replacement of state.tmp.
        with self._storage_lock:
            with self.cond:
                self._save_timer = None
                state = self._persisted_state()
                retained_raw = {self._raw_path(name) for name in self.machines}
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path = self.data_dir / "state.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(state) + "\n")
            temporary.replace(path)
            # One latest inventory per current machine; stopped/removed machines
            # and their raw source age out together, rather than growing forever.
            for raw_path in (self.data_dir / "raw").glob("*.json"):
                if raw_path not in retained_raw:
                    raw_path.unlink(missing_ok=True)

    def _persisted_state(self) -> dict:
        used = {app["icon"] for machine in self.machines.values() for app in machine.apps if app["icon"]}
        return {
            "self": self.self_name,
            "icons": {digest: svg for digest, svg in self.icons.items() if digest in used},
            "machines": [machine.public() for machine in self._ordered()],
        }

    def _load(self) -> None:
        try:
            state = json.loads((self.data_dir / "state.json").read_text())
        except (OSError, json.JSONDecodeError):
            return
        self.self_name = str(state.get("self") or "")
        self.icons = {str(key): str(value) for key, value in (state.get("icons") or {}).items()}
        for row in state.get("machines") or []:
            if not isinstance(row, dict) or not row.get("name") or not row.get("id"):
                continue
            machine = Machine(id=str(row["id"]), name=str(row["name"]), is_self=bool(row.get("self")))
            machine.apps = [app for app in row.get("apps") or [] if isinstance(app, dict)]
            machine.fetched_at = row.get("fetched_at")
            # Shown at once, but marked as not yet confirmed since this start.
            machine.status = CONNECTING
            self.machines[machine.name] = machine

    # ---- background work -----------------------------------------------------

    def public_key(self) -> str:
        # One lock for every machine's thread: they all start at once, and two
        # ssh-keygens on one path would sit forever on its overwrite prompt.
        with self._key_lock:
            if not self.key_path.exists():
                self.key_path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "machine-apps", "-f", str(self.key_path)],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True,
                )
            return self.key_path.with_suffix(".pub").read_text().strip()

    def start(self) -> None:
        threading.Thread(target=self._workspaces_loop, daemon=True, name="workspaces").start()

    def _workspaces_loop(self) -> None:
        while True:
            try:
                self._sync_workspaces(list_workspaces())
            except ReachError:
                # Studio unreachable: keep the machines already known and still make sure this one is polled.
                self._ensure_self_without_studio()
            time.sleep(WORKSPACES_REFRESH_SECONDS)

    def _ensure_self_without_studio(self) -> None:
        with self.cond:
            mine = self._self_machine()
            if not mine.started:
                self._spawn(mine)

    def _self_machine(self) -> Machine:
        """This machine's row, made if nothing has named it yet. Caller holds cond."""
        machine = next((row for row in self.machines.values() if row.is_self), None)
        if machine is not None:
            return machine
        name = self._free_name(self.self_name or THIS_MACHINE)
        machine = Machine(id=self.self_id, name=name, is_self=True)
        self.machines[name] = machine
        self._bump(machine)
        return machine

    def _free_name(self, wanted: str, mine: Machine | None = None) -> str:
        """A name no other machine already answers to. Caller holds cond."""
        name = wanted.strip() or THIS_MACHINE
        taken = [held for held in self.machines.values() if held is not mine]
        if all(held.name != name for held in taken):
            return name
        candidate = f"{name} ({THIS_MACHINE})"
        return candidate if all(held.name != candidate for held in taken) else f"{candidate} {self.self_id}".strip()

    def _name_self(self, reported: str) -> None:
        """Give this machine the name its own shell reports. Caller holds cond.

        Studio's workspace list is not always able to say what this machine is called:
        a workspace Studio does not list here (a bottled one, or a list that has not
        caught up) still knows its own name, and that is the name the page shows.
        """
        name = reported.strip()
        machine = next((row for row in self.machines.values() if row.is_self), None)
        if not name:
            return
        self.name_from_shell = True
        if machine is None:
            self.self_name = name
            return
        renamed = self._free_name(name, machine)
        self.self_name = renamed
        if renamed == machine.name:
            return
        self.machines.pop(machine.name, None)
        machine.name = renamed
        self.machines[renamed] = machine
        self._bump(machine)

    def _sync_workspaces(self, workspaces: list[dict]) -> None:
        running = [row for row in workspaces if row["state"] == "RUNNING" or row["id"] == self.self_id]
        with self.cond:
            # This machine is on the page whether or not Studio's list mentions it, and it
            # is found by its id rather than by its name (a name can be shared, a rename can
            # lag), so a list that leaves it out can never drop it.
            mine = self._self_machine()
            for row in running:
                if row["id"] == self.self_id and not self.name_from_shell:
                    self.self_name = str(row["name"])
            if not self.name_from_shell and self.self_name and mine.name != self.self_name:
                renamed = self._free_name(self.self_name, mine)
                if renamed != mine.name:
                    self.machines.pop(mine.name, None)
                    mine.name = renamed
                    self.machines[renamed] = mine
                    self._bump(mine)
                self.self_name = mine.name
            wanted = {
                row["name"]: row for row in running
                if row["id"] != self.self_id and str(row["name"]) != mine.name
            }
            for name in [name for name, machine in self.machines.items() if name not in wanted or machine.id != wanted[name]["id"]]:
                if self.machines[name] is mine:
                    continue
                gone = self.machines.pop(name)
                gone.stopped = True
                gone.wake.set()
                self.version += 1
            for name, row in wanted.items():
                machine = self.machines.get(name)
                if machine is None:
                    machine = Machine(id=row["id"], name=name, is_self=False)
                    self.machines[name] = machine
                    self._bump(machine)
                if not machine.started:
                    self._spawn(machine)
            if not mine.started:
                self._spawn(mine)
            self._prune_icons()
            self.cond.notify_all()
        self._save_soon()

    def _spawn(self, machine: Machine) -> None:
        machine.started = True
        target = self._local_loop if machine.is_self else self._remote_loop
        threading.Thread(target=target, args=(machine,), daemon=True, name=f"machine-{machine.name}").start()

    def _local_loop(self, machine: Machine) -> None:
        while not machine.stopped:
            try:
                self._record(machine, fetch_inventory(LOCAL_SHELL_URL, timeout=10))
            except ReachError as error:
                self._fail(machine, error)
            machine.wake.wait(LOCAL_POLL_SECONDS)
            machine.wake.clear()

    def _remote_loop(self, machine: Machine) -> None:
        tunnel: Tunnel | None = None
        retry = RETRY_MIN_SECONDS
        master = self.externals.master
        keeps_links = bool(master) and master["id"] == machine.id
        try:
            while not machine.stopped:
                try:
                    if tunnel is None:
                        try:
                            public_key = self.public_key()
                        except (OSError, subprocess.SubprocessError) as exc:
                            raise ReachError("Couldn't create this machine's access key.", ERROR) from exc
                        extra = {"app_port": master["port"]} if keeps_links and master else {}
                        tunnel = Tunnel(self.key_path, public_key, self.self_id, machine.id, machine.name, **extra)
                        if keeps_links:
                            self.master_tunnel = tunnel
                    inventory = fetch_inventory(tunnel.base_url())
                    self._record(machine, inventory)
                    if keeps_links:
                        self._pull_externals(tunnel, machine.name)
                    retry = RETRY_MIN_SECONDS
                    delay = REMOTE_POLL_SECONDS
                except ReachError as error:
                    if tunnel is not None:
                        tunnel.stop()
                    self._fail(machine, error)
                    delay = NO_ACCESS_RETRY_SECONDS if error.status == NO_ACCESS else retry
                    retry = min(RETRY_MAX_SECONDS, retry * 2)
                machine.wake.wait(delay)
                machine.wake.clear()
        finally:
            if tunnel is not None:
                tunnel.stop()
            if self.master_tunnel is tunnel:
                self.master_tunnel = None

    # ---- the pasted-links list, kept on another machine ----------------------

    def _pull_externals(self, tunnel: Tunnel, name: str) -> None:
        """Copy the master's list in. A failure here is the list's problem, not the machine's."""
        try:
            base = tunnel.app_url()
            if base is None:
                raise ReachError(f"Can't reach {name} right now.")
            self.externals.follow(call_json("GET", base + "/api/externals").get("links"))
            self.externals.set_master_status(READY)
        except ReachError as error:
            self.externals.set_master_status(error.status, f"Couldn't read the saved links from {name}. {error.detail}")

    def call_master(self, method: str, path: str, body: dict | None = None) -> dict:
        """Hand a change to the machine that keeps the list; its answer carries the new list."""
        master = self.externals.master
        tunnel = self.master_tunnel
        base = tunnel.app_url() if tunnel else None
        if not master or base is None:
            raise ReachError(f"Can't reach {master['name'] if master else 'the other machine'} right now, where your saved links are kept. Try again in a moment.")
        answer = call_json(method, base + path, body)
        self.externals.follow(answer.get("links"))
        return answer
