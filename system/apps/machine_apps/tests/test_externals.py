"""Saved links from other workspaces: reading pasted text, keeping the list, and following another machine's list."""
import json
import threading
from pathlib import Path

import pytest
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from machine_apps import machines as mm
from machine_apps import runner
from machine_apps.externals import ExternalStore, extract_urls, make_link
from machine_apps.machines import Collector, Machine

SHARED = "https://sample-survey-review-abcd1234.aaaa1111aaaa1111aaaa1111aaaa1111.bbbb2222bbbb2222bbbb2222bbbb2222.us1.personal-imbue.com/"
OTHER = "https://notes-abcd1234.11111111111111111111111111111111.22222222222222222222222222222222.us1.personal-imbue.com/"


# ---- reading pasted text -------------------------------------------------------

def test_a_studio_share_link_gets_its_app_name_and_workspace():
    link = make_link(SHARED)
    assert link["link"] == SHARED
    assert (link["name"], link["display_name"], link["workspace"]) == ("sample-survey-review", "Sample Survey Review", "aaaa1111")
    assert len(link["id"]) == 12 and link["added_at"].endswith("Z")


def test_a_link_that_is_not_a_studio_share_link_is_kept_under_its_host():
    link = make_link("HTTPS://Docs.Example.com:8443/a/b?x=1#top")
    assert link["link"] == "https://docs.example.com:8443/a/b?x=1#top"
    assert (link["name"], link["display_name"], link["workspace"]) == ("docs.example.com", "docs.example.com", "")


def test_the_part_after_the_hash_does_not_make_a_different_link():
    assert make_link(SHARED)["id"] == make_link(SHARED + "#page-2")["id"] != make_link(SHARED + "other")["id"]


@pytest.mark.parametrize("address", [
    "javascript:alert(1)", "ftp://example.com/file", "file:///etc/passwd", "https://", "https://user:pw@example.com/",
    "https://user@example.com/", "https://exa mple.com/", "https://example.com:notaport/", "https://example.com/" + "a" * 2100, "notalink",
])
def test_anything_but_a_plain_web_address_is_refused(address):
    assert make_link(address) is None


def test_addresses_are_found_in_prose_without_their_punctuation():
    text = f"Here you go: {SHARED}. Also (see {OTHER}) and [md]({SHARED}x), <https://a.example.com/p>, \"https://b.example.com/q\"!"
    assert extract_urls(text) == [SHARED, OTHER, SHARED + "x", "https://a.example.com/p", "https://b.example.com/q"]
    assert extract_urls("nothing to see here") == []


BARE = "system_interface-efgh5678.cccc3333cccc3333cccc3333cccc3333.dddd4444dddd4444dddd4444dddd4444.us1.personal-imbue.com"


def test_a_bare_studio_address_with_an_underscore_is_read_as_https():
    assert extract_urls(BARE) == ["https://" + BARE]
    link = make_link("https://" + BARE)
    assert (link["link"], link["name"], link["display_name"], link["workspace"]) == (
        f"https://{BARE}/", "system_interface", "System Interface", "cccc3333")


def test_bare_hosts_are_found_in_prose_but_file_names_and_emails_are_not():
    text = f"try {BARE}/page?x=1, docs.example.com:8443/a and example.com. Not notes.md, e.g. this, or me@mail.example.com."
    assert extract_urls(text) == [f"https://{BARE}/page?x=1", "https://docs.example.com:8443/a", "https://example.com"]
    # An address with its scheme is still taken whole, not re-read from its middle.
    assert extract_urls(f"{SHARED}x.example.com") == [SHARED + "x.example.com"]

# ---- the saved list ------------------------------------------------------------

def test_links_are_kept_newest_first_without_duplicates_and_survive_a_restart(tmp_path):
    store = ExternalStore(tmp_path)
    first = store.add_text(SHARED)
    second = store.add_text(f"{OTHER} and again {SHARED}")
    assert [row["name"] for row in first["added"]] == ["sample-survey-review"]
    assert [row["name"] for row in second["added"]] == ["notes"] and len(second["existing"]) == 1
    assert [row["name"] for row in store.snapshot()["links"]] == ["notes", "sample-survey-review"]
    again = ExternalStore(tmp_path)
    assert again.snapshot()["links"] == store.snapshot()["links"]
    assert json.loads((tmp_path / "externals.json").read_text())["links"][1]["link"] == SHARED


