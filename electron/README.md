# HXScope Desktop

Standalone desktop app for HXScope with Python and HX-MS dependencies bundled.

## Install

| Platform | How to install |
| --- | --- |
| **macOS (Apple Silicon)** | Open the `.dmg` and drag **HXScope** to Applications. |
| **Linux (x86-64)** | Make the `.AppImage` executable and run it (use `--appimage-extract-and-run` if FUSE is unavailable). |
| **Windows (x64)** | Run the setup `.exe` and launch **HXScope** from Start. |

Download installers from [GitHub Releases](https://github.com/lucl13/HXScope/releases).

## Workspaces

- **Local** — Choose **Explore the demo** to try a built-in project, or open/create `.hdxproj` projects and import `.hxms` files directly on your machine.
- **Remote SSH** — Click **Connect to Host…**, pick an `~/.ssh/config` alias or enter `user@host`, and browse/analyze data stored on a Linux or macOS server. HXScope deploys a private runtime automatically over SSH (no server Python or admin rights required), or lets you attach to an existing `hxscope serve` instance via the SSH settings icon.

## Shortcuts

On Linux and Windows, use `Ctrl` in place of `⌘` / `⌃`.

| Shortcut | Action |
| --- | --- |
| `⌘N` / `⌘O` | New / Open project |
| `⇧⌘N` | New window |
| `⌃R` | Open Recent |
| `⇧⌘P` | Command Palette |
| `⌘Z` / `⇧⌘Z` | Undo / Redo review edit |
| `G` | Toggle Uptake Grid |

## Optional Bruker Q-TOF (`.baf`) support

On Linux x64 and Windows x64, click **Install Bruker BAF Support** in **MS Runs** (or run `hxscope install-baf2sql`) after accepting Bruker's license terms. On macOS or ARM hosts, connect over Remote SSH to a Linux x64 server or convert `.d` folders to profile `.mzML`.

## Updates

HXScope checks GitHub Releases automatically and installs verified updates on restart. You can also trigger **Check for Updates…** from the menu or Command Palette (`HXSCOPE_NO_UPDATE_CHECK=1` disables automatic checks).

## Build from source

Install Node.js 24, npm, and `uv`. Before building an installer, stage the [precompiled kernels](../backend/native/README.md) for local analysis and automatic SSH. End users do not need a Rust toolchain.

```bash
npm ci --prefix frontend
npm ci --prefix electron
```

| Target | Command |
| --- | --- |
| macOS (Apple Silicon) | `npm --prefix electron run dmg` |
| Linux x64 AppImage | `npm --prefix electron run appimage` |
| Windows x64 installer | `npm --prefix electron run windows` |

Outputs are written to `electron/release/`. Run desktop checks against a packaged app with:

```bash
HXSCOPE_CHECK_APP="$HOME/Applications/HXScope.app" npm --prefix electron test
```
