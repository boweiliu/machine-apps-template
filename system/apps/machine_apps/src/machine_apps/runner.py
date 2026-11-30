"""See every app on any of your Studio machines and copy its shareable link.

The collector (``machines.py``) keeps every running machine's app list warm in
the background; this server hands the page the last known lists at once and
then streams every change to it (``/api/events``).

- Persistent state goes under ``DATA_DIR`` (``MACHINE_APPS_DATA_DIR`` overrides
  it, so a throwaway instance can run on a copy; see the update-app skill).
- The listen port is ``PORT`` (``MACHINE_APPS_PORT`` overrides it).
"""

import html
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

from flask import Flask, Response, abort, jsonify, redirect, request, send_file
from werkzeug.serving import run_simple

from machine_apps.machines import OFFLINE, Collector, ReachError

DATA_DIR = Path(os.environ.get("MACHINE_APPS_DATA_DIR", "data/.apps/machine-apps"))
PORT = int(os.environ.get("MACHINE_APPS_PORT", "8513"))
ASSETS = Path(__file__).parent / "assets"

SHELL_STATIC_MODULES_DIR = Path("system/apps/system_interface/imbue/system_interface/static/_static")
SHELL_STATIC_MODULE_NAMES = ("app_contract.js", "context_menu.js")
SHELL_PAGE_SCRIPT = """<script type="module">
  import { connectToShell } from "/_static/app_contract.js";
  import { installElementContextMenu } from "/_static/context_menu.js";
  let handshake = null;
  const connection = connectToShell({
    onHandshake: (received) => {
      handshake = received;
      connection.location(location.pathname + location.search, document.title);
    },
  });
  installElementContextMenu({ connection, handshake: () => handshake });
</script>"""

# How often an open page gets a freshness tick (and a keepalive) when nothing changed.
FRESH_TICK_SECONDS = 5.0

app = Flask("machine_apps", static_folder=None)
collector = Collector(DATA_DIR)


def _event(name: str, data: object) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


@app.route("/")
def index() -> Response:
    page = (ASSETS / "index.html").read_text()
    return Response(page.replace("__SHELL__", SHELL_PAGE_SCRIPT), mimetype="text/html")


@app.route("/assets/<basename>")
def asset(basename: str) -> Response:
    if basename not in {"app.css", "app.js", "machine-picker.js", "qrcode.js"}:
        abort(404)
    return send_file(ASSETS / basename, mimetype="text/css" if basename.endswith(".css") else "text/javascript")


@app.route("/api/state")
def state() -> Response:
    return jsonify(collector.snapshot())


@app.route("/api/events")
def events() -> Response:
    def stream() -> Iterator[str]:
        snapshot = collector.snapshot()
        seen = snapshot.pop("version")
        sent_icons = set(snapshot["icons"])
        sent_externals = snapshot["externals"]["version"]
        yield "retry: 2000\n\n"
        yield _event("state", snapshot)
        last_tick = time.monotonic()
        while True:
            version = collector.wait_for_change(seen, FRESH_TICK_SECONDS)
            if version > seen:
                rows, icons, names = collector.changed_since(seen)
                seen = version
                fresh_icons = {digest: svg for digest, svg in icons.items() if digest not in sent_icons}
                sent_icons.update(fresh_icons)
                yield _event("machines", {"machines": rows, "icons": fresh_icons, "names": names})
                current = collector.externals.snapshot()
                if current["version"] != sent_externals:
                    sent_externals = current["version"]
                    yield _event("externals", current)
            if time.monotonic() - last_tick >= FRESH_TICK_SECONDS:
                last_tick = time.monotonic()
                yield _event("fresh", collector.freshness())

    return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/machines/<machine>/check", methods=["POST"])
def check_now(machine: str) -> Response:
    collector.poke(machine)
    return jsonify({"ok": True})


def _problem(error: ReachError) -> tuple[Response, int]:
    return jsonify({"error": error.detail}), 502 if error.status == OFFLINE else 400


@app.route("/api/externals")
def externals_list() -> Response:
    return jsonify(collector.externals.snapshot())


@app.route("/api/externals", methods=["POST"])
def externals_add() -> Response | tuple[Response, int]:
    """Save every web address in the pasted text. On a machine that follows another, that machine keeps it."""
    body = request.get_json(silent=True) if request.is_json else None
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        return jsonify({"error": "Paste a link to save."}), 400
    if collector.externals.master:
        try:
            return jsonify(collector.call_master("POST", "/api/externals", {"text": text}))
        except ReachError as error:
            return _problem(error)
    result = collector.externals.add_text(text)
    result["links"] = collector.externals.snapshot()["links"]
    return jsonify(result)


