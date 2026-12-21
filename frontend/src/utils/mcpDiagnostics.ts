import type { ToolCallSnapshot, ToolServerDiagnostics } from '@/api/types';

const SERVER_LABELS: Record<string, string> = {
  amap: '高德',
  fliggy: '飞猪 FlyAI',
  flyai: '飞猪 FlyAI',
  trip: 'Trip.com',
  'trip.com': 'Trip.com',
  trip_com: 'Trip.com',
  train: '12306',
  '12306': '12306',
  tavily: 'Tavily',
};

const CIRCUIT_LABELS: Record<string, string> = {
  closed: '正常',
  open: '已熔断',
  half_open: '半开',
  unknown: '未知',
};

const CIRCUIT_TONES: Record<string, string> = {
  closed: 'pill-teal',
  open: 'pill-coral',
  half_open: 'pill-orange',
  unknown: 'pill-neutral',
};

const TOP_TOOL_LIMIT = 4;

/** Map a raw MCP server key to a friendly display label. */
export function serverLabel(server: string): string {
  const key = server.trim().toLowerCase();
  return SERVER_LABELS[key] ?? server;
}

/** Chinese display label for a circuit breaker state. */
export function circuitStateLabel(state?: string | null): string {
  const key = (state ?? '').trim().toLowerCase();
  return CIRCUIT_LABELS[key] ?? '未知';
}

/** Existing pill class for a circuit breaker state. */
export function circuitStateTone(state?: string | null): string {
  const key = (state ?? '').trim().toLowerCase();
  return CIRCUIT_TONES[key] ?? 'pill-neutral';
}

/** Format a latency value in milliseconds (or seconds for long waits). */
export function formatLatencyMs(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value) || value < 0) {
    return '—';
  }
  if (value === 0) return '0 ms';
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`;
  if (value >= 10) return `${Math.round(value)} ms`;
  return `${value.toFixed(1)} ms`;
}

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

/** Local wall-clock timestamp including seconds, used as a title tooltip. */
export function formatLocalTimestamp(iso?: string | null): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const datePart = `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  const timePart = `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  return `${datePart} ${timePart}`;
}

/** Relative time label for diagnostics, falling back to local date/time after a day. */
export function formatDiagnosticTime(iso?: string | null, now: number = Date.now()): string {
  if (!iso) return '—';
  const date = new Date(iso);
  const timestamp = date.getTime();
  if (Number.isNaN(timestamp)) return iso;
  const diff = now - timestamp;
  if (diff < 0) {
    const ahead = -diff;
    if (ahead < 60_000) return '即将';
    if (ahead < 3_600_000) return `${Math.floor(ahead / 60_000)} 分钟后`;
    if (ahead < 86_400_000) return `${Math.floor(ahead / 3_600_000)} 小时后`;
  } else {
    if (diff < 60_000) return '刚刚';
    if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
    if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  }
  const datePart = `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  const timePart = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  return `${datePart} ${timePart}`;
}

/** Format remaining circuit cooldown seconds; returns null when no cooldown applies. */
export function formatCooldownSeconds(seconds?: number | null): string | null {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) {
    return null;
  }
  const rounded = Math.ceil(seconds);
  if (rounded < 60) return `${rounded} 秒`;
  if (rounded < 3600) return `${Math.ceil(rounded / 60)} 分钟`;
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.ceil((rounded % 3600) / 60);
  return minutes > 0 ? `${hours} 小时 ${minutes} 分钟` : `${hours} 小时`;
}

/** Human-readable reason shown when a server is unavailable. */
export function serverUnavailableReason(server: ToolServerDiagnostics): string | null {
  if (server.available) return null;
  const lastError = server.last_error?.trim();
  if (lastError) return lastError;
  const state = (server.circuit_state ?? '').trim().toLowerCase();
  if (state === 'open' || state === 'half_open') {
    const cooldown = formatCooldownSeconds(server.circuit_remaining_cooldown_seconds);
    return cooldown ? `服务熔断冷却中（剩余 ${cooldown}）` : '服务熔断冷却中';
  }
  const callError = server.last_call_error?.trim();
  if (callError) return callError;
  return '服务暂不可用';
}

export interface ToolUsageRow {
  key: string;
  toolName: string;
  callCount: number;
  callFailures: number;
  lastCallAt: string | null;
  lastCallSuccessAt: string | null;
  lastError: string | null;
  latencyMs: number | null;
  latencyLabel: string;
  avgLatencyMs: number | null;
  avgLatencyLabel: string;
}

