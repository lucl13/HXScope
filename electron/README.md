# HXScope for Apple Silicon

Open the arm64 DMG, drag **HXScope** to Applications, and launch the app. This local build uses an ad hoc signature and has no Apple notarization. The Mac needs no Python installation.

## Open Recent

Choose **Open Recent** on Welcome or **File → Open Recent…** anywhere in a workspace. Press **Control+R** to search up to 50 projects by name, path, or SSH host. Use the arrow keys and Return to open a project. Press Escape to dismiss the picker. The × removes only the history entry. Recent projects stay on this Mac and sync across open windows. Cancel while a project loads to keep the current workspace. Older external servers may switch directly without a cancellable loading phase. Temporary HXMS conversions are excluded.

HXScope restores the last window size, position and maximized state within the available screen area.

Welcome lists the last five projects, with pinned projects first. Pin or unpin a project in Open Recent. **Clear Recent History** keeps pinned projects. HXScope restores the selected peptide and the detail or grid view for each project on each host.

## Shortcuts and review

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

Click the red close button or press **⌘W** to disconnect and return to Welcome. The workspace and Welcome share one window. HXScope respects the macOS Reduce Motion setting. Closing Welcome closes the window and keeps HXScope in the Dock. Click its Dock icon to reopen Welcome. Use **⌘Q** or **HXScope → Quit HXScope** to quit the app.

HXScope asks for confirmation during a project build, HXMS import or PFNet prediction. Closing a managed workspace stops its backend. A server connected through **Running server** stays active.

## Local analysis

Choose **Explore the demo** for a synthetic six-peptide HX-MS project. Press **G** to switch between the Uptake Grid and peptide review. The demo keeps your edits in `~/Library/Application Support/HXScope/Demo.hdxproj`.

Choose **Local** to work with your own data. **New** imports a peptide table and mzML or mzXML runs. **Open** selects an existing `.hdxproj` directory. **Load HXMS** converts an HXMS file to a project. Choose a fresh output path for a persistent conversion. The default conversion uses private temporary storage for the current user. New projects are built in a hidden staging directory and moved into place on success. A failed build can be retried at the same destination.

## HXMS export

Samples with different reference groups receive distinct REP indices even when the state and replicate number match. The REP header identifies the groups. Check the suggested state and reference group before building a project, especially when filenames contain NP, AP or FP.

Each REP using a shared reference gets its own 0 s row with the same envelope. When MATCH is enabled, each copy points to its own TP index. The selected timepoint QC levels apply to both original and shared references. Rejected measurements are always omitted. If a reference is filtered out, eligible sample rows keep their stored uptake without a replacement reference. **Exclude Rejected (Rej) peptides** controls whole peptides separately. CSV retains all measurements and their QC labels.

## Remote SSH

1. Click **Connect to Host…** and choose a host, or type an alias or `user@host` and press Return. You can also paste `ssh user@host`, `user@host:2222` or `ssh -p 2222 user@host`.
2. Complete any OpenSSH authentication prompts. Verify the fingerprint before trusting a new host.
3. Check **SSH: host** in the toolbar. Choose **Open Project** or **New Project**. The file browser lists server files. Enter a path and press Return to jump to a directory. Project outputs and optional PFNet paths refer to the server. Upload buttons copy a local table or HXMS file to the server. CSV, HXMS and PNG downloads go to your Mac.
4. Click the connection badge to see the project path and **Disconnect**. Finish running jobs before disconnecting. If the network drops, HXScope retries the tunnel automatically. Choose **Retry** to try again after repeated failures.

The list includes recent connections and explicit host aliases in `~/.ssh/config` and included files. Relative Include patterns start at `~/.ssh`. Wildcard Host entries still apply through OpenSSH. macOS OpenSSH handles configuration, jump hosts, SSH agents and authentication. HXScope saves up to eight successful host configurations in the app profile, including ports and paths. It does not store passwords.

### Automatic setup

