import { describe, expect, it } from 'vitest';
import type { ToolCallSnapshot, ToolServerDiagnostics } from '@/api/types';
import {
  circuitStateLabel,
  circuitStateTone,
  formatCooldownSeconds,
  formatDiagnosticTime,
  formatLatencyMs,
  serverDiagnosticsRows,
  serverLabel,
  serverUnavailableReason,
  toolUsageRows,
} from '@/utils/mcpDiagnostics';

function toolSnapshot(overrides: Partial<ToolCallSnapshot> = {}): ToolCallSnapshot {
  return {
    tool_name: 'search-pois',
    call_count: 1,
    call_failures: 0,
    last_call_at: null,
    last_call_success_at: null,
    last_error: null,
    call_latency_ms: null,
    call_latency_total_ms: 0,
    call_latency_avg_ms: null,
    ...overrides,
  };
}

function serverDiagnostics(
  overrides: Partial<ToolServerDiagnostics> = {},
): ToolServerDiagnostics {
  return {
    available: true,
    tool_count: 2,
    last_checked_at: '2026-12-21T11:55:00Z',
    last_error: null,
    next_retry_at: null,
    discovery_latency_ms: 42.4,
    discovery_count: 3,
    discovery_failures: 0,
    call_count: 5,
    call_failures: 1,
    last_call_error: null,
    call_latency_ms: 120,
    call_latency_avg_ms: 240.5,
    tools: {},
    circuit_state: 'closed',
    circuit_failure_count: 0,
    circuit_remaining_cooldown_seconds: null,
    ...overrides,
  };
}

