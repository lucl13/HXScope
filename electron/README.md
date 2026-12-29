# HXScope Desktop

HXScope includes Python and the HX-MS analysis dependencies. PFNet is optional.

| Platform | Install |
| --- | --- |
| macOS on Apple Silicon | Open the DMG and drag HXScope to Applications. |
| Linux x86-64 | Make the AppImage executable and open it. |
| Windows x64 | Run the setup EXE and open HXScope from Start. |

Linux requires a graphical desktop, glibc and the standard Electron desktop libraries. If FUSE is unavailable, launch with `--appimage-extract-and-run`. Remote SSH uses the system OpenSSH client. On Linux, keep `tar` and `curl` available. Windows uses the OpenSSH Client feature.

## Updates

HXScope checks GitHub Releases at startup and every six hours, including desktop pre-releases. Choose **Update** to download and verify the installer. HXScope restarts when all workspaces are closed. **Later** dismisses this version until the next launch. Use **Check for Updates…** in the Command Palette, the HXScope menu on macOS or Help on Windows and Linux. Set `HXSCOPE_NO_UPDATE_CHECK=1` to disable automatic checks.

Run the installed app from a writable location. On macOS, copy HXScope out of the DMG first. On Linux, run the executable AppImage directly. Updating the app does not change a separately installed CLI. Automatic SSH sessions deploy the matching backend on the next connection.

For releases, use a higher three-part desktop version and a `desktop-X.Y.Z` or `vX.Y.Z` tag. Keep the generated asset names and GitHub SHA-256 digests. Only matching platform installers are offered. A wheel-only release is ignored.

## Open Recent

Choose **Open Recent** on Welcome or **File → Open Recent…** anywhere in a workspace. Press **Control+R** to search up to 50 projects by name, path, or SSH host. Use the arrow keys and Return to open a project. Press Escape to dismiss the picker. The × removes only the history entry. Recent projects stay on this computer and sync across open windows. Cancel while a project loads to keep the current workspace. Older external servers may switch directly without a cancellable loading phase. Temporary HXMS conversions are excluded.

HXScope restores the last window size, position and maximized state within the available screen area.

Welcome lists the last five projects, with pinned projects first. Pin or unpin a project in Open Recent. **Clear Recent History** keeps pinned projects. HXScope restores the selected peptide and the detail or grid view for each project on each host.

## Shortcuts and review

On Linux and Windows, use Ctrl for ⌘ or ⌃, and Shift for ⇧. Press Alt to access the menu.

| Shortcut | Action |
| --- | --- |
| ⌘N | New project |
| ⌘O | Open project |
| ⇧⌘N | New window |
| ⇧⌘P | Command Palette |
| ⌘Z / ⇧⌘Z | Undo / redo a review edit |
| ⌃R | Open Recent |

Each window has a separate backend and tunnel in Local and Automatic SSH modes. Opening an active project restores and focuses its window. Managed backends use a project lock to identify the owning window even through a different SSH alias or a shared local path. If the owner is outside this app, close the project there before reopening it here. Use different projects for side-by-side review. Running server mode shares the existing server's session.

HXScope checks each required `.slices` archive before switching projects. If a file is missing or damaged, the current project stays open. Restore the named archive from a matching backup and try again.

Changing sample roles or reference groups recalculates affected HX-MS uptake values using the stored centroids. The settings and updated values form a single undoable edit.

For each peptide, HXScope selects the 0 s reference with the highest R² in its group. Ties go to the first imported file. A group without its own reference uses the default group or, if absent, the first imported reference group. Imported HXMS states remain independent. Editing a shared reference updates uptake in all dependent replicates. Sync RT and Sync Mask only copy the window or mask within the selected group.

Changing the fit, RT window or isotope mask preserves **Rej**. To accept a rejected measurement, select a different QC level or reset the row to its automated result.

Review edits save automatically. The status bar shows save status, review progress, recent tasks and the SSH request round-trip time. **History** lists up to 100 project-wide review edits, including project settings. Undo and redo survive restarts and are available only when there is an edit to undo or redo. New edits discard the redo branch. Import jobs, PFNet runs and exports are outside review history.

The first review edit each UTC day saves a SQLite snapshot inside the project's `.hxscope-backups/` directory. Up to three daily database snapshots are kept. These snapshots depend on the original slices and do not include raw MS files. Keep an independent copy of important projects. To recover, close the project in all windows, duplicate the entire bundle, remove any SQLite WAL and SHM sidecars from the duplicate and replace its `project.sqlite` with a snapshot. Open the duplicate and verify the results.

Choose **Run in Background** during a build or PFNet prediction and use **Tasks** to check progress, logs and failures. This list covers the latest 30 jobs of the current backend session. Open a completed project explicitly to switch workspaces.

## Closing a workspace

Close a workspace with the window close button, **⌘W** on macOS or **Ctrl+W** on Linux and Windows. HXScope returns to Welcome. Closing the last Welcome window quits the app on Linux and Windows. On macOS, click the Dock icon to reopen Welcome or use **⌘Q** to quit.