def test_nothing_found_changes_nothing(tmp_path):
    store = ExternalStore(tmp_path)
    assert store.add_text("no links, only words") == {"added": [], "existing": [], "rejected": 0}
    assert store.add_text("javascript:alert(1) https://u:p@example.com/")["rejected"] == 1
    assert store.version == 0 and not (tmp_path / "externals.json").exists()


def test_a_link_can_be_removed_once(tmp_path):
    store = ExternalStore(tmp_path)
    [added] = store.add_text(SHARED)["added"]
    assert store.remove(added["id"])["link"] == SHARED
    assert store.remove(added["id"]) is None
    assert store.snapshot()["links"] == [] and json.loads((tmp_path / "externals.json").read_text()) == {"links": []}


def test_the_list_stops_growing_at_its_limit(tmp_path, monkeypatch):
    monkeypatch.setattr("machine_apps.externals.MAX_LINKS", 2)
    store = ExternalStore(tmp_path)
    result = store.add_text("https://a.example.com/ https://b.example.com/ https://c.example.com/")
    assert len(result["added"]) == 2 and result["rejected"] == 1


def test_an_unreadable_saved_file_is_set_aside_not_overwritten(tmp_path):
    (tmp_path / "externals.json").write_text("{not json")
    store = ExternalStore(tmp_path)
    assert store.snapshot()["links"] == []
    [kept] = tmp_path.glob("externals.unreadable-*.json")
    assert kept.read_text() == "{not json"
    store.add_text(SHARED)
    assert json.loads((tmp_path / "externals.json").read_text())["links"][0]["link"] == SHARED


def test_changes_wake_listeners_only_when_something_changed(tmp_path):
    woke = []
    store = ExternalStore(tmp_path, on_change=lambda: woke.append(1))
    store.add_text(SHARED)
    store.add_text(SHARED)
    store.add_text("nothing")
    assert len(woke) == 1
    store.remove(store.snapshot()["links"][0]["id"])
    assert len(woke) == 2


# ---- following another machine -------------------------------------------------

def write_mirror(path, source_id="agent-master"):
    (path / "mirror.json").write_text(json.dumps({"source": "master-box", "source_id": source_id}))


def test_a_copy_replaces_its_list_and_drops_whatever_is_not_a_plain_link(tmp_path):
    write_mirror(tmp_path)
    store = ExternalStore(tmp_path)
    assert store.master["name"] == "master-box" and store.master["port"] == 8513
    rows = [{"link": SHARED, "added_at": "2026-10-01T00:00:00Z"}, {"link": "javascript:alert(1)"}, "junk", {"link": SHARED}, {"nolink": 1}]
    assert store.follow(rows) is True
    [only] = store.snapshot()["links"]
    assert only["link"] == SHARED and only["added_at"] == "2026-10-01T00:00:00Z"
    assert store.follow(rows) is False
    assert store.follow("not a list") is False
    assert ExternalStore(tmp_path).snapshot()["links"] == [only]


def test_a_mirror_file_that_names_this_machine_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("MNGR_AGENT_ID", "agent-master")
    write_mirror(tmp_path)
    assert Collector(tmp_path).externals.master is None


def test_a_broken_mirror_file_means_this_machine_keeps_its_own_list(tmp_path):
    (tmp_path / "mirror.json").write_text('{"source": "x"}')
    assert ExternalStore(tmp_path).master is None
    (tmp_path / "mirror.json").write_text("garbage")
    assert ExternalStore(tmp_path).master is None


def test_a_renamed_link_keeps_its_name_across_restarts_and_can_go_back(tmp_path):
    store = ExternalStore(tmp_path)
    [added] = store.add_text(SHARED)["added"]
    renamed = store.rename(added["id"], "  team   analytics box ")
    assert (renamed["display_name"], renamed["custom_name"], renamed["id"]) == ("team analytics box", "team analytics box", added["id"])
    assert renamed["added_at"] == added["added_at"] and renamed["name"] == "sample-survey-review"
    assert ExternalStore(tmp_path).snapshot()["links"] == [renamed]
    # Pasting the same link again does not undo the name.
    assert store.add_text(SHARED)["existing"] == [renamed]
    back = store.rename(added["id"], "   ")
    assert back == added and "custom_name" not in back
    assert store.rename("nope", "x") is None


