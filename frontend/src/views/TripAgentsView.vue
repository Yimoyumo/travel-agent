<script setup lang="ts">
import {
  ArrowLeft,
  ArrowRight,
  BedDouble,
  Bot,
  Check,
  ChevronRight,
  CircleCheck,
  Clock,
  Globe,
  Layers,
  LoaderCircle,
  MapPin,
  Search,
  Shield,
  ShieldCheck,
  Sparkles,
  TrainFront,
} from '@lucide/vue';
import { computed, nextTick, onMounted, watch } from 'vue';
import { useRoute } from 'vue-router';
import type { NodeTrace } from '@/api/types';
import TripSubnav from '@/components/TripSubnav.vue';
import { useAppStore } from '@/stores/app';
import { useTripsStore } from '@/stores/trips';
import {
  formatDateTime,
  formatElapsed,
  formatTime,
  relativeTime,
  workflowStatusLabel,
} from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const route = useRoute();
const tripsStore = useTripsStore();
const appStore = useAppStore();

const tripId = computed(() => String(route.params.tripId ?? ''));
const trip = computed(() => tripsStore.currentTrip);
const runtime = computed(() => trip.value?.runtime ?? null);

const nodeLabels: Record<string, string> = {
  clarify: '需求澄清',
  ask_clarification: '澄清问答',
  research: '并行查证',
  plan: '生成行程',
  enrich: '路线与天气增强',
  validate: '独立校验',
  repair: '修复行程',
  request_approval: '发起审批',
  approval: '用户审批',
  save: '保存交付包',
};

const agentByNode: Record<string, 'planner' | 'research' | 'validator'> = {
  clarify: 'planner',
  ask_clarification: 'planner',
  plan: 'planner',
  enrich: 'planner',
  repair: 'planner',
  request_approval: 'planner',
  approval: 'planner',
  save: 'planner',
  research: 'research',
  validate: 'validator',
};

const agentNames = {
  planner: 'Planner Agent',
  research: 'Research Agent',
  validator: 'Validator Agent',
};

function truncateDetail(detail?: string | null, maxLength = 72): string {
  if (!detail) return '';
  const normalized = detail.replace(/\s+/g, ' ').trim();
  if (normalized.length <= maxLength) return normalized;
  return `${normalized.slice(0, maxLength)}…`;
}

