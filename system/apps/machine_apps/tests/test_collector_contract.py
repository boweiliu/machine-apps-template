"""Collector contracts using saved wire shapes and deterministic I/O substitutes."""
import io
import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from machine_apps import machines as mm
from machine_apps import runner
from machine_apps.machines import Collector, Machine, ReachError

FIXTURES = Path(__file__).parent / "fixtures"

@pytest.fixture
def collector(tmp_path, monkeypatch):
    monkeypatch.setenv("MNGR_AGENT_ID", "agent-self")
    c = Collector(tmp_path)
    monkeypatch.setattr(c, "_save_soon", lambda: None)
    monkeypatch.setattr(c, "_spawn", lambda m: setattr(m, "started", True))
    return c

@pytest.fixture
def inventory():
    return json.loads((FIXTURES / "inventory.json").read_text())

def add(c, name="alpha", own=True):
    m = Machine(id="agent-self" if own else "agent-remote", name=name, is_self=own)
    c.machines[name] = m
    return m

def test_real_wire_shapes_are_parsed_without_losing_source(collector, inventory, monkeypatch):
    wire = json.loads((FIXTURES / "workspaces.json").read_text())
    monkeypatch.setattr(mm, "_latchkey_json", lambda *a: wire)
    assert mm.list_workspaces() == [
        {"id": "agent-self", "name": "alpha", "state": "RUNNING"},
        {"id": "agent-remote", "name": "beta", "state": "RUNNING"},
        {"id": "agent-stopped", "name": "sleeping", "state": "STOPPED"},
    ]
    collector._sync_workspaces(mm.list_workspaces())
    assert set(collector.machines) == {"alpha", "beta"}
    collector._record(collector.machines["alpha"], inventory)
    # Its own shell calls this machine "fixture-machine", so that is its name from now on.
    assert set(collector.machines) == {"fixture-machine", "beta"}
    apps, icons = mm.normalize_apps(inventory)
    assert [(a["name"], a["link"], a["internal"]) for a in apps] == [
        (a["name"], a.get("share_url") or f"http://{a['label']}.localhost/", bool(a.get("internal")))
        for a in inventory["apps"]
    ]
    assert icons and collector.raw("fixture-machine")["inventory"] == inventory
    assert collector.raw("fixture-machine")["source"].endswith("/api/inventory")

@pytest.mark.parametrize("status", [mm.CONNECTING, mm.NO_ACCESS, mm.OFFLINE, mm.ERROR])
def test_every_failure_preserves_apps_then_recovers(collector, inventory, status):
    m = add(collector)
    collector._record(m, inventory)
    before = list(m.apps)
    collector._fail(m, ReachError("temporary refusal", status))
    assert m.apps == before and m.status == status and m.detail == "temporary refusal"
    collector._record(m, inventory)
    assert m.status == mm.READY and m.detail == "" and m.apps == before

def test_raw_tracks_non_app_changes_without_waking_clients(collector, inventory):
    m = add(collector)
    collector._record(m, inventory)
    version = collector.version
    inventory["desktops"] = [{"name": "new desktop"}]
    collector._record(m, inventory)
    assert collector.version == version
    assert collector.raw("fixture-machine")["inventory"]["desktops"] == [{"name": "new desktop"}]

def test_retention_discards_removed_sources_and_unused_icons(collector):
    # A machine that is not this one, since this machine's own row is never dropped.
    m = add(collector, own=False)
    for n in range(12):
        collector._record(m, {"apps": [{"name": "notes", "icon": f"<svg>{n}</svg>"}]})
        assert len(collector.icons) == 1
    collector._save()
    assert len(list((collector.data_dir / "raw").glob("*.json"))) == 1
    collector._sync_workspaces([])
    collector._save()
    # The removed machine and its icon go; this machine's own row stays, and it has nothing.
    assert collector.icons == {}
    assert [(row["name"], row["self"], row["apps"]) for row in collector.snapshot()["machines"]] == [("This machine", True, [])]
    assert not list((collector.data_dir / "raw").glob("*.json"))
    # An in-flight read from a removed machine cannot resurrect its source.
    collector._record(m, {"apps": [{"name": "stale"}]})
    assert collector.raw("alpha") is None
    assert [row["name"] for row in json.loads((collector.data_dir / "state.json").read_text())["machines"]] == ["This machine"]

def test_saves_are_serialized_and_restart_is_consistent(collector, inventory):
    collector._record(add(collector), inventory)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: collector._save(), range(30)))
    restored = Collector(collector.data_dir)
    assert restored.machines["fixture-machine"].apps == collector.machines["fixture-machine"].apps
    assert restored.machines["fixture-machine"].status == mm.CONNECTING
    assert restored.raw("fixture-machine")["inventory"] == inventory
    assert not (collector.data_dir / "state.tmp").exists()

def test_parallel_key_requests_generate_exactly_one_key(collector, monkeypatch):
    calls = []
    barrier = threading.Barrier(8)
    def keygen(args, **kw):
        calls.append(args)
        assert kw["stdin"] == subprocess.DEVNULL and kw["check"] is True
        collector.key_path.write_text("private fixture")
        collector.key_path.with_suffix(".pub").write_text("ssh-ed25519 fixture")
    monkeypatch.setattr(mm.subprocess, "run", keygen)
    def request(_):
        barrier.wait()
        return collector.public_key()
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(request, range(8))) == ["ssh-ed25519 fixture"] * 8
    assert len(calls) == 1