HXScope asks for confirmation during a project build, HXMS import or PFNet prediction. Closing a managed workspace stops its backend. A server connected through **Running server** stays active.

## Local analysis

Choose **Explore the demo** for a synthetic six-peptide HX-MS project. Press **G** to switch between the Uptake Grid and peptide review. The demo keeps your edits in `Demo.hdxproj` in the local HXScope profile.

Choose **Local** to work with your own data. **New** imports a peptide table and `.mzML`, `.mzXML`, Thermo `.raw`, Bruker `.d`, or Agilent `.d` runs. **Open** selects an existing `.hdxproj` directory. **Load HXMS** converts an HXMS file to a project. Choose a fresh output path for a persistent conversion. The default conversion uses private temporary storage for the current user. New projects are built in a hidden staging directory and moved into place on success. A failed build can be retried at the same destination.

## Optional Bruker BAF support

For Q-TOF `.d` folders containing `analysis.baf`, **MS Runs** offers **Install Bruker BAF Support** on Linux x86_64 and Windows x86_64. Acknowledge the source and accept Bruker's license terms before installing. HXScope downloads approximately 20 MB (Linux) or 17 MB (Windows) from [gtluu/pyBaf2Sql](https://github.com/gtluu/pyBaf2Sql/tree/b9fdcca8e78693245af304a8561f5abf8e18e95c), verifies the pinned SHA-256, tests loading, and installs atomically in the backend user's `~/.hxscope/lib/`. Build the project immediately afterward; no reconnect or restart is required.

With Remote SSH, installation happens on the server, regardless of the desktop OS. Local macOS and ARM servers cannot install these libraries; use Remote SSH to Linux x86_64 or convert to profile `.mzML`. Existing `baf2sql` or `msconvert` installations are detected without downloading. The repository, wheel and desktop installers do not include Bruker binaries. Startup and SSH bootstrap do not download them.

### Offline BAF installation

If the backend has no outbound internet, the install error supplies its exact destination path. After accepting Bruker's license terms, download the appropriate file on an internet-connected computer. Both URLs are pinned to commit `b9fdcca8e78693245af304a8561f5abf8e18e95c` and serve regular Git blobs, not Git LFS pointers.