const traces = computed<NodeTrace[]>(() => {
  const list = runtime.value?.node_trace ?? [];
  return [...list].sort(
    (a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime(),
  );
});

const liveState = computed(() => tripsStore.liveTrips[tripId.value] ?? null);
const liveActive = computed(() => Boolean(liveState.value?.active));
const liveEvents = computed(() => liveState.value?.events ?? []);

interface TraceRow {
  timestamp: string;
  node: string;
  nodeLabel: string;
  agentName: string;
  agent: 'planner' | 'research' | 'validator';
  time: string;
  detail?: string | null;
  duration: string;
  active: boolean;
}

const persistedTraceRows = computed<TraceRow[]>(() => {
  const list = traces.value;
  const closingStatuses = new Set(['completed', 'cancelled', 'blocked', 'failed']);
  const isTerminal = closingStatuses.has(trip.value?.status ?? '');
  return list.map((entry, index) => {
    const next = list[index + 1];
    const start = new Date(entry.timestamp).getTime();
    const end = next ? new Date(next.timestamp).getTime() : null;
    const isLast = index === list.length - 1;
    const active = Boolean(isLast && !isTerminal);
    let duration = '—';
    if (end !== null && !Number.isNaN(start) && !Number.isNaN(end)) {
      duration = formatElapsed(Math.max(0, end - start));
    } else if (active) {
      duration = '进行中';
    }
    return {
      timestamp: entry.timestamp,
      node: entry.node,
      detail: entry.detail,
      time: formatTime(entry.timestamp),
      nodeLabel: nodeLabels[entry.node] ?? entry.node,
      agentName: agentNames[agentByNode[entry.node] ?? 'planner'],
      agent: agentByNode[entry.node] ?? 'planner',
      duration,
      active,
    };
  });
});

const liveTraceRows = computed<TraceRow[]>(() => {
  if (!liveActive.value || !liveEvents.value.length) return [];
  const rows: TraceRow[] = [];
  for (const event of liveEvents.value) {
    const payload = event.payload ?? {};
    if (event.type === 'node_started') {
      const node = payloadString(payload, 'node');
      if (!node) continue;
      const agent = agentByNode[node] ?? 'planner';
      rows.push({
        timestamp: event.created_at,
        node,
        nodeLabel: nodeLabels[node] ?? node,
        agentName: agentNames[agent],
        agent,
        time: formatTime(event.created_at),
        detail: '正在执行…',
        duration: '进行中',
        active: true,
      });
    } else if (event.type === 'node_finished') {
      const node = payloadString(payload, 'node');
      if (!node) continue;
      const agent = agentByNode[node] ?? 'planner';
      const detail = payloadString(payload, 'detail') ?? '已完成';
      const progress =
        typeof payload.progress === 'number'
          ? ` · ${Math.round(payload.progress * 100)}%`
          : '';
      const existing = [...rows]
        .reverse()
        .find((row) => row.node === node && row.active);
      if (existing) {
        existing.detail = `${detail}${progress}`;
        existing.duration = '完成';
        existing.active = false;
      } else {
        rows.push({
          timestamp: event.created_at,
          node,
          nodeLabel: nodeLabels[node] ?? node,
          agentName: agentNames[agent],
          agent,
          time: formatTime(event.created_at),
          detail: `${detail}${progress}`,
          duration: '完成',
          active: false,
        });
      }
    } else if (event.type === 'tool_call') {
      const tool = payloadString(payload, 'tool') ?? 'tool';
      const success = payload.success === true;
      const latency =
        typeof payload.latency_ms === 'number' ? `${payload.latency_ms}ms` : '—';
      rows.push({
        timestamp: event.created_at,
        node: `tool:${tool}`,
        nodeLabel: '工具调用',
        agentName: 'Research Agent',
        agent: 'research',
        time: formatTime(event.created_at),
        detail: `${tool} · ${success ? '成功' : '失败'}${latency !== '—' ? ` · ${latency}` : ''}`,
        duration: latency,
        active: false,
      });
    }
  }
  return rows.slice(-16);
});

const traceRows = computed<TraceRow[]>(() =>
  liveTraceRows.value.length ? liveTraceRows.value : persistedTraceRows.value,
);

function payloadString(payload: Record<string, unknown>, key: string): string | null {
  const value = payload[key];
  return typeof value === 'string' && value ? value : null;
}

const liveToolCallCount = computed(
  () => liveEvents.value.filter((event) => event.type === 'tool_call').length,
);
const totalToolCalls = computed(() => {
  const persisted = runtime.value?.metrics.tool_calls ?? 0;
  return persisted + (liveActive.value ? liveToolCallCount.value : 0);
});

function tracesFor(agent: 'planner' | 'research' | 'validator') {
  return traces.value.filter((entry) => (agentByNode[entry.node] ?? 'planner') === agent);
}

const plannerTraces = computed(() => tracesFor('planner'));
const researchTraces = computed(() => tracesFor('research'));
const validatorTraces = computed(() => tracesFor('validator'));

const currentStatusLabel = computed(() => {
  const live = liveState.value;
  if (live?.active) {
    const base = workflowStatusLabel(live.status ?? trip.value?.status ?? 'planning');
    if (live.current_node) {
      const nodeLabel = nodeLabels[live.current_node] ?? live.current_node;
      return `${base} · ${nodeLabel}`;
    }
    return base;
  }
  return workflowStatusLabel(trip.value?.status ?? 'clarifying');
});
const elapsedText = computed(() => {
  const elapsed = runtime.value?.metrics.elapsed_ms ?? 0;
  if (elapsed > 0) return formatElapsed(elapsed);
  if (traces.value.length) {
    const start = new Date(traces.value[0].timestamp).getTime();
    return formatElapsed(Math.max(0, Date.now() - start));
  }
  return '—';
});

const waitingApproval = computed(() => trip.value?.status === 'awaiting_approval');

const sourceRows = computed(() => {
  const map = appStore.toolsStatus?.availability ?? {};
  const defs = [
    { capability: 'train', label: '12306 · 城际交通', icon: TrainFront, tile: 'tile-blue' },
    { capability: 'poi', label: '高德地图 · POI 与路线', icon: MapPin, tile: 'tile-teal' },
    { capability: 'hotel', label: '飞猪 / Trip.com · 酒店', icon: BedDouble, tile: 'tile-orange' },
    { capability: 'web', label: 'Tavily · 攻略兜底', icon: Search, tile: 'tile-iris' },
  ];
  return defs.map((def) => {
    const info = map[def.capability];
    let text = '尚未检测';
    if (info) {
      text = info.available
        ? `可用${info.servers?.length ? ` · ${info.servers.join(' / ')}` : ''}`
        : `不可用${info.reason ? ` · ${info.reason}` : ''}`;
    }
    return {
      ...def,
      available: info?.available ?? false,
      statusText: text,
    };
  });
});

const recentLogs = computed(() => {
  const logs: Array<{ text: string; warn: boolean }> = [];
  for (const entry of [...traces.value].reverse()) {
    const label = nodeLabels[entry.node] ?? entry.node;
    if (entry.detail) {
      logs.push({ text: `${label}：${truncateDetail(entry.detail, 84)}`, warn: false });
    }
    if (logs.length >= 4) break;
  }
  for (const warning of trip.value?.validation?.warnings ?? []) {
    if (logs.length >= 5) break;
    logs.push({ text: `校验提醒：${warning.message}`, warn: true });
  }
  if (!logs.length) {
    logs.push({ text: `当前${currentStatusLabel.value}，等待执行节点返回结果。`, warn: false });
  }
  return logs;
});

const validationSummary = computed(() => {
  const validation = trip.value?.validation;
  return {
    status: validation?.status ?? null,
    hardErrors: validation?.hard_errors.length ?? 0,
    warnings: validation?.warnings.length ?? 0,
    gaps: validation?.evidence_gaps.length ?? 0,
  };
});

const agentState = computed(() => {
  const status = trip.value?.status ?? 'clarifying';
  return {
    planner: plannerTraces.value.length ? '已执行' : status === 'clarifying' ? '运行中' : '等待中',
    research: researchTraces.value.length ? '已完成' : status === 'researching' ? '运行中' : '未开始',
    validator: validatorTraces.value.length ? '已完成' : status === 'validating' ? '运行中' : '未开始',
  };
});

async function loadTrip(): Promise<void> {
  const id = tripId.value;
  if (!id) return;
  await tripsStore.fetchTrip(id);
  await tripsStore.syncTripLive(id);
  if (!appStore.toolsStatus) await appStore.fetchToolsStatus();
  await nextTick();
  enhanceMotion(document);
}

watch(tripId, loadTrip, { immediate: true });
onMounted(() => {
  enhanceMotion(document);
});
</script>

<template>
  <div class="trip-agents-view">
    <div v-if="tripsStore.currentLoading && !trip" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在加载执行状态…
    </div>

    <div v-else-if="tripsStore.currentError && !trip" class="error-banner">
      <span>{{ tripsStore.currentError }}</span>
      <router-link class="btn btn-ghost btn-sm" to="/trips">返回我的行程</router-link>
    </div>

    <template v-else-if="trip">
      <nav class="breadcrumb" aria-label="面包屑">
        <router-link to="/trips">我的行程</router-link>
        <chevron-right :size="14" />
        <router-link :to="`/trips/${trip.trip_id}`">
          {{ trip.itinerary?.title || trip.request?.raw_input?.slice(0, 20) || trip.trip_id }}
        </router-link>
        <chevron-right :size="14" />
        <span>执行状态</span>
      </nav>

      <div class="page-head">
        <div>
          <span class="pill" :class="waitingApproval ? 'pill-orange' : 'pill-teal'" style="margin-bottom: 10px">
            <loader-circle v-if="!waitingApproval" class="spin" :size="13" />
            <clock v-else :size="13" />
            {{ currentStatusLabel }}
          </span>
          <h1><bot :size="28" />Agent 执行状态</h1>
          <p>
            {{ trip.itinerary?.title || trip.request?.raw_input?.slice(0, 28) || '未命名行程' }} · 第
            {{ trip.revision }} 版 · 3 个 Agent 与确定性服务协同执行
          </p>
        </div>
        <div style="display: flex; gap: 10px; flex-wrap: wrap">
          <router-link class="btn btn-ghost" :to="`/trips/${trip.trip_id}`">
            <arrow-left :size="15" />返回行程详情
          </router-link>
          <router-link class="btn btn-primary" :to="`/trips/${trip.trip_id}/approval`">
            <shield :size="15" />查看校验与审批
          </router-link>
        </div>
      </div>

      <trip-subnav :trip-id="trip.trip_id" active="agents" />

      <section class="metric-strip" aria-label="运行概览">
        <div class="metric-card">
          <span class="tile tile-orange"><clock :size="19" /></span>
          <div><span>当前阶段</span><b>{{ currentStatusLabel }}</b></div>
        </div>
        <div class="metric-card">
          <span class="tile tile-teal"><clock :size="19" /></span>
          <div><span>运行耗时</span><b class="num">{{ elapsedText }}</b></div>
        </div>
        <div class="metric-card">
          <span class="tile tile-blue"><layers :size="19" /></span>
          <div><span>工具调用</span><b class="num">{{ totalToolCalls }} 次</b></div>
        </div>
        <div class="metric-card">
          <span class="tile tile-green"><shield-check :size="19" /></span>
          <div><span>证据条数</span><b class="num">{{ trip.evidence_count }} 条</b></div>
        </div>
      </section>

      <section class="agent-grid" aria-label="Agent 状态">
        <!-- Planner -->
        <article class="agent-card is-planner">
          <div class="agent-head">
            <span class="tile"><sparkles :size="20" /></span>
            <div class="agent-id">
              <h3>Planner Agent</h3>
              <p>主控编排 · 澄清 · 行程生成与修复</p>
            </div>
            <span class="agent-state" :class="agentState.planner === '运行中' ? 'waiting' : 'done'">
              <circle-check v-if="agentState.planner !== '运行中'" :size="13" />
              <loader-circle v-else class="spin" :size="13" />
              {{ agentState.planner }}
            </span>
          </div>
          <div class="agent-body">
            <ol v-if="plannerTraces.length" class="agent-steps">
              <li v-for="entry in plannerTraces.slice(-4)" :key="entry.timestamp + entry.node" class="agent-step">
                <span class="dot"><check :size="12" /></span>
                <div>
                  <strong>{{ nodeLabels[entry.node] ?? entry.node }}</strong>
                  <span>{{ truncateDetail(entry.detail) || '已完成' }}</span>
                </div>
                <em>{{ formatTime(entry.timestamp) }}</em>
              </li>
            </ol>
            <p v-else class="empty-hint">等待开始执行。</p>
            <p v-if="waitingApproval" class="agent-foot">
              <loader-circle class="spin" :size="14" />等待用户审批，批准后触发 save-itinerary 写工具
            </p>
            <p v-else class="agent-foot">
              <circle-check :size="14" />修复次数 {{ runtime?.repair_count ?? 0 }} / {{ runtime?.max_repairs ?? 1 }}
            </p>
          </div>
        </article>

        <!-- Research -->
        <article class="agent-card is-research">
          <div class="agent-head">
            <span class="tile"><search :size="20" /></span>
            <div class="agent-id">
              <h3>Research Agent</h3>
              <p>并行查数 · 证据归一化</p>
            </div>
            <span class="agent-state" :class="agentState.research === '运行中' ? 'waiting' : 'done'">
              <circle-check v-if="agentState.research !== '运行中'" :size="13" />
              <loader-circle v-else class="spin" :size="13" />
              {{ agentState.research }}
            </span>
          </div>
          <div class="agent-body">
            <div class="tool-rows">
              <div v-for="row in sourceRows" :key="row.capability" class="tool-row">
                <span class="tile" :class="row.tile">
                  <component :is="row.icon" :size="14" />
                </span>
                <div class="tool-name">
                  <strong>{{ row.label }}</strong>
                  <span>{{ row.statusText }}</span>
                </div>
                <span class="pill" :class="row.available ? 'pill-teal' : 'pill-neutral'">
                  {{ row.available ? '可用' : '不可用' }}
                </span>
              </div>
            </div>
            <p class="agent-foot">
              <circle-check :size="14" />
              {{ trip.evidence_count }} 条证据 · {{ trip.candidate_count }} 个候选
              <template v-if="researchTraces.length">
                · {{ researchTraces.length }} 次查证
              </template>
            </p>
          </div>
        </article>

        <!-- Validator -->
        <article class="agent-card is-validator">
          <div class="agent-head">
            <span class="tile"><shield :size="20" /></span>
            <div class="agent-id">
              <h3>Validator Agent</h3>
              <p>独立审查 · 确定性校验</p>
            </div>
            <span class="agent-state" :class="agentState.validator === '运行中' ? 'waiting' : 'done'">
              <circle-check v-if="agentState.validator !== '运行中'" :size="13" />
              <loader-circle v-else class="spin" :size="13" />
              {{ agentState.validator }}
            </span>
          </div>
          <div class="agent-body">
            <ol class="agent-steps">
              <li v-for="entry in validatorTraces" :key="entry.timestamp + entry.node" class="agent-step">
                <span class="dot"><check :size="12" /></span>
                <div>
                  <strong>{{ nodeLabels[entry.node] ?? entry.node }}</strong>
                  <span>{{ truncateDetail(entry.detail) || '已完成' }}</span>
                </div>
                <em>{{ formatTime(entry.timestamp) }}</em>
              </li>
              <template v-if="!validatorTraces.length">
                <li class="agent-step">
                  <span class="dot"><clock :size="12" /></span>
                  <div><strong>等待独立校验</strong><span>行程生成后进入校验节点</span></div>
                </li>
              </template>
            </ol>
            <p v-if="trip.validation" class="agent-foot">
              <circle-check :size="14" />硬约束错误 {{ validationSummary.hardErrors }} · 提醒
              {{ validationSummary.warnings }} · 待确认 {{ validationSummary.gaps }}
            </p>
            <p v-else class="agent-foot"><clock :size="14" />校验尚未开始</p>
          </div>
        </article>
      </section>

      <div class="trace-layout">
        <section class="panel-card" aria-labelledby="trace-title">
          <div class="panel-title">
            <h2 id="trace-title"><layers :size="20" />执行轨迹</h2>
            <span class="panel-sub">
              共 {{ traceRows.length }} 个节点 · 最近更新
              {{ runtime?.updated_at ? formatDateTime(runtime.updated_at) : '—' }}
            </span>
          </div>
          <ol v-if="traceRows.length" class="trace-list">
            <li
              v-for="row in traceRows"
              :key="row.timestamp + row.node"
              class="trace-row"
              :class="{ 'is-active': row.active }"
            >
              <time>{{ row.time }}</time>
              <span class="trace-dot">
                <loader-circle v-if="row.active" :size="12" />
                <check v-else :size="12" />
              </span>
              <div class="trace-main">
                <strong>{{ row.node }} · {{ row.nodeLabel }}</strong>
                <span>{{ truncateDetail(row.detail, 96) || row.agentName }}</span>
              </div>
              <span class="trace-dur">{{ row.duration }}</span>
            </li>
          </ol>
          <div v-else class="empty-state-inline">
            <loader-circle class="spin" :size="20" />
            <div>
              <strong>{{ currentStatusLabel }}</strong>
              <p>尚无节点轨迹，图执行后会自动记录在这里。</p>
            </div>
          </div>
        </section>

        <aside class="side-stack" aria-label="最近动态与下一步">
          <section class="panel-card">
            <div class="panel-title">
              <h3><globe :size="18" />最近动态</h3>
              <span class="panel-sub">{{ relativeTime(runtime?.updated_at) }}</span>
            </div>
            <ul class="log-mini">
              <li v-for="(log, index) in recentLogs" :key="index" :class="{ 'is-warn': log.warn }">
                <shield v-if="log.warn" :size="14" />
                <circle-check v-else :size="14" />
                <span>{{ log.text }}</span>
              </li>
            </ul>
          </section>

          <section class="cta-panel">
            <template v-if="waitingApproval">
              <h3><shield :size="18" />下一步：等待你的审批</h3>
              <p>行程已校验通过。批准后才会执行保存并生成交付包，所有动作都会写入审计日志。</p>
              <router-link class="btn btn-block" :to="`/trips/${trip.trip_id}/approval`">
                <arrow-right :size="15" />前往校验与审批
              </router-link>
            </template>
            <template v-else>
              <h3><sparkles :size="18" />继续查看行程</h3>
              <p>查看每日安排、预算与校验结论，或回到我的行程列表。</p>
              <router-link class="btn btn-block" :to="`/trips/${trip.trip_id}`">
                <arrow-right :size="15" />返回行程详情
              </router-link>
            </template>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>