describe('mcp diagnostics helpers', () => {
  it('maps known server keys to friendly labels and keeps unknown keys', () => {
    expect(serverLabel('amap')).toBe('高德');
    expect(serverLabel('fliggy')).toBe('飞猪 FlyAI');
    expect(serverLabel('trip')).toBe('Trip.com');
    expect(serverLabel('train')).toBe('12306');
    expect(serverLabel('tavily')).toBe('Tavily');
    expect(serverLabel('AMAP')).toBe('高德');
    expect(serverLabel('custom-server')).toBe('custom-server');
  });

  it('maps circuit breaker states to labels and tones', () => {
    expect(circuitStateLabel('closed')).toBe('正常');
    expect(circuitStateLabel('open')).toBe('已熔断');
    expect(circuitStateLabel('half_open')).toBe('半开');
    expect(circuitStateLabel('unknown')).toBe('未知');
    expect(circuitStateLabel(null)).toBe('未知');
    expect(circuitStateLabel('mystery')).toBe('未知');

    expect(circuitStateTone('closed')).toBe('pill-teal');
    expect(circuitStateTone('open')).toBe('pill-coral');
    expect(circuitStateTone('half_open')).toBe('pill-orange');
    expect(circuitStateTone('unknown')).toBe('pill-neutral');
    expect(circuitStateTone(undefined)).toBe('pill-neutral');
  });

  it('formats latency values deterministically', () => {
    expect(formatLatencyMs(null)).toBe('—');
    expect(formatLatencyMs(undefined)).toBe('—');
    expect(formatLatencyMs(Number.NaN)).toBe('—');
    expect(formatLatencyMs(-5)).toBe('—');
    expect(formatLatencyMs(0)).toBe('0 ms');
    expect(formatLatencyMs(8.46)).toBe('8.5 ms');
    expect(formatLatencyMs(42.4)).toBe('42 ms');
    expect(formatLatencyMs(1500)).toBe('1.50 s');
  });

  it('formats relative and fallback diagnostic times with an injected clock', () => {
    const now = Date.parse('2026-12-21T12:00:00Z');
    expect(formatDiagnosticTime(null, now)).toBe('—');
    expect(formatDiagnosticTime('2026-12-21T11:59:30Z', now)).toBe('刚刚');
    expect(formatDiagnosticTime('2026-12-21T11:55:00Z', now)).toBe('5 分钟前');
    expect(formatDiagnosticTime('2026-12-21T09:00:00Z', now)).toBe('3 小时前');
    expect(formatDiagnosticTime('2026-12-21T12:05:00Z', now)).toBe('5 分钟后');
    expect(formatDiagnosticTime('2026-12-19T08:05:00Z', now)).toMatch(
      /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/,
    );
    expect(formatDiagnosticTime('not-a-timestamp', now)).toBe('not-a-timestamp');
  });

  it('formats circuit cooldown durations', () => {
    expect(formatCooldownSeconds(null)).toBeNull();
    expect(formatCooldownSeconds(0)).toBeNull();
    expect(formatCooldownSeconds(-3)).toBeNull();
    expect(formatCooldownSeconds(0.2)).toBe('1 秒');
    expect(formatCooldownSeconds(45)).toBe('45 秒');
    expect(formatCooldownSeconds(90)).toBe('2 分钟');
    expect(formatCooldownSeconds(3600)).toBe('1 小时');
    expect(formatCooldownSeconds(3900)).toBe('1 小时 5 分钟');
  });

  it('chooses a clear unavailable reason by precedence', () => {
    expect(serverUnavailableReason(serverDiagnostics({ available: true }))).toBeNull();
    expect(
      serverUnavailableReason(
        serverDiagnostics({ available: false, last_error: '  连接超时  ' }),
      ),
    ).toBe('连接超时');
    expect(
      serverUnavailableReason(
        serverDiagnostics({
          available: false,
          last_error: '   ',
          circuit_state: 'open',
          circuit_remaining_cooldown_seconds: 45,
        }),
      ),
    ).toBe('服务熔断冷却中（剩余 45 秒）');
    expect(
      serverUnavailableReason(
        serverDiagnostics({
          available: false,
          circuit_state: 'open',
          circuit_remaining_cooldown_seconds: null,
        }),
      ),
    ).toBe('服务熔断冷却中');
    expect(
      serverUnavailableReason(
        serverDiagnostics({
          available: false,
          circuit_state: 'closed',
          last_call_error: '上游 502',
        }),
      ),
    ).toBe('上游 502');
    expect(
      serverUnavailableReason(
        serverDiagnostics({ available: false, circuit_state: 'closed' }),
      ),
    ).toBe('服务暂不可用');
  });

  it('sorts tool snapshots by traffic and failures', () => {
    const rows = toolUsageRows({
      slow: toolSnapshot({ tool_name: 'slow-tool', call_count: 2, call_failures: 0 }),
      flaky: toolSnapshot({ tool_name: 'flaky-tool', call_count: 2, call_failures: 2 }),
      busy: toolSnapshot({ tool_name: 'busy-tool', call_count: 9, call_failures: 1 }),
      blankName: toolSnapshot({ tool_name: '', call_count: 0, call_failures: 0 }),
    });
    expect(rows.map((row) => row.toolName)).toEqual([
      'busy-tool',
      'flaky-tool',
      'slow-tool',
      'blankName',
    ]);
    expect(toolUsageRows(undefined)).toEqual([]);
  });

  it('maps and sorts server diagnostics rows with metrics and errors', () => {
    const now = Date.parse('2026-12-21T12:00:00Z');
    const tools: Record<string, ToolCallSnapshot> = {};
    for (let index = 0; index < 6; index += 1) {
      tools[`tool-${index}`] = toolSnapshot({
        tool_name: `tool-${index}`,
        call_count: index,
        call_failures: index % 2,
      });
    }
    const rows = serverDiagnosticsRows(
      {
        fliggy: serverDiagnostics({ tools }),
        amap: serverDiagnostics({
          available: false,
          circuit_state: 'open',
          last_error: 'discover failed',
          circuit_remaining_cooldown_seconds: 30,
          next_retry_at: '2026-12-21T12:05:00Z',
        }),
        trip: serverDiagnostics({ circuit_state: 'half_open' }),
        train: serverDiagnostics({ available: true, circuit_state: 'closed' }),
        custom: serverDiagnostics({
          available: false,
          circuit_state: 'closed',
          last_error: null,
          last_call_error: null,
        }),
      },
      now,
    );

    expect(rows.map((row) => row.key)).toEqual(['amap', 'custom', 'trip', 'fliggy', 'train']);
    expect(rows.map((row) => row.label)).toEqual([
      '高德',
      'custom',
      'Trip.com',
      '飞猪 FlyAI',
      '12306',
    ]);

    const amap = rows[0];
    expect(amap.available).toBe(false);
    expect(amap.statusLabel).toBe('不可用');
    expect(amap.statusTone).toBe('pill-neutral');
    expect(amap.tileClass).toBe('tile-orange');
    expect(amap.circuitLabel).toBe('已熔断');
    expect(amap.circuitTone).toBe('pill-coral');
    expect(amap.toolCount).toBe(2);
    expect(amap.discoveryLatencyLabel).toBe('42 ms');
    expect(amap.lastCheckedLabel).toBe('5 分钟前');
    expect(amap.discoverySummary).toBe('发现 3 次 · 失败 0 次');
    expect(amap.cooldownLabel).toBe('30 秒');
    expect(amap.nextRetryAt).toBe('2026-12-21T12:05:00Z');
    expect(amap.nextRetryLabel).toBe('5 分钟后');
    expect(amap.unavailableReason).toBe('discover failed');
    expect(amap.errors).toEqual([
      { key: 'unavailable', label: '不可用原因', message: 'discover failed' },
    ]);
    expect(amap.lastCheckedTitle).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);

    const custom = rows[1];
    expect(custom.unavailableReason).toBe('服务暂不可用');
    expect(custom.errors).toEqual([
      { key: 'unavailable', label: '不可用原因', message: '服务暂不可用' },
    ]);

    const trip = rows[2];
    expect(trip.available).toBe(true);
    expect(trip.statusLabel).toBe('可用');
    expect(trip.statusTone).toBe('pill-teal');
    expect(trip.circuitLabel).toBe('半开');
    expect(trip.circuitTone).toBe('pill-orange');
    expect(trip.errors).toEqual([]);

    const fliggy = rows[3];
    expect(fliggy.tools).toHaveLength(6);
    expect(fliggy.topTools.map((tool) => tool.toolName)).toEqual([
      'tool-5',
      'tool-4',
      'tool-3',
      'tool-2',
    ]);
    expect(fliggy.restTools.map((tool) => tool.toolName)).toEqual(['tool-1', 'tool-0']);
    expect(fliggy.tools[0].avgLatencyLabel).toBe('—');
    expect(fliggy.callLatencyAvgLabel).toBe('241 ms');

    expect(serverDiagnosticsRows(undefined, now)).toEqual([]);
    expect(serverDiagnosticsRows({}, now)).toEqual([]);
  });

  it('includes discovery, call, and unavailable errors without duplicates', () => {
    const rows = serverDiagnosticsRows({
      amap: serverDiagnostics({
        available: false,
        last_error: 'discovery down',
        last_call_error: 'call down',
      }),
    });
    expect(rows[0].errors).toEqual([
      { key: 'unavailable', label: '不可用原因', message: 'discovery down' },
      { key: 'call', label: '调用错误', message: 'call down' },
    ]);

    const availableRows = serverDiagnosticsRows({
      amap: serverDiagnostics({
        available: true,
        last_error: 'old discovery warning',
        last_call_error: 'last call failed',
      }),
    });
    expect(availableRows[0].errors).toEqual([
      { key: 'discovery', label: '发现错误', message: 'old discovery warning' },
      { key: 'call', label: '调用错误', message: 'last call failed' },
    ]);
  });
});