| Backend | Download | SHA-256 |
| --- | --- | --- |
| Linux x86_64 | [libbaf2sql_c.so](https://raw.githubusercontent.com/gtluu/pyBaf2Sql/b9fdcca8e78693245af304a8561f5abf8e18e95c/Baf2Sql/libbaf2sql_c.so) | `0e239c8e657ba03a94e8744ae2ac36bf46aa4431fd587cdcb152b6167d474f4a` |
| Windows x86_64 | [baf2sql_c.dll](https://raw.githubusercontent.com/gtluu/pyBaf2Sql/b9fdcca8e78693245af304a8561f5abf8e18e95c/Baf2Sql/baf2sql_c.dll) | `e916692e005e295ada0dc751064bc100216082e9fe6fa5c6c32e24986c161f73` |

Verify with `shasum -a 256 FILE` (macOS), `sha256sum FILE` (Linux), or `Get-FileHash FILE -Algorithm SHA256` (PowerShell). Only copy the file if the hash matches the table. On Linux, create `~/.hxscope/lib/`, copy the verified file there as `libbaf2sql_c.so` (using SCP for a remote server), and run `chmod 755 ~/.hxscope/lib/libbaf2sql_c.so`. On Windows, create `$HOME\.hxscope\lib` and copy the verified file there as `baf2sql_c.dll`, keeping the directory writable only by the intended user and administrators. Use the same backend account that runs HXScope; the cache is separate from `~/.hxscope-server/python/` and survives runtime upgrades. Choose **Refresh BAF support status** in MS Runs after copying.

Terminal users can also run `hxscope install-baf2sql` with an interactive confirmation, or `hxscope install-baf2sql --accept-terms` for explicit headless consent.

## HXMS export

Samples with different reference groups receive distinct REP indices even when the state and replicate number match. The REP header identifies the groups. Check the suggested state and reference group before building a project, especially when filenames contain NP, AP or FP.

Each REP using a shared reference gets its own 0 s row with the same envelope. When MATCH is enabled, each copy points to its own TP index. The selected timepoint QC levels apply to both original and shared references. Rejected measurements are always omitted. If a reference is filtered out, eligible sample rows keep their stored uptake without a replacement reference. **Exclude Rejected (Rej) peptides** controls whole peptides separately. CSV retains all measurements and their QC labels.

## Remote SSH

1. Click **Connect to Host…** and choose a host, or type an alias or `user@host` and press Return. You can also paste `ssh user@host`, `user@host:2222` or `ssh -p 2222 user@host`.
2. Complete any OpenSSH authentication prompts. Verify the fingerprint before trusting a new host.
3. Check **SSH: host** in the toolbar. Choose **Open Project** or **New Project**. The file browser lists server files. Enter a path and press Return to jump to a directory. Project outputs and optional PFNet paths refer to the server. Upload buttons copy a local table or HXMS file to the server. CSV, HXMS and PNG exports download to your computer.
4. Click the connection badge to see the project path and **Disconnect**. Finish running jobs before disconnecting. If the network drops, HXScope retries the tunnel automatically. Choose **Retry** to try again after repeated failures.

The list includes recent connections and explicit host aliases in `~/.ssh/config` and included files. Relative Include patterns start at `~/.ssh`. Wildcard Host entries still apply through OpenSSH. OpenSSH handles configuration, jump hosts, SSH agents and authentication. HXScope saves up to eight successful host configurations in the app profile, including ports and paths. It does not store passwords.

### Automatic setup

HXScope checks the remote OS, architecture and installed runtime before transferring files. A matching remote installation skips the runtime transfer. A matching Linux x64 or Apple Silicon client can send its bundled Python to the server. For a different platform, HXScope downloads standalone CPython from GitHub and compatible wheels from PyPI on the client. It verifies the files against `runtime-lock.json` and caches them under `RuntimeCache` in the local profile.

The host receives the files over SSH. The included Python installs any required wheels offline. The server needs no preinstalled Python, pip, uv, administrator privileges or outbound internet access. PFNet remains optional.

Supported hosts include glibc Linux on x86-64 or ARM64 and macOS on Apple Silicon. The host must allow SSH forwarding and execution in the user's home directory. Setup uses a POSIX shell, standard utilities including `uname`, `mktemp`, `head -c`, `tar` with gzip, and either `sha256sum` or `shasum`. HXScope verifies the archive before unpacking it and activates the runtime only after Python starts successfully. A failed transfer can be retried.

The install directory is `~/.hxscope-server/` on the host.

- `bin/` holds each version of the HXScope backend.
- `python/` holds the private Python runtime and libraries for the host architecture.
- `bytecode/` holds compiled modules for faster reconnection.

Setup checks critical imports and verifies the backend files before reuse. Damaged files are replaced when the installation is idle. Setup removes inactive managed versions last used over 30 days ago and prunes obsolete local download cache entries. System environments and source checkouts stay unchanged. Choose a separate project directory for your HX-MS data.

HXScope starts the backend on server loopback and forwards requests through a local Unix socket on macOS and Linux or a loopback port on Windows. A lost tunnel leaves the managed backend running. After reconnecting to the same port, HXScope reloads the project, peptide and review history from the server. If a save was interrupted, check **History** before repeating the edit. Background jobs in the automatic environment can finish offline. Idle sessions expire after five minutes without client traffic. Resuming a job requires the same server node and a running backend. After three consecutive connection refusals, Automatic mode starts a fresh backend and reopens the last project. It does not replay edits or jobs. Cluster logout policies or server restarts can end the session. Reopen a completed project with **Open Recent** or **Open Project**. Explicitly disconnecting while connected stops the managed backend and closes the tunnel.

### Advanced SSH settings

The settings button beside **Connect to Host** lets you override the SSH port or select another backend.

- **Custom environment** uses a server Python executable with HXScope installed. For a checkout you can specify both the executable and its backend directory, for example `/srv/HXScope/backend/.venv/bin/python` and `/srv/HXScope/backend`. This option skips automatic installation.
- **Running server** connects to an existing HXScope API listening on server loopback. For example, use port 8765 for `hxscope serve --host 127.0.0.1 --port 8765`. Use a trusted, private instance. Clients share its active project and permissions. Disconnecting leaves the server running.

## Build and check

Use Node.js 24, npm and uv. Install dependencies from the repository root.

```sh
npm ci --prefix frontend
npm ci --prefix electron
```

| Build | Command | Additional build tool |
| --- | --- | --- |
| Apple Silicon DMG | `npm --prefix electron run dmg` | macOS command-line tools |
| Linux x64 AppImage | `npm --prefix electron run appimage` | `mksquashfs` with zstd support |
| Windows x64 installer | `npm --prefix electron run windows` | NSIS with `makensis` on PATH |

Outputs go to `electron/release/`. The Desktop builds workflow builds and tests the Linux and Windows packages on their respective runners. It uploads test artifacts without publishing a release.

For development, set `HXSCOPE_PYTHON` to the backend environment's executable or use `backend/.venv/bin/python` (`backend/.venv/Scripts/python.exe` on Windows), then run `npm --prefix electron start`. The packaged app always uses its included interpreter locally. Set `HXSCOPE_SSH_CONFIG` to a separate OpenSSH config file to isolate SSH tests from your personal configuration.

Run the forwarding checks and a separate, temporary demo against the installed runtime with the following command. Use the app bundle on macOS or the directory containing the executable on Linux and Windows.

```sh
HXSCOPE_CHECK_APP="$HOME/Applications/HXScope.app" npm --prefix electron test
```
