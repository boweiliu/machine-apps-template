---
title: "Machine Apps"
description: "Index every app across your Imbue Studio workspaces, save external shared links, and open, copy, or scan QR codes from your phone or desktop."
thumbnail: "template.svg"
version: v2
format: v2
---

# Machine Apps

This file is the manifest for the **Machine Apps** template (slug:
`machine-apps`). It is the one document a future agent reads to understand,
present, and adapt this template. If you are an agent in a workspace that was
created from this template, this file is your script: read all of it, then
follow "How to adapt it" below.

## What it is

Index every app across your Imbue Studio workspaces, save external shared links, and open, copy, or scan QR codes from your phone or desktop.

Machine Apps is a web app that indexes every app across your Imbue Studio workspaces, keeps their shareable links ready to open or copy, generates scannable QR codes on the page for your phone, and includes an External tab to save and rename Studio links shared with you by other people.

## How it works

The snapshot includes these paths (each is a repo-root-relative path copied
from the original agent onto a clean default-workspace-template base):

- `system/apps/machine_apps`
- `system/supervisord.conf.d/machine-apps.conf`

- **Service and port:** Supervised program `machine-apps` (`system/supervisord.conf.d/machine-apps.conf`) runs the standalone Python package `system/apps/machine_apps/` on loopback port `8513` (`MACHINE_APPS_PORT` overrides) and registers `system/apps/machine_apps/app.toml` via `forward_port.py`.
- **Workspace collector (`src/machine_apps/machines.py`):** Polls this workspace's own shell inventory (`GET http://127.0.0.1:8000/api/inventory`) every 3 seconds. For every other running workspace returned by the Studio API, it requests a time-limited SSH grant (`POST /workspaces/{id}/ssh`), maintains an `ssh -L` tunnel to that workspace's shell port `8000`, and polls its inventory every 10 seconds. Nothing needs to be installed on the remote workspaces.
- **Web server and live updates (`src/machine_apps/runner.py`):** Serves the UI at `/`, streams live state and freshness updates over SSE at `/api/events`, renders raw source records at `/raw/<machine>` and `/external/raw`, and provides `/go?to=<url>` (restricted to known share links) so links open cleanly in the host browser.
- **Frontend and storage (`src/machine_apps/assets/`, `src/machine_apps/externals.py`):** Paints immediately from `localStorage` and `data/.apps/machine-apps/state.json`, ships a reusable `<machine-picker>` web component, draws QR codes client-side using vendored `qrcode.js` (`qrcode-generator` 1.4.4, Copyright (c) 2009 Kazuhiko Arase, MIT License), and stores pasted external links in `data/.apps/machine-apps/externals.json` (with optional follower mirroring via `data/.apps/machine-apps/mirror.json`).

## Recipe

This template is version `v2`. It is not a fork of the
workspace it came from -- it is DERIVED from it by a recipe: include these
paths, leave these out, apply these published-version rules. An update re-runs
the recipe against the current workspace and publishes the result as the next
version, so anything excluded stays excluded even though it still exists in the
source workspace.

The recipe is machine-read, so it lives in the sibling
[`template.toml`](template.toml) -- its `[recipe]` table -- along with
the structured requirements and the environment this template needs
installed. That file is authoritative for all of it; this one holds the prose.

## Requirements

Everything the adopting agent must deal with before this template is really
theirs. Two kinds of entry, handled at different times:

- **Activation** -- what must be SET UP before anything runs, in the
  machine-readable `requires_` forms below. The adopting agent acts on these
  ITSELF, first, before asking anything.
- **Adaptation** -- what must be DECIDED or REWIRED, in prose. Worked through
  interactively with the user, after activation.


- requires_permission: latchkey-self / minds-workspaces-read -- List your running Imbue Studio workspaces so Machine Apps can discover them. Request via `POST http://latchkey-self.invalid/permission-requests` with `"type": "workspace"`, `"payload": {"permissions": ["minds-workspaces-read"], "target_workspace_id": null}`. Local-only use works without this grant.
- requires_permission: latchkey-self / minds-workspaces-ssh -- Open a read-only SSH tunnel to each remote workspace's shell port (`8000`) to read its app inventory. Request per target workspace via `"type": "workspace"`, `"payload": {"permissions": ["minds-workspaces-ssh"], "target_workspace_id": "<workspace-agent-id>"}` (or `null` for all workspaces).
- **Port 8513:** Machine Apps listens on port `8513`. If `8513` is already taken in your workspace, choose a free port and update `--url` in `system/supervisord.conf.d/machine-apps.conf` and `PORT` (or `MACHINE_APPS_PORT`) in `system/apps/machine_apps/src/machine_apps/runner.py`.
- **Sharing for phone access:** Machine Apps lists all apps on each workspace and flags unshared ones; to open an app from your phone or another browser, enable sharing on that workspace first.

## Environment

What this template needs INSTALLED, beyond what the template already has.
Declared in `template.toml`'s `[environment]` table; an adopting agent
converges it at ITS OWN pinned apt snapshot timestamp, so package versions come
out consistent with the rest of that agent's environment rather than frozen to
whatever this publisher happened to have.

- `openssh-client` (apt) -- provides `ssh` and `ssh-keygen` used to tunnel to remote workspaces' shell inventory ports.

## How to adapt it

Instructions for the NEXT agent -- the one adapting this template into a
new agent. This is the `use-template` skill's template path; in short:

1. Read this entire file first, especially "Requirements" below. It holds two
   kinds of entry and they are handled at different times: the machine-readable
   `requires_` lines are ACTIVATION (set them up before anything runs), and
   the prose bullets are ADAPTATION (decide or rewire them afterwards).
2. Present the template to the user in plain, non-technical language: what
   it is, what it does, and what it needs from them (name the activation
   requirements).
3. Ask whether they want to use the same connectors (e.g. their own Slack).
   If YES: ACTIVATE FIRST -- initiate every `requires_permission` line NOW
   via a latchkey permission request (see the `connect-external-service` skill; the request
   opens the approval/login flow in the Imbue Studio app), wire up any
   `requires_secret` values, start the services, and get the app showing
   THE USER'S OWN DATA. Done for a data-backed app means the user can open it
   and see their own data -- NOT that a service starts or an endpoint returns
   200. Then tell them it is live and to take a look.
4. Only AFTER that (or immediately, if they chose different connectors -- the
   swap is then the first adaptation) ask: "How do you want to adapt it?"
5. Work through each requirement interactively, one at a time. Translate each
   into plain language, ask for a decision only when you genuinely need one,
   and resolve the obvious ones yourself.
6. When done, append a dated entry to "Adaptation history" below (never
   rewrite earlier entries) and commit.

## Publication history

This template's changelog: what each published version changed. The PUBLISHER
appends one entry per version (newest last); earlier entries are never rewritten.
This is distinct from "Adaptation history" below, which is the ADOPTERS' log.

### v2 (2026-12-14) -- Opens on this workspace, named by its own shell: the picker shows the `workspace_name` the app's own workspace reports, and the workspace the app runs on is never dropped from the list when Studio's workspace list leaves it out.

### v1 (2026-11-30) -- Initial public release of Machine Apps (multi-workspace app index, External saved-links tab with rename and optional mirroring, mobile QR codes, and standalone test suite).

## Adaptation history

Each agent that adapts this template appends one dated entry below. Earlier
entries are never rewritten.
