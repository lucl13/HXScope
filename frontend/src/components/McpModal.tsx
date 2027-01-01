import React, { useCallback, useEffect, useState } from 'react';
import { Check, Copy, History, Plug, Power, Terminal, Unplug, X } from 'lucide-react';
import {
  connectMcpClient,
  disconnectMcpClient,
  fetchMcpStatus,
  toggleMcpServer,
} from '../api';
import type { mcpLabels } from '../mcpLabels';
import type { McpClientId, McpStatusResponse } from '../types';

interface McpModalProps {
  visible: boolean;
  runLabels: ReturnType<typeof mcpLabels>;
  follow: boolean;
  onFollowChange: (value: boolean) => void;
  onOpenHistory: () => void;
  status: McpStatusResponse | null;
  onStatusChange: (next: McpStatusResponse) => void;
  onClose: () => void;
  onToast: (msg: string) => void;
}

export const McpModal: React.FC<McpModalProps> = ({
  visible,
  runLabels,
  follow,
  onFollowChange,
  onOpenHistory,
  status,
  onStatusChange,
  onClose,
  onToast,
}) => {
  const [busyClient, setBusyClient] = useState<string | null>(null);
  const [toggling, setToggling] = useState(false);
  const [includeSkill, setIncludeSkill] = useState(true);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!visible) return;
    setError(null);
    fetchMcpStatus()
      .then(onStatusChange)
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, [visible, onStatusChange]);

  const copyText = useCallback(
    async (key: string, text: string, label: string) => {
      try {
        await navigator.clipboard.writeText(text);
        setCopiedKey(key);
        onToast(`Copied ${label}`);
        window.setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1500);
      } catch {
        setError('Clipboard copy failed. Copy manually from the snippet below.');
      }
    },
    [onToast],
  );

  const handleToggle = useCallback(async () => {
    if (!status) return;
    setToggling(true);
    setError(null);
    try {
      const next = await toggleMcpServer(!status.enabled);
      onStatusChange(next);
      onToast(next.enabled ? 'MCP server enabled' : 'MCP server paused');
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setToggling(false);
    }
  }, [status, onStatusChange, onToast]);

  const handleConnect = useCallback(
    async (clientId: McpClientId, label: string) => {
      setBusyClient(clientId);
      setError(null);
      try {
        const res = await connectMcpClient(clientId, includeSkill);
        onStatusChange(res.status);
        onToast(
          includeSkill ? `Connected ${label} + installed QC skill` : `Connected ${label}`,
        );
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusyClient(null);
      }
    },
    [includeSkill, onStatusChange, onToast],
  );

  const handleDisconnect = useCallback(
    async (clientId: McpClientId, label: string) => {
      setBusyClient(clientId);
      setError(null);
      try {
        const res = await disconnectMcpClient(clientId);
        onStatusChange(res.status);
        onToast(`Disconnected ${label}`);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusyClient(null);
      }
    },
    [onStatusChange, onToast],
  );

  if (!visible) return null;

  const connectedCount = status?.clients.filter((c) => c.connected).length ?? 0;

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-box mcp-modal" role="dialog" aria-label="Connect AI Assistant (MCP)">
        <div className="mcp-hdr">
          <div className="mcp-hdr-left">
            <Plug size={15} />
            <div>
              <div className="mcp-title">Connect an AI Assistant (MCP)</div>
              <div className="mcp-sub">
                Let Claude, Codex, or Cursor inspect spectra visually and run automated HX-MS QC.
              </div>
            </div>
          </div>
          <button type="button" className="icon-close" onClick={onClose} aria-label="Close">
            <X size={16} />
          </button>
        </div>

        {error && <div className="error-banner">{error}</div>}

        {/* Live Status Banner */}
        <div className="mcp-status-card">
          <div className="mcp-status-left">
            <span className={`mcp-dot${status?.enabled ? ' on' : ''}`} />
            <div>
              <div className="mcp-status-line">
                <strong>{status?.enabled ? 'MCP Server Running' : 'MCP Server Paused'}</strong>
                {status && (
                  <span className="mcp-meta-pill" title={`Active sessions sent a request in the last ${status.session_ttl_sec} seconds`}>
                    {status.tool_count} tools · {status.active_sessions} active · {connectedCount} configured
                  </span>
                )}
              </div>
              <div className="mcp-endpoint-line">
                <code>{status?.endpoint_url || 'http://127.0.0.1:8765/mcp'}</code>
                {status && (
                  <button
                    type="button"
                    className="mcp-mini-copy"
                    onClick={() => void copyText('url', status.endpoint_url, 'MCP URL')}
                    title="Copy HTTP MCP endpoint URL"
                  >
                    {copiedKey === 'url' ? <Check size={11} /> : <Copy size={11} />}
                  </button>
                )}
              </div>
            </div>
          </div>
          <button
            type="button"
            className={status?.enabled ? 'btn-ghost active' : 'btn-primary'}
            disabled={toggling || !status}
            onClick={() => void handleToggle()}
          >
            <Power size={12} />
            <span>{status?.enabled ? 'Pause' : 'Enable'}</span>
          </button>
        </div>

        <div className="mcp-sec-row">
          <label className="sv-check">
            <input type="checkbox" checked={follow} onChange={e => onFollowChange(e.target.checked)} />
            <span>Follow AI navigation in this window</span>
          </label>
          {status?.project_dir && (
            <button type="button" className="btn-ghost" onClick={onOpenHistory}>
              <History size={11} />
              <span>Edit History</span>
            </button>
          )}
        </div>

        {status?.qc && (
          <div className="mcp-section">
            <div className="mcp-sec-title">AI QC · {status.qc.state}</div>
            <span>{status.qc.current} / {status.qc.total} rows · {status.qc.evaluated} fits{status.qc.reused ? ` · ${status.qc.reused} reused` : ''} · {runLabels.summary(status.qc.label)}</span>
          </div>
        )}

        {/* One-Click Connect Local AI Apps */}
        <div className="mcp-section">
          <div className="mcp-sec-row">
            <span className="mcp-sec-title">One-Click Connect</span>
            {status?.skill_available && (
              <label
                className="sv-check"
                title="Automatically install the hxscope-auto-qc Agent Skill alongside the MCP server"
              >
                <input
                  type="checkbox"
                  checked={includeSkill}
                  onChange={(e) => setIncludeSkill(e.target.checked)}
                />
                <span>Include {status.skill_name || 'hxscope-auto-qc'} skill</span>
              </label>
            )}
          </div>
          <div className="mcp-clients-list">
            {(status?.clients || []).map((c) => {
              const isBusy = busyClient === c.id;
              return (
                <div key={c.id} className={`mcp-client-row${c.connected ? ' connected' : ''}`}>
                  <div className="mcp-client-info">
                    <div className="mcp-client-name">
                      <strong>{c.label}</strong>
                      {c.connected ? (
                        <span className="mcp-badge ok">Configured</span>
                      ) : c.detected ? (
                        <span className="mcp-badge">Detected</span>
                      ) : null}
                      {c.skill_installed && (
                        <span className="mcp-badge ok" title="hxscope-auto-qc skill installed">
                          Skill
                        </span>
                      )}
                    </div>
                    <div className="mcp-client-path" title={c.config_path}>
                      {c.config_path}
                    </div>
                  </div>
                  <div className="mcp-client-actions">
                    {c.connected ? (
                      <>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={isBusy}
                          onClick={() => void handleConnect(c.id, c.label)}
                          title="Refresh the Python path and enable automatic server discovery"
                        >
                          Sync
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={isBusy}
                          onClick={() => void handleDisconnect(c.id, c.label)}
                        >
                          <Unplug size={11} />
                          <span>Disconnect</span>
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={isBusy}
                        onClick={() => void handleConnect(c.id, c.label)}
                      >
                        <Plug size={11} />
                        <span>{isBusy ? 'Connecting...' : 'Connect'}</span>
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
          <div className="mcp-hint">
            Restart your AI session after connecting. Sync older configurations once for automatic port discovery.
            Pause blocks new MCP requests. Disconnect removes the app configuration.
          </div>
        </div>

        {/* Quick Copy Snippets for Other MCP Clients */}
        {status && (
          <div className="mcp-section">
            <div className="mcp-sec-row">
              <span className="mcp-sec-title">Manual / Other MCP Clients</span>
              <div className="mcp-copy-btns">
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() =>
                    void copyText(
                      'json',
                      JSON.stringify(status.config_snippet, null, 2),
                      'MCP JSON config',
                    )
                  }
                >
                  {copiedKey === 'json' ? <Check size={11} /> : <Copy size={11} />}
                  <span>Copy JSON</span>
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() =>
                    void copyText('cli', status.claude_cli_command, 'Claude CLI command')
                  }
                >
                  {copiedKey === 'cli' ? <Check size={11} /> : <Terminal size={11} />}
                  <span>Copy CLI Cmd</span>
                </button>
              </div>
            </div>
            <div className="mcp-hint">
              The local bridge reads the token automatically. For direct HTTP, set Authorization to Bearer
              followed by the token from <code>{status.token_path}</code>. Keep this file private.
            </div>
            <pre className="mcp-code-box">
              {JSON.stringify(status.config_snippet, null, 2)}
            </pre>
          </div>
        )}

        {/* Recent AI Activity Log */}
        {status && status.activity.length > 0 && (
          <div className="mcp-section">
            <div className="mcp-sec-title">
              Recent AI Activity ({status.total_calls} calls)
            </div>
            <div className="mcp-activity-list">
              {status.activity.slice(0, 6).map((item, idx) => (
                <div key={`${item.timestamp}-${idx}`} className="mcp-act-row">
                  <span
                    className={`mcp-act-dot${
                      !item.ok ? ' err' : item.mutating ? ' mut' : ''
                    }`}
                  />
                  <span className="mcp-act-text">{runLabels.summary(item.summary)}</span>
                  <span className="mcp-act-time">
                    {new Date(item.timestamp * 1000).toLocaleTimeString([], {
                      hour: '2-digit',
                      minute: '2-digit',
                      second: '2-digit',
                    })}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