def test_a_long_name_is_cut_short(tmp_path):
    store = ExternalStore(tmp_path)
    [added] = store.add_text(SHARED)["added"]
    assert len(store.rename(added["id"], "x" * 500)["display_name"]) == 120


def test_a_copy_keeps_the_names_the_master_gave(tmp_path):
    write_mirror(tmp_path)
    store = ExternalStore(tmp_path)
    store.follow([{"link": SHARED, "added_at": "2026-10-01T00:00:00Z", "custom_name": "Survey box"}, {"link": OTHER, "custom_name": 7}])
    rows = store.snapshot()["links"]
    assert [row["display_name"] for row in rows] == ["Survey box", "Notes"] and "custom_name" not in rows[1]


# ---- the server ----------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MNGR_AGENT_ID", "agent-self")
    monkeypatch.setattr(runner, "collector", Collector(tmp_path))
    return runner.app.test_client()


def test_posting_text_saves_its_links_and_returns_the_list(client):
    answer = client.post("/api/externals", json={"text": f"look: {SHARED}"}).get_json()
    assert [row["display_name"] for row in answer["added"]] == ["Sample Survey Review"]
    assert answer["links"] == client.get("/api/externals").get_json()["links"] == [answer["added"][0]]
    again = client.post("/api/externals", json={"text": SHARED}).get_json()
    assert again["added"] == [] and again["existing"] == answer["added"]
    assert client.get("/api/state").get_json()["externals"]["links"] == answer["links"]


@pytest.mark.parametrize("kwargs", [{"json": {}}, {"json": {"text": "  "}}, {"json": {"text": 5}}, {"data": "text=" + SHARED}, {"json": ["x"]}])
def test_bad_posts_are_refused_and_change_nothing(client, kwargs):
    response = client.post("/api/externals", **kwargs)
    assert response.status_code == 400 and response.get_json()["error"]
    assert client.get("/api/externals").get_json()["links"] == []


def test_deleting_removes_the_link_and_says_so_when_it_is_gone(client):
    [added] = client.post("/api/externals", json={"text": SHARED}).get_json()["added"]
    removed = client.delete(f"/api/externals/{added['id']}").get_json()
    assert removed == {"removed": added, "links": []}
    gone = client.delete(f"/api/externals/{added['id']}")
    assert gone.status_code == 404 and gone.get_json()["links"] == []


def test_renaming_over_the_api_and_clearing_it(client):
    [added] = client.post("/api/externals", json={"text": SHARED}).get_json()["added"]
    answer = client.patch(f"/api/externals/{added['id']}", json={"name": "team analytics box"}).get_json()
    assert answer["renamed"]["display_name"] == "team analytics box"
    assert answer["links"] == client.get("/api/externals").get_json()["links"] == [answer["renamed"]]
    cleared = client.patch(f"/api/externals/{added['id']}", json={"name": ""}).get_json()
    assert cleared["renamed"] == added
    assert client.patch(f"/api/externals/{added['id']}", json={}).status_code == 400
    assert client.patch("/api/externals/nope", json={"name": "x"}).status_code == 404


def test_the_raw_view_shows_the_saved_records(client):
    client.post("/api/externals", json={"text": SHARED})
    page = client.get("/external/raw").get_data(as_text=True)
    assert "Raw saved links" in page and "this machine" in page and "sample-survey-review" in page


def test_the_stream_announces_a_change_to_the_list(client, monkeypatch):
    monkeypatch.setattr(runner, "FRESH_TICK_SECONDS", 0)
    response = client.get("/api/events", buffered=False)
    stream = iter(response.response)
    assert next(stream).startswith(b"retry:")
    first = next(stream).decode()
    assert first.startswith("event: state") and json.loads(first.split("data: ", 1)[1])["externals"]["links"] == []
    runner.collector.externals.add_text(SHARED)
    seen = {}
    while "externals" not in seen:
        name, data = next(stream).decode().strip().split("\ndata: ", 1)
        seen[name.removeprefix("event: ")] = json.loads(data)
    assert seen["externals"]["links"][0]["link"] == SHARED
    response.close()


# ---- a machine that follows hands changes to the machine that keeps the list ----