HXScope checks the remote OS, architecture and installed runtime before transferring files. The DMG contains the local Apple Silicon environment. Linux components download on demand.

On the first connection to a Linux host, the Mac downloads standalone CPython from GitHub and compatible wheels from PyPI. It verifies each file against the SHA-256 hashes in `runtime-lock.json` and caches it under `~/Library/Application Support/HXScope/RuntimeCache/`. An Apple Silicon Mac host uses a copy of the bundled runtime. A matching remote installation skips both the download and runtime transfer.

The host receives the files over SSH. The included Python installs Linux wheels offline. The server needs no preinstalled Python, pip, uv, administrator privileges or outbound internet access. PFNet remains optional.

Supported hosts include glibc Linux on x86-64 or ARM64 and macOS on Apple Silicon. The host must allow SSH forwarding and execution in the user's home directory. Setup uses a POSIX shell, standard utilities including `uname`, `mktemp`, `head -c`, `tar` with gzip, and either `sha256sum` or `shasum`. HXScope verifies the archive before unpacking it and activates the runtime only after Python starts successfully. A failed transfer can be retried.

The install directory is `~/.hxscope-server/` on the host.

- `bin/` holds each version of the HXScope backend.
- `python/` holds the private Python runtime and libraries for the host architecture.
- `bytecode/` holds compiled modules for faster reconnection.

Setup checks critical imports and verifies the backend files before reuse. Damaged files are replaced when the installation is idle. Setup removes inactive managed versions last used over 30 days ago and prunes obsolete Mac download cache entries. System environments and source checkouts stay unchanged. Choose a separate project directory for your HX-MS data.

HXScope starts the backend on server loopback and forwards requests through a private socket on the Mac. A lost tunnel leaves the managed backend running. After reconnecting to the same port, HXScope reloads the project, peptide and review history from the server. If a save was interrupted, check **History** before repeating the edit. Background jobs in the automatic environment can finish offline. Idle sessions expire after five minutes without client traffic. Resuming a job requires the same server node and a running backend. After three consecutive connection refusals, Automatic mode starts a fresh backend and reopens the last project. It does not replay edits or jobs. Cluster logout policies or server restarts can end the session. Reopen a completed project with **Open Recent** or **Open Project**. Explicitly disconnecting while connected stops the managed backend and closes the tunnel.

### Advanced SSH settings

The settings button beside **Connect to Host** lets you override the SSH port or select another backend.

- **Custom environment** uses a server Python executable with HXScope installed. For a checkout you can specify both the executable and its backend directory, for example `/srv/HXScope/backend/.venv/bin/python` and `/srv/HXScope/backend`. This option skips automatic installation.
- **Running server** connects to an existing HXScope API listening on server loopback. For example, use port 8765 for `hxscope serve --host 127.0.0.1 --port 8765`. Use a trusted, private instance. Clients share its active project and permissions. Disconnecting leaves the server running.

## Build and check

On an arm64 Mac with Node.js 22.12 or later, npm, uv and macOS command-line tools, run from the repository root.

```sh
npm ci --prefix frontend
npm ci --prefix electron
npm --prefix electron run dmg
```

The build downloads checksum-pinned Electron and standalone CPython archives, packages the standalone macOS runtime and Linux download manifest, compiles the React workspace, signs and verifies the bundle, then creates and verifies `electron/release/HXScope-0.1.1-arm64.dmg`. The build replaces its own staging directory and same-version DMG.

For development, set `HXSCOPE_PYTHON` to the backend environment's executable or use `backend/.venv/bin/python`, then run `npm --prefix electron start`. The packaged app always uses its included interpreter locally. Set `HXSCOPE_SSH_CONFIG` to a separate OpenSSH config file to isolate SSH tests from your personal configuration.

Run the forwarding checks and a separate, temporary demo against the installed runtime with the following command. Adjust the app path for your installation.

```sh
HXSCOPE_CHECK_APP="$HOME/Applications/HXScope.app" npm --prefix electron test
```