/** Map per-tool snapshots to display rows, busiest and most failing first. */
export function toolUsageRows(tools?: Record<string, ToolCallSnapshot> | null): ToolUsageRow[] {
  return Object.entries(tools ?? {})
    .map(([key, snapshot]) => ({
      key,
      toolName: snapshot.tool_name?.trim() || key,
      callCount: snapshot.call_count ?? 0,
      callFailures: snapshot.call_failures ?? 0,
      lastCallAt: snapshot.last_call_at ?? null,
      lastCallSuccessAt: snapshot.last_call_success_at ?? null,
      lastError: snapshot.last_error?.trim() || null,
      latencyMs: snapshot.call_latency_ms ?? null,
      latencyLabel: formatLatencyMs(snapshot.call_latency_ms),
      avgLatencyMs: snapshot.call_latency_avg_ms ?? null,
      avgLatencyLabel: formatLatencyMs(snapshot.call_latency_avg_ms),
    }))
    .sort(
      (a, b) =>
        b.callCount - a.callCount ||
        b.callFailures - a.callFailures ||
        a.toolName.localeCompare(b.toolName),
    );
}

export interface DiagnosticErrorEntry {
  key: 'unavailable' | 'discovery' | 'call';
  label: string;
  message: string;
}

export interface ServerDiagnosticsRow {
  key: string;
  label: string;
  available: boolean;
  statusLabel: string;
  statusTone: string;
  tileClass: string;
  circuitState: string;
  circuitLabel: string;
  circuitTone: string;
  circuitFailureCount: number;
  toolCount: number;
  discoveryLatencyLabel: string;
  discoverySummary: string;
  lastCheckedAt: string | null;
  lastCheckedLabel: string;
  lastCheckedTitle: string;
  lastError: string | null;
  lastCallError: string | null;
  nextRetryAt: string | null;
  nextRetryLabel: string | null;
  cooldownLabel: string | null;
  callCount: number;
  callFailures: number;
  callLatencyLabel: string;
  callLatencyAvgMs: number | null;
  callLatencyAvgLabel: string;
  tools: ToolUsageRow[];
  topTools: ToolUsageRow[];
  restTools: ToolUsageRow[];
  unavailableReason: string | null;
  errors: DiagnosticErrorEntry[];
}

function serverSortRank(row: Pick<ServerDiagnosticsRow, 'available' | 'circuitState'>): number {
  if (!row.available) return 0;
  if (row.circuitState === 'open') return 1;
  if (row.circuitState === 'half_open') return 2;
  return 3;
}

/** Map `/tools/status` server diagnostics into sorted display rows. */
export function serverDiagnosticsRows(
  servers?: Record<string, ToolServerDiagnostics> | null,
  now: number = Date.now(),
): ServerDiagnosticsRow[] {
  if (!servers) return [];
  return Object.entries(servers)
    .map(([key, server]) => {
      const available = Boolean(server.available);
      const circuitState = (server.circuit_state ?? '').trim().toLowerCase() || 'unknown';
      const lastError = server.last_error?.trim() || null;
      const lastCallError = server.last_call_error?.trim() || null;
      const unavailableReason = serverUnavailableReason(server);
      const tools = toolUsageRows(server.tools);
      const errors: DiagnosticErrorEntry[] = [];
      if (unavailableReason) {
        errors.push({ key: 'unavailable', label: '不可用原因', message: unavailableReason });
      }
      if (lastError && lastError !== unavailableReason) {
        errors.push({ key: 'discovery', label: '发现错误', message: lastError });
      }
      if (lastCallError && lastCallError !== unavailableReason && lastCallError !== lastError) {
        errors.push({ key: 'call', label: '调用错误', message: lastCallError });
      }
      return {
        key,
        label: serverLabel(key),
        available,
        statusLabel: available ? '可用' : '不可用',
        statusTone: available ? 'pill-teal' : 'pill-neutral',
        tileClass: available ? 'tile-teal' : 'tile-orange',
        circuitState,
        circuitLabel: circuitStateLabel(circuitState),
        circuitTone: circuitStateTone(circuitState),
        circuitFailureCount: server.circuit_failure_count ?? 0,
        toolCount: server.tool_count ?? 0,
        discoveryLatencyLabel: formatLatencyMs(server.discovery_latency_ms),
        discoverySummary: `发现 ${server.discovery_count ?? 0} 次 · 失败 ${server.discovery_failures ?? 0} 次`,
        lastCheckedAt: server.last_checked_at ?? null,
        lastCheckedLabel: formatDiagnosticTime(server.last_checked_at, now),
        lastCheckedTitle: formatLocalTimestamp(server.last_checked_at),
        lastError,
        lastCallError,
        nextRetryAt: server.next_retry_at ?? null,
        nextRetryLabel: server.next_retry_at
          ? formatDiagnosticTime(server.next_retry_at, now)
          : null,
        cooldownLabel: formatCooldownSeconds(server.circuit_remaining_cooldown_seconds),
        callCount: server.call_count ?? 0,
        callFailures: server.call_failures ?? 0,
        callLatencyLabel: formatLatencyMs(server.call_latency_ms),
        callLatencyAvgMs: server.call_latency_avg_ms ?? null,
        callLatencyAvgLabel: formatLatencyMs(server.call_latency_avg_ms),
        tools,
        topTools: tools.slice(0, TOP_TOOL_LIMIT),
        restTools: tools.slice(TOP_TOOL_LIMIT),
        unavailableReason,
        errors,
      };
    })
    .sort((a, b) => serverSortRank(a) - serverSortRank(b) || a.key.localeCompare(b.key));
}
