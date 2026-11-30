"""Links to other people's Studio apps, pasted in and kept for quick access.

A pasted link is turned into a small record (name, address, when it was added)
and kept newest first in ``externals.json`` under the app's data directory.
A link the person renamed also carries ``custom_name``, which is what it is shown as.

One machine keeps the real list. On every other machine ``mirror.json`` names
that machine; this store then follows it (the collector copies its list in) and
the server hands additions and removals to it instead of changing the local copy.
"""

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

MAX_LINKS = 500
MAX_TEXT_CHARS = 20_000
MAX_LINK_CHARS = 2000
MAX_NAME_CHARS = 120

# A web address with its scheme, or a bare host (``app-x1y2z3w4.<workspace>.<account>.us1.personal-imbue.com``,
# as copied out of an address bar) with an optional port and path. A bare host needs three or more labels or a
# common top-level name, so file names and abbreviations in pasted prose (``notes.md``, ``e.g.``) are not links;
# the look-behind keeps an email address, or the tail of a longer address, from passing for one.
COMMON_TLDS = "com|org|net|io|ai|dev|app|co|me|us|so|xyz"
URL_PATTERN = re.compile(
    r"https?://[^\s<>\"'`]+"
    r"|(?<![\w@./:-])(?:(?:[a-z0-9_-]+\.){2,}[a-z]{2,}|[a-z0-9_-]+\.(?:" + COMMON_TLDS + r"))\b(?::\d+)?(?:/[^\s<>\"'`]*)?",
    re.IGNORECASE,
)
SCHEME = re.compile(r"https?://", re.IGNORECASE)
# What a pasted address commonly drags along: the sentence's or markdown's closing marks.
TRAILING_MARKS = ".,;:!?)]}"
# Studio's own addresses put an underscore in the first label (``system_interface-a1b2c3d4``).
HOST_PATTERN = re.compile(r"[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?")
# <app>-<8 characters>, the first part of a Studio share link's address.
SHARE_LABEL = re.compile(r"(?P<name>[a-z0-9][a-z0-9_-]*?)-[a-z0-9]{8}")
HEX32 = re.compile(r"[0-9a-f]{32}")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_urls(text: str) -> list[str]:
    """Every web address in ``text``, in order, without the punctuation around it; a bare host gets ``https://``."""
    found = []
    for match in URL_PATTERN.findall(text[:MAX_TEXT_CHARS]):
        address = match.rstrip(TRAILING_MARKS)
        if address:
            found.append(address if SCHEME.match(address) else "https://" + address)
    return found