@pytest.fixture
def master(tmp_path):
    """A stand-in for the other machine's copy of this app, speaking the same wire shapes."""
    store = ExternalStore(tmp_path / "master")
    fake = Flask("master")

    @fake.route("/api/externals")
    def listing():
        return jsonify(store.snapshot())

    @fake.route("/api/externals", methods=["POST"])
    def add():
        text = (request.get_json(silent=True) or {}).get("text")
        if not isinstance(text, str) or not text.strip():
            return jsonify({"error": "Paste a link to save."}), 400
        return jsonify({**store.add_text(text), "links": store.snapshot()["links"]})

    @fake.route("/api/externals/<link_id>", methods=["DELETE"])
    def remove(link_id):
        removed = store.remove(link_id)
        if removed is None:
            return jsonify({"error": "That link isn't saved any more.", "links": store.snapshot()["links"]}), 404
        return jsonify({"removed": removed, "links": store.snapshot()["links"]})

    @fake.route("/api/externals/<link_id>", methods=["PATCH"])
    def rename(link_id):
        renamed = store.rename(link_id, (request.get_json(silent=True) or {}).get("name"))
        if renamed is None:
            return jsonify({"error": "That link isn't saved any more.", "links": store.snapshot()["links"]}), 404
        return jsonify({"renamed": renamed, "links": store.snapshot()["links"]})

    server = make_server("127.0.0.1", 0, fake, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield store, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)


class FakeTunnel:
    def __init__(self, url):
        self.url = url

    def app_url(self):
        return self.url


@pytest.fixture
def follower(tmp_path, monkeypatch, master):
    monkeypatch.setenv("MNGR_AGENT_ID", "agent-self")
    data = tmp_path / "follower_data"
    data.mkdir()
    write_mirror(data)
    collector = Collector(data)
    collector.master_tunnel = FakeTunnel(master[1])
    monkeypatch.setattr(runner, "collector", collector)
    return collector, runner.app.test_client(), master[0]


def test_an_addition_on_a_follower_is_kept_by_the_master_and_shown_here(follower):
    collector, client, master_store = follower
    answer = client.post("/api/externals", json={"text": SHARED}).get_json()
    assert [row["link"] for row in master_store.snapshot()["links"]] == [SHARED]
    assert answer["links"] == collector.externals.snapshot()["links"] == master_store.snapshot()["links"]
    assert json.loads((collector.data_dir / "externals.json").read_text())["links"][0]["link"] == SHARED


def test_a_removal_on_a_follower_removes_it_from_the_master(follower):
    collector, client, master_store = follower
    [added] = client.post("/api/externals", json={"text": SHARED}).get_json()["added"]
    assert client.delete(f"/api/externals/{added['id']}").get_json()["links"] == []
    assert master_store.snapshot()["links"] == collector.externals.snapshot()["links"] == []
    refused = client.delete(f"/api/externals/{added['id']}")
    assert refused.status_code == 400 and "isn't saved" in refused.get_json()["error"]


def test_a_rename_on_a_follower_is_kept_by_the_master(follower):
    collector, client, master_store = follower
    [added] = client.post("/api/externals", json={"text": SHARED}).get_json()["added"]
    answer = client.patch(f"/api/externals/{added['id']}", json={"name": "Survey box"}).get_json()
    assert [row["display_name"] for row in master_store.snapshot()["links"]] == ["Survey box"]
    assert answer["links"] == collector.externals.snapshot()["links"] == master_store.snapshot()["links"]


def test_the_master_refusing_a_paste_reaches_the_page(follower):
    _, client, _ = follower
    response = client.post("/api/externals", json={"text": "  "})
    assert response.status_code == 400


def test_nothing_is_kept_locally_when_the_master_cannot_be_reached(follower):
    collector, client, master_store = follower
    collector.master_tunnel = FakeTunnel(None)
    response = client.post("/api/externals", json={"text": SHARED})
    assert response.status_code == 502 and "master-box" in response.get_json()["error"]
    collector.master_tunnel = FakeTunnel("http://127.0.0.1:9")
    response = client.post("/api/externals", json={"text": SHARED})
    assert response.status_code == 502
    assert collector.externals.snapshot()["links"] == master_store.snapshot()["links"] == []


