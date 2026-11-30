"""Checks for the collector and the server, with no real machines involved."""

import json
from pathlib import Path

import pytest

from machine_apps import machines as machines_module
from machine_apps.machines import CONNECTING, NO_ACCESS, READY, Collector, Machine, ReachError, normalize_apps

ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 216 216" fill="none"><rect width="216" height="216" fill="#492222"/></svg>'


def _inventory(*apps: dict) -> dict:
    return {"apps": list(apps), "desktops": [], "clients": [], "workspace_name": "w", "is_preview": False}


def _app(name: str, share_url: str | None = None, **extra: object) -> dict:
    row = {"name": name, "display_name": name.title(), "label": f"{name}-abc123", "icon": ICON,
           "share_url": share_url, "is_running": True, "internal": False}
    row.update(extra)
    return row


@pytest.fixture
def collector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Collector:
    monkeypatch.setenv("MNGR_AGENT_ID", "agent-self")
    instance = Collector(tmp_path)
    # Never start real polling threads in these checks.
    monkeypatch.setattr(instance, "_spawn", lambda machine: setattr(machine, "started", True))
    return instance


def test_normalize_uses_share_link_and_falls_back_to_in_workspace_address() -> None:
    apps, icons = normalize_apps(_inventory(
        _app("notes", "https://notes-x.example.com/"),
        _app("draft", None),
        _app("system_interface", "https://si.example.com/", internal=True, is_running=False),
    ))
    assert [app["link"] for app in apps] == ["https://notes-x.example.com/", "http://draft-abc123.localhost/", "https://si.example.com/"]
    assert [app["shared"] for app in apps] == [True, False, True]
    assert apps[2]["internal"] is True and apps[2]["is_running"] is False
    # One icon shared by three apps is stored once.
    assert len(icons) == 1 and apps[0]["icon"] == apps[1]["icon"] in icons


def test_normalize_skips_rows_without_a_name() -> None:
    apps, _ = normalize_apps({"apps": [{"display_name": "nameless"}, "junk", _app("ok")]})
    assert [app["name"] for app in apps] == ["ok"]


def test_record_bumps_version_only_when_the_list_changes(collector: Collector) -> None:
    machine = Machine(id="agent-self", name="here", is_self=True)
    collector.machines["here"] = machine
    collector._record(machine, _inventory(_app("notes", "https://n/")))
    first = collector.version
    stamp = machine.fetched_at
    assert machine.status == READY and first > 0 and stamp

    collector._record(machine, _inventory(_app("notes", "https://n/")))
    assert collector.version == first, "an unchanged list must not wake every open page"

    collector._record(machine, _inventory(_app("notes", "https://n/"), _app("chat", "https://c/")))
    assert collector.version > first
    rows, icons, names = collector.changed_since(first)
    assert [row["name"] for row in rows] == ["here"] and len(rows[0]["apps"]) == 2
    assert set(icons) == {rows[0]["apps"][0]["icon"]} and names == ["here"]


def test_raw_record_keeps_untouched_inventory_and_its_source(collector: Collector) -> None:
    machine = Machine(id="agent-self", name="here", is_self=True)
    collector.machines["here"] = machine
    inventory = _inventory(_app("notes", "https://n/", launch_paths=[{"id": "open"}]))
    collector._record(machine, inventory)
    raw = collector.raw("here")
    assert raw is not None
    assert raw["inventory"] == inventory
    assert raw["workspace_id"] == "agent-self" and raw["source"].endswith("/api/inventory")


def test_failure_keeps_last_known_apps_and_reports_the_reason(collector: Collector) -> None:
    machine = Machine(id="agent-2", name="there", is_self=False)
    collector.machines["there"] = machine
    collector._record(machine, _inventory(_app("notes", "https://n/")))
    collector._fail(machine, ReachError("not permitted by the user", NO_ACCESS))
    public = machine.public()
    assert public["status"] == NO_ACCESS and "not permitted" in public["detail"]
    assert [app["name"] for app in public["apps"]] == ["notes"]