def clean_name(value: object) -> str:
    """A name the person typed, on one line and trimmed; empty when there is none."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:MAX_NAME_CHARS]


def make_link(address: str, added_at: str | None = None, custom_name: object = None) -> dict | None:
    """The record for one address, or None when it is not a plain web address."""
    if len(address) > MAX_LINK_CHARS:
        return None
    try:
        parts = urlsplit(address.strip())
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not HOST_PATTERN.fullmatch(host):
        return None
    # An address with a name and password in it is never a share link; do not keep one.
    if parts.username is not None or parts.password is not None:
        return None
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    link = urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, parts.fragment))
    # The part after # is where the page is looking, not which page it is.
    identity = urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))
    labels = host.split(".")
    share = SHARE_LABEL.fullmatch(labels[0])
    studio = bool(share) and len(labels) > 2 and bool(HEX32.fullmatch(labels[1]))
    name = share.group("name") if studio and share else host
    record = {
        "id": hashlib.sha1(identity.encode()).hexdigest()[:12],
        "link": link,
        "name": name,
        "display_name": re.sub(r"[-_]+", " ", name).title() if studio else host,
        "workspace": labels[1][:8] if studio else "",
        "added_at": added_at or now_iso(),
    }
    chosen = clean_name(custom_name)
    if chosen:
        record["custom_name"] = chosen
        record["display_name"] = chosen
    return record


def link_from_row(row: object) -> dict | None:
    """The record for a saved row (address, when added, the person's name for it), rebuilt rather than trusted."""
    address = row.get("link") if isinstance(row, dict) else None
    if not isinstance(address, str):
        return None
    return make_link(address, str(row.get("added_at") or "") or None, row.get("custom_name"))


class ExternalStore:
    def __init__(self, data_dir: Path, on_change: Callable[[], None] = lambda: None) -> None:
        self.path = data_dir / "externals.json"
        self.mirror_path = data_dir / "mirror.json"
        self.on_change = on_change
        self.lock = threading.Lock()
        self.links: list[dict] = []
        self.version = 0
        self.master = self._read_master()
        self._load()

    # ---- the machine that keeps the real list ----------------------------------

    def _read_master(self) -> dict | None:
        try:
            record = json.loads(self.mirror_path.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(record, dict) or not record.get("source_id") or not record.get("source"):
            return None
        return {
            "id": str(record["source_id"]), "name": str(record["source"]),
            "port": int(record.get("port") or 8513), "status": "connecting", "detail": "",
        }

    def set_master_status(self, status: str, detail: str = "") -> None:
        with self.lock:
            if not self.master or (self.master["status"], self.master["detail"]) == (status, detail):
                return
            self.master["status"], self.master["detail"] = status, detail
            self.version += 1
        self.on_change()

    # ---- reading ---------------------------------------------------------------

    def snapshot(self) -> dict:
        with self.lock:
            return {"links": list(self.links), "master": dict(self.master) if self.master else None, "version": self.version}

    def raw(self) -> dict:
        with self.lock:
            return {"links": list(self.links), "kept_on": self.master["name"] if self.master else "this machine"}

    # ---- changing --------------------------------------------------------------

    def add_text(self, text: str) -> dict:
        """Keep every web address found in ``text``. Says which were new and which were already here."""
        added: list[dict] = []
        existing: list[dict] = []
        rejected = 0
        with self.lock:
            known = {row["id"]: row for row in self.links}
            for address in extract_urls(text):
                link = make_link(address)
                if link is None:
                    rejected += 1
                elif link["id"] in known:
                    existing.append(known[link["id"]])
                elif len(known) >= MAX_LINKS:
                    rejected += 1
                else:
                    known[link["id"]] = link
                    added.append(link)
                    self.links.insert(0, link)
            if added:
                self._commit()
        if added:
            self.on_change()
        return {"added": added, "existing": existing, "rejected": rejected}

    def remove(self, link_id: str) -> dict | None:
        with self.lock:
            for index, row in enumerate(self.links):
                if row["id"] == link_id:
                    removed = self.links.pop(index)
                    self._commit()
                    break
            else:
                return None
        self.on_change()
        return removed

    def rename(self, link_id: str, name: object) -> dict | None:
        """Show the link as ``name``; an empty name goes back to the one read from its address."""
        with self.lock:
            for index, row in enumerate(self.links):
                if row["id"] == link_id:
                    renamed = make_link(row["link"], row["added_at"], name)
                    if renamed is None:
                        return None
                    self.links[index] = renamed
                    self._commit()
                    break
            else:
                return None
        self.on_change()
        return renamed

    def follow(self, links: object) -> bool:
        """Become a copy of the master's list. Anything unreadable is dropped, not trusted."""
        if not isinstance(links, list):
            return False
        clean: list[dict] = []
        seen: set[str] = set()
        for row in links[:MAX_LINKS]:
            link = link_from_row(row)
            if link and link["id"] not in seen:
                seen.add(link["id"])
                clean.append(link)
        with self.lock:
            if clean == self.links:
                return False
            self.links = clean
            self._commit()
        self.on_change()
        return True

    # ---- saved copy ------------------------------------------------------------

    def _commit(self) -> None:
        """Caller holds the lock."""
        self.version += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"links": self.links}, indent=2) + "\n")
        temporary.replace(self.path)

    def _load(self) -> None:
        try:
            text = self.path.read_text()
        except OSError:
            return
        try:
            rows = json.loads(text)["links"]
            if not isinstance(rows, list):
                raise ValueError("links is not a list")
        except (ValueError, KeyError, TypeError):
            # Unreadable: set it aside rather than let the next save overwrite what is in it.
            self.path.replace(self.path.with_name(f"externals.unreadable-{int(time.time())}.json"))
            return
        for row in rows:
            link = link_from_row(row)
            if link and all(link["id"] != kept["id"] for kept in self.links):
                self.links.append(link)
