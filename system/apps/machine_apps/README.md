# Machine Apps

See every app on any of your Imbue Studio workspaces, open it on your phone or in a new tab, copy its shareable link, or scan its QR code.

Each workspace's shell already lists its apps and their share links (`GET /api/inventory` on loopback port 8000, the same inventory `workspace-layout list` prints). Machine Apps reads that list on its own workspace every few seconds and, for every other running workspace you grant access to, holds a short-lived SSH tunnel to that workspace's shell port (brokered through Imbue Studio). Nothing needs to be installed on the other workspaces.

The page paints immediately from cached lists (browser storage, then the server's saved state) and streams updates live over SSE. Switching to a workspace triggers a fresh poll right away.

The page opens on **this workspace**, named by its own shell: the `workspace_name` that
workspace's `GET /api/inventory` reports is what the picker shows, so a workspace Studio's
list does not mention (a bottled one, or a list that has not caught up) still appears, first
in the list, marked "this machine". Studio's list fills the name in only until the workspace's
own shell has answered, and that answer wins. Only a workspace the user picks (or a
`?machine=` in the address) moves the page off it.

## External tab

Links to apps in someone else's workspace (a Studio share link a teammate sent you) can be pasted in and saved so they stay one click away. Open the **External** tab and paste into the input, or paste anywhere on the page outside a text box: every web address in the pasted text is saved newest first, and Studio share links are automatically named from the app slug in the address (`sample-survey-review-abcd1234.<workspace>.<account>.us1.personal-imbue.com` becomes "Sample Survey Review"). Click a saved link's name (or press `R` on a selected row) to rename it; clear the name to restore the default.

Saved links live in `data/.apps/machine-apps/externals.json`. If you run Machine Apps on more than one workspace and want one copy to mirror another's saved links, place `mirror.json` (`{"source": "<workspace name>", "source_id": "<workspace agent id>"}`, optional `"port"`, default `8513`) in the follower's `data/.apps/machine-apps/` directory. Never create `mirror.json` on the machine that owns the list.

## Layout

- `src/machine_apps/runner.py` -- Flask server (port `8513`, overridden by `MACHINE_APPS_PORT`)
- `src/machine_apps/machines.py` -- background collector (workspace discovery, SSH tunnels, polling, saved state)
- `src/machine_apps/externals.py` -- parsing and storing pasted external links
- `src/machine_apps/assets/` -- frontend HTML, CSS, JS, reusable `<machine-picker>` element, and vendored QR code generator
- `app.toml`, `icon.svg` -- workspace app manifest and icon

Runtime data lives under `data/.apps/machine-apps/` (`state.json`, `externals.json`, `raw/<machine>.json`, and `ssh/`).

## Keyboard shortcuts

`/` search, `Up`/`Down` select a row, `Enter` copy link (or open on External), `C` copy, `O` open in workspace, `T` new tab, `Q` QR code, `R` rename saved link (External tab), `Left`/`Right` or `[` `]` switch machine, `M` machine picker, `E` External tab, `Esc` clear search.

## QR codes and third-party notices

Every row has a QR button on both desktop and mobile. Codes are generated client-side so share links never leave the page, using vendored `src/machine_apps/assets/qrcode.js`:

- **QR Code Generator for JavaScript** (`qrcode-generator` 1.4.4), Copyright (c) 2009 Kazuhiko Arase, licensed under the MIT License (`http://www.opensource.org/licenses/mit-license.php`).

## Tests

From the workspace root:

```bash
uv run --project system/apps/machine_apps pytest system/apps/machine_apps -m "not browser"
uv run --project system/apps/machine_apps pytest system/apps/machine_apps -m browser
```

All tests run against isolated fake inventories, fake Studio responses, and a local loopback server without touching real machines.