@pytest.mark.parametrize("own, expected_delay", [(True, 3.0), (False, 10.0)])
def test_polling_uses_the_expected_source_interval_and_closes_tunnel(collector, inventory, monkeypatch, own, expected_delay):
    m = add(collector, own=own)
    reads, delays, stopped = [], [], []
    class Wake:
        def wait(self, delay):
            delays.append(delay)
            m.stopped = True
        def clear(self): pass
    class Tunnel:
        def __init__(self, *a): pass
        def base_url(self): return "http://127.0.0.1:12345"
        def stop(self): stopped.append(True)
    def fetch(url, **kw):
        reads.append(url)
        return inventory
    m.wake = Wake()
    monkeypatch.setattr(mm, "fetch_inventory", fetch)
    monkeypatch.setattr(mm, "Tunnel", Tunnel)
    monkeypatch.setattr(collector, "public_key", lambda: "public")
    (collector._local_loop if own else collector._remote_loop)(m)
    assert delays == [expected_delay]
    assert reads == [mm.LOCAL_SHELL_URL if own else "http://127.0.0.1:12345"]
    assert m.status == mm.READY and bool(stopped) == (not own)

@pytest.mark.parametrize("status, delays", [(mm.OFFLINE, [15., 30., 60.]), (mm.NO_ACCESS, [120., 120., 120.])])
def test_remote_failure_backoff_is_interruptible(collector, monkeypatch, status, delays):
    m = add(collector, own=False)
    seen = []
    class Wake:
        def wait(self, delay):
            seen.append(delay)
            m.stopped = len(seen) == 3
        def clear(self): pass
    m.wake = Wake()
    monkeypatch.setattr(collector, "public_key", lambda: (_ for _ in ()).throw(ReachError("unavailable", status)))
    collector._remote_loop(m)
    assert seen == delays and m.status == status

def test_poke_and_offline_studio_still_warm_local_machine(collector):
    collector._ensure_self_without_studio()
    [m] = collector.machines.values()
    assert m.is_self and m.started
    collector.poke(m.name)
    assert m.wake.is_set()
    collector.poke("unknown")

@pytest.mark.parametrize("payload", [[], {}, {"apps": None}, {"apps": "invalid"}])
def test_inventory_rejects_unreadable_wire_shapes(monkeypatch, payload):
    monkeypatch.setattr(mm, "urlopen", lambda *a, **kw: io.StringIO(json.dumps(payload)))
    with pytest.raises(ReachError) as caught:
        mm.fetch_inventory("http://fixture")
    assert caught.value.status == mm.ERROR

def test_stream_emits_changes_membership_and_freshness(collector, inventory, monkeypatch):
    monkeypatch.setattr(runner, "collector", collector)
    monkeypatch.setattr(runner, "FRESH_TICK_SECONDS", 0)
    m = add(collector)
    collector._record(m, inventory)
    response = runner.app.test_client().get("/api/events", buffered=False)
    stream = iter(response.response)
    assert next(stream).startswith(b"retry:")
    def event():
        text = next(stream).decode()
        name, data = text.strip().split("\ndata: ", 1)
        return name, json.loads(data)
    assert event()[0] == "event: state"
    collector._record(m, {"apps": [{"name": "new"}]})
    name, update = event()
    assert name == "event: machines" and update["machines"][0]["apps"][0]["name"] == "new"
    name, fresh = event()
    assert name == "event: fresh" and fresh["fixture-machine"]["status"] == mm.READY
    # A machine that Studio stops listing drops out; this machine's own row never does.
    collector._sync_workspaces([{"id": "agent-remote", "name": "beta", "state": "RUNNING"}])
    collector._sync_workspaces([])
    names = []
    while not names:
        name, update = event()
        names = update.get("names") or [] if name == "event: machines" else []
    assert names == ["fixture-machine"]
    response.close()

def test_tunnel_requests_correct_machine_and_forwards_shell(collector, monkeypatch):
    requests, commands = [], []
    def grant(*args):
        requests.append(args)
        return {"host": "fixture-host", "port": 2222, "user": "fixture-user", "expires_at": "2099-01-01T00:00:00+00:00"}
    class Process:
        def poll(self): return None
        def terminate(self): pass
        def wait(self, **kw): pass
    def launch(args, **kw):
        commands.append(args)
        return Process()
    monkeypatch.setattr(mm, "_latchkey_json", grant)
    monkeypatch.setattr(mm, "_free_port", lambda: 12345)
    monkeypatch.setattr(mm, "_port_open", lambda port: True)
    monkeypatch.setattr(mm.subprocess, "Popen", launch)
    tunnel = mm.Tunnel(collector.key_path, "public-key", "agent-self", "agent-remote", "beta")
    assert tunnel.base_url() == "http://127.0.0.1:12345"
    assert requests == [("POST", "/workspaces/agent-remote/ssh", {"public_key": "public-key", "requester_workspace_id": "agent-self"})]
    assert "127.0.0.1:12345:127.0.0.1:8000" in commands[0] and commands[0][-1] == "fixture-user@fixture-host"
    tunnel.base_url()
    assert len(commands) == 1
    tunnel.stop()
    assert not tunnel.alive()
