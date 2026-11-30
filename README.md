<p align="center">
  <img alt="Machine Apps" src="template.svg" width="480">
</p>

# Machine Apps

<p align="center">
  <a href="https://studio.imbue.com/open?git_url=https://github.com/boweiliu/machine-apps-template"><img alt="Open in Imbue Studio" height="64" src="https://img.shields.io/badge/Open%20in%20Imbue%20Studio-D8D1C0?style=for-the-badge"></a>
</p>

Didn't work? Create a Studio workspace and paste this to your agent:
` /use-template https://github.com/boweiliu/machine-apps-template`

## Why you care

Index every app across your Imbue Studio workspaces, save external shared links, and open, copy, or scan QR codes from your phone or desktop.

When you work across multiple Imbue Studio workspaces -- and receive shared app links from teammates -- finding the right URL on your phone or in a browser takes too much hunting. Machine Apps puts every app from all of your running workspaces and your saved external links in one fast, mobile-friendly list, ready to open in a tab, copy, or scan as a QR code to add to your phone's home screen.

## How to use it

- **See every workspace in one place.** Open Machine Apps (or bookmark its share link on your phone). Switch between any of your running workspaces from the Machine picker -- or step with `<` / `>` or `[` / `]` -- to see every app, whether it is shared, and its link.
- **Open individual apps on your phone.** Tap the QR code button on any row to scan that app's link with your phone camera, or open Machine Apps on your phone and tap the new-tab icon to open a single app in your mobile browser and add it to your Home Screen.
- **Save links teammates share with you.** Open the **External** tab and paste any Studio share link (or paste anywhere on the page). Links are saved newest first, automatically named from the URL, and can be renamed in place by clicking the name or pressing `R`.
- **Navigate fast with keyboard shortcuts.** Press `/` to search, `Up`/`Down` to pick a row, `Enter` or `C` to copy, `O` to open in the workspace, `T` for a new tab, `Q` for a QR code, `M` for the machine picker, and `E` for External.
- **Inspect raw records.** Use **View raw app list** or **View raw link list** in the footer to view the untouched workspace inventory or saved links JSON.

## Ideas for making it yours

- Add a **Favorites** tab that pins your most-used apps from across different workspaces into one screen.
- Group workspaces by role or project in the machine picker (for example, work, personal, and shared).
- Show stopped workspaces alongside running ones with a button to wake a workspace when you need an app on it.
- Surface custom launch paths from each workspace's raw inventory so you can jump straight to a specific view inside an app.
- Turn on optional External-tab mirroring (`mirror.json`) if you keep Machine Apps running on more than one workspace.

## What this is

This repository is a published **Imbue Studio template**: a clean, bootable
snapshot of what an agent built, ready to adapt into your own. It is NOT the
generic workspace template -- it is this specific project.

[`template.md`](template.md) is the full manifest -- what it is, how it
works, what it needs to run, and what to adapt -- with the
machine-readable half (recipe, requirements, and the environment it needs
installed) in [`template.toml`](template.toml).
