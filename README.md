# HXScope

HXScope automatically picks peaks and calculates deuterium uptake from HX-MS data. Click a point in the Uptake Grid to see the chromatogram and isotope envelope behind it.

[Website & Live Demo](https://hxscope.cl4354.workers.dev/) · [Full Workspace Demo](https://hxscope.cl4354.workers.dev/demo.html)

- **Compare peptides.** The Uptake Grid shows curves across experimental conditions on a shared time axis.
- **Correct a peak.** Drag the retention time window or click an interfering peak to mask it. HXScope refits the envelope and updates uptake immediately.
- **Check predictions.** With [PFNet](https://github.com/glasgowlab/PFNet) installed, overlay predicted uptake curves and reconstructed isotope envelopes on your measurements.

## Try the demo

On Apple Silicon, the [HXScope desktop app](electron/README.md) includes Python and supports both local HX-MS analysis and Remote SSH. Choose **Explore the demo** to review a synthetic project.

Explore the browser demo at [hxscope.cl4354.workers.dev](https://hxscope.cl4354.workers.dev/), or run locally with Python 3.11 or later:

```bash
pip install hxscope
hxscope serve --demo --open
```

The demo opens in your browser. Press `G` to explore the Uptake Grid.

## Connect an AI assistant

Open **MCP** and choose **Connect** for Claude Code, Claude Desktop, Codex or Cursor. Use **Sync** once for an older fixed-port configuration, then start a new AI session. Other local clients can run `hxscope mcp --auto`. The bridge prefers its current server, then the most recently started or synced live instance on this host. Use `hxscope mcp --url http://127.0.0.1:8765` to pin a port.

- Ask the assistant to rank suspicious rows, show the uptake curve and focus the corresponding spectra. Turn off **Follow AI navigation** to keep your view in place.
- For live review, start `qc_session` with the number of rows, focus each file once and finish the session after review. Pause and resume at candidate boundaries. Stop prevents further QC writes until a fresh run starts. An edit already in SQLite may finish.
- Use `diagnose_interference`, `optimize_rt_window` and `batch_evaluate_windows` for numerical screening. Preview the selected window, then pass its exact `preview_id` and reason to `commit_window_override`. Omitted fit and mask values preserve the current selection. Manual edits are protected by default.
- **Saved AI edits** shows before and after values and supports conflict-checked undo of complete edits within the project history window (100 edits). The short activity feed resets on restart.
- Each peptide has one FD guide. Sample %D uses the arithmetic mean of all valid positive, non-excluded FD uptakes across states after group-specific 0s correction. The theoretical capacity applies when no valid FD exists. Existing measurements display normalized percentages without a bulk rewrite.
- The toolbar counts sessions active in the last 90 seconds. **Pause** blocks new MCP requests. **Disconnect** removes the client configuration.
- The local bridge reads a private token. Direct HTTP clients must send `Authorization: Bearer <token>` to `/mcp`. The MCP panel shows the token file path. Keep the file private and use only trusted clients. The token covers MCP. The browser API assumes a trusted local machine.
- PFNet runs use the server's configured environment. MCP exports create new `.hxms` files in the active project's `exports/` folder on the backend host.

## Updates

The installed CLI checks PyPI on interactive startup. Accept the prompt to update in the current Python environment with pip or uv and continue your command. Run `hxscope update` to check manually or `hxscope update --check` to check without installing. Redirected commands and source checkouts skip automatic checks. Set `HXSCOPE_NO_UPDATE_CHECK=1` to disable automatic checks.

The [desktop updater](electron/README.md#updates) checks GitHub Releases separately.

## Use your own data

HXScope supports MS runs in `.mzML`, `.mzXML`, Thermo `.raw`, Bruker `.d`, and Agilent `.d` formats.

[MIT License](LICENSE)