def test_state_survives_a_restart_and_shows_as_unconfirmed(collector: Collector, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(id="agent-2", name="there", is_self=False)
    collector.machines["there"] = machine
    collector.self_name = "here"
    collector._record(machine, _inventory(_app("notes", "https://n/")))
    collector._save()
    reloaded = Collector(tmp_path)
    snapshot = reloaded.snapshot()
    assert snapshot["self"] == "here"
    [row] = snapshot["machines"]
    assert row["name"] == "there" and row["status"] == CONNECTING and row["apps"][0]["link"] == "https://n/"
    assert row["apps"][0]["icon"] in snapshot["icons"]


def test_workspace_sync_keeps_running_machines_and_drops_stopped_ones(collector: Collector) -> None:
    collector._sync_workspaces([
        {"id": "agent-self", "name": "here", "state": "RUNNING"},
        {"id": "agent-2", "name": "there", "state": "RUNNING"},
        {"id": "agent-3", "name": "asleep", "state": "STOPPED"},
    ])
    snapshot = collector.snapshot()
    assert snapshot["self"] == "here"
    assert [(row["name"], row["self"]) for row in snapshot["machines"]] == [("here", True), ("there", False)]
    assert all(machine.started for machine in collector.machines.values())

    collector._sync_workspaces([{"id": "agent-self", "name": "here", "state": "RUNNING"}])
    assert [row["name"] for row in collector.snapshot()["machines"]] == ["here"]


def test_studio_refusal_is_reported_as_no_access(monkeypatch: pytest.MonkeyPatch) -> None:
    class Result:
        stdout = json.dumps({"error": "Request not permitted by the user"})

    monkeypatch.setattr(machines_module.subprocess, "run", lambda *args, **kwargs: Result())
    with pytest.raises(ReachError) as caught:
        machines_module.list_workspaces()
    assert caught.value.status == NO_ACCESS


def test_server_routes(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    from machine_apps import runner

    monkeypatch.setattr(runner, "collector", collector)
    machine = Machine(id="agent-self", name="here", is_self=True)
    collector.machines["here"] = machine
    collector.self_name = "here"
    collector._record(machine, _inventory(_app("notes", "https://notes-x.example.com/")))
    client = runner.app.test_client()

    state = client.get("/api/state").get_json()
    assert state["machines"][0]["apps"][0]["link"] == "https://notes-x.example.com/"

    page = client.get("/raw/here")
    assert page.status_code == 200 and b"notes-x.example.com" in page.data and b"/api/inventory" in page.data
    assert client.get("/raw/nowhere").status_code == 404
    assert client.post("/api/machines/here/check").get_json() == {"ok": True}

    stream = client.get("/api/events", buffered=False)
    chunks = stream.response
    assert next(chunks).startswith(b"retry:")
    first = next(chunks).decode()
    assert first.startswith("event: state\n")
    sent = json.loads(first.split("data: ", 1)[1])
    assert sent["self"] == "here" and sent["machines"][0]["name"] == "here" and sent["icons"]
    stream.close()


@pytest.mark.frontend
def test_page_carries_the_shell_script() -> None:
    from machine_apps import runner

    page = runner.app.test_client().get("/").data.decode()
    assert "connectToShell" in page and 'id="machines"' in page


@pytest.mark.frontend
def test_machine_picker_is_served_and_used() -> None:
    from machine_apps import runner

    client = runner.app.test_client()
    script = client.get("/assets/machine-picker.js")
    assert script.status_code == 200 and b"customElements.define('machine-picker'" in script.data
    page = client.get("/").data.decode()
    assert '<machine-picker id="machines"' in page and page.index("machine-picker.js") < page.index("app.js")


@pytest.mark.frontend
def test_qr_library_is_served_and_loaded_before_the_page_script() -> None:
    from machine_apps import runner

    client = runner.app.test_client()
    script = client.get("/assets/qrcode.js")
    assert script.status_code == 200 and b"createSvgTag" in script.data
    page = client.get("/").data.decode()
    assert 'id="qr-dialog"' in page and page.index("qrcode.js") < page.index("app.js")


def test_go_forwards_only_to_known_share_links(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    from machine_apps import runner

    monkeypatch.setattr(runner, "collector", collector)
    machine = Machine(id="agent-2", name="there", is_self=False)
    collector.machines["there"] = machine
    collector._record(machine, _inventory(_app("notes", "https://notes-x.example.com/"), _app("draft", None)))
    client = runner.app.test_client()

    forwarded = client.get("/go", query_string={"to": "https://notes-x.example.com/"})
    assert forwarded.status_code == 302 and forwarded.headers["Location"] == "https://notes-x.example.com/"
    for unknown in ["https://evil.example.com/", "https://notes-x.example.com/x", "http://draft-abc123.localhost/", ""]:
        assert client.get("/go", query_string={"to": unknown}).status_code == 404, unknown