def test_the_follower_copies_the_masters_list_and_reports_when_it_cannot(follower):
    collector, _, master_store = follower
    master_store.add_text(f"{SHARED} {OTHER}")
    collector._pull_externals(collector.master_tunnel, "master-box")
    assert collector.externals.snapshot()["links"] == master_store.snapshot()["links"]
    assert collector.externals.snapshot()["master"]["status"] == mm.READY
    collector.master_tunnel = FakeTunnel(None)
    collector._pull_externals(collector.master_tunnel, "master-box")
    state = collector.snapshot()["externals"]
    assert state["master"]["status"] == mm.OFFLINE and "master-box" in state["master"]["detail"]
    assert len(state["links"]) == 2


def test_an_old_master_without_the_list_is_reported_not_copied(follower, monkeypatch):
    collector, _, _ = follower
    collector.externals.follow([{"link": SHARED}])
    monkeypatch.setattr(mm, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(mm.HTTPError("u", 404, "no", {}, None)))
    collector._pull_externals(collector.master_tunnel, "master-box")
    assert collector.externals.master["status"] == mm.ERROR
    assert len(collector.externals.snapshot()["links"]) == 1


@pytest.fixture
def inventory_fixture():
    return json.loads((Path(__file__).parent / "fixtures" / "inventory.json").read_text())


def test_only_the_machine_that_keeps_the_list_is_tunnelled_to_for_it(follower, inventory_fixture, monkeypatch):
    collector, _, master_store = follower
    master_store.add_text(SHARED)
    url = collector.master_tunnel.url
    collector.master_tunnel = None
    built, released = [], []

    class Tunnel:
        def __init__(self, *args, **kwargs):
            built.append((args[3], kwargs))

        def base_url(self):
            return "http://127.0.0.1:1"

        def app_url(self):
            return url

        def stop(self):
            released.append(collector.master_tunnel is self)

    monkeypatch.setattr(mm, "Tunnel", Tunnel)
    monkeypatch.setattr(mm, "fetch_inventory", lambda base, **kw: inventory_fixture)
    monkeypatch.setattr(collector, "public_key", lambda: "public")
    monkeypatch.setattr(collector, "_save_soon", lambda: None)
    for machine_id, name in [("agent-master", "master-box"), ("agent-other", "other-box")]:
        machine = Machine(id=machine_id, name=name, is_self=False)

        class Wake:
            def wait(self, delay, machine=machine):
                machine.stopped = True

            def clear(self):
                pass

        machine.wake = Wake()
        collector.machines[name] = machine
        collector._remote_loop(machine)
    assert built == [("agent-master", {"app_port": 8513}), ("agent-other", {})]
    assert released == [True, False]  # known as the master's tunnel while it ran, forgotten when it stopped
    assert collector.master_tunnel is None
    assert [row["link"] for row in collector.externals.snapshot()["links"]] == [SHARED]
    assert collector.externals.master["status"] == mm.READY


def test_the_tunnel_also_forwards_the_other_machines_copy_of_this_app(tmp_path, monkeypatch):
    commands = []
    ports = iter([4001, 4002])

    class Process:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, **kw):
            pass

    monkeypatch.setattr(mm, "_latchkey_json", lambda *a: {"host": "h", "port": 22, "user": "u", "expires_at": "2099-01-01T00:00:00+00:00"})
    monkeypatch.setattr(mm, "_free_port", lambda: next(ports))
    monkeypatch.setattr(mm, "_port_open", lambda port: True)
    monkeypatch.setattr(mm.subprocess, "Popen", lambda args, **kw: commands.append(args) or Process())
    tunnel = mm.Tunnel(tmp_path / "key", "pub", "agent-self", "agent-master", "master-box", app_port=8513)
    assert tunnel.app_url() is None  # nothing is open yet
    assert tunnel.base_url() == "http://127.0.0.1:4001"
    assert tunnel.app_url() == "http://127.0.0.1:4002"
    assert "127.0.0.1:4001:127.0.0.1:8000" in commands[0] and "127.0.0.1:4002:127.0.0.1:8513" in commands[0]
    tunnel.stop()
    assert tunnel.app_url() is None
    plain = mm.Tunnel(tmp_path / "key", "pub", "agent-self", "agent-other", "other-box")
    assert plain.app_url() is None