@app.route("/api/externals/<link_id>", methods=["DELETE"])
def externals_remove(link_id: str) -> Response | tuple[Response, int]:
    if collector.externals.master:
        try:
            return jsonify(collector.call_master("DELETE", f"/api/externals/{link_id}"))
        except ReachError as error:
            return _problem(error)
    removed = collector.externals.remove(link_id)
    links = collector.externals.snapshot()["links"]
    if removed is None:
        return jsonify({"error": "That link isn't saved any more.", "links": links}), 404
    return jsonify({"removed": removed, "links": links})


@app.route("/api/externals/<link_id>", methods=["PATCH"])
def externals_rename(link_id: str) -> Response | tuple[Response, int]:
    """Give a saved link a name of the person's own; an empty name puts back the one read from its address."""
    body = request.get_json(silent=True) if request.is_json else None
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str):
        return jsonify({"error": "Type a name for this link."}), 400
    if collector.externals.master:
        try:
            return jsonify(collector.call_master("PATCH", f"/api/externals/{link_id}", {"name": name}))
        except ReachError as error:
            return _problem(error)
    renamed = collector.externals.rename(link_id, name)
    links = collector.externals.snapshot()["links"]
    if renamed is None:
        return jsonify({"error": "That link isn't saved any more.", "links": links}), 404
    return jsonify({"renamed": renamed, "links": links})


@app.route("/go")
def go() -> Response:
    """Forward the browser to one app's share link.

    The Imbue Studio desktop app opens a workspace's own app addresses as windows,
    never in the computer's browser, but it does send another workspace's address
    there. So a machine's "new tab" for its own app points here, on another
    machine, and this page forwards on. Only links to apps this collector knows
    are followed, so it is never an open redirect.
    """
    target = request.args.get("to", "")
    if not collector.knows_link(target):
        abort(404)
    return redirect(target, 302)


def _raw_page(title: str, facts: list[tuple[str, str]], data: object) -> Response:
    rows = "".join(f"<dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd>" for label, value in facts)
    pretty = html.escape(json.dumps(data, indent=2))
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
<style>body{{margin:0;padding:16px;font:14px/1.45 ui-sans-serif,system-ui,sans-serif;background:#faf8f5;color:#1d1b19}}
dl{{display:grid;grid-template-columns:max-content 1fr;gap:4px 12px;margin:0 0 14px}}dt{{color:#625c55}}dd{{margin:0;font-family:ui-monospace,Menlo,monospace;overflow-wrap:anywhere}}
pre{{margin:0;padding:12px;background:#fff;border:1px solid #ded9d1;border-radius:8px;overflow:auto;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}}</style></head>
<body><h1 style="font-size:17px;margin:0 0 10px">{html.escape(title)}</h1>
<dl>{rows}</dl>
<pre>{pretty}</pre>{SHELL_PAGE_SCRIPT}</body></html>"""
    return Response(page, mimetype="text/html")


@app.route("/raw/<machine>")
def raw(machine: str) -> Response:
    record = collector.raw(machine)
    if record is None:
        abort(404)
    return _raw_page(f"Raw app list: {machine}", [
        ("Machine", f"{record.get('machine')} ({record.get('workspace_id')})"),
        ("Read from", str(record.get("source"))),
        ("Read at", str(record.get("fetched_at"))),
    ], record.get("inventory"))


@app.route("/external/raw")
def external_raw() -> Response:
    record = collector.externals.raw()
    return _raw_page("Raw saved links", [("Kept on", record["kept_on"])], {"links": record["links"]})


@app.route("/_static/<basename>")
def shell_module(basename: str) -> Response:
    if basename not in SHELL_STATIC_MODULE_NAMES:
        abort(404)
    module_path = SHELL_STATIC_MODULES_DIR / basename
    if not module_path.is_file():
        abort(404)
    return send_file(module_path.absolute(), mimetype="text/javascript")


@app.route("/health")
def health() -> Response:
    return Response('{"status": "ok"}', mimetype="application/json")


def main() -> None:
    collector.start()
    run_simple("127.0.0.1", PORT, app, threaded=True, use_reloader=False, use_debugger=False)


if __name__ == "__main__":
    main()
