<script setup lang="ts">
import {
  Activity,
  BedDouble,
  CircleCheck,
  Cloud,
  Compass,
  Globe,
  Layers,
  LoaderCircle,
  MapPin,
  Navigation,
  RefreshCw,
  Route,
  Search,
  Server,
  Shield,
  Ticket,
  TrainFront,
  TriangleExclamationPoint,
  Wifi,
} from '@lucide/vue';
import { computed, nextTick, onMounted } from 'vue';
import { useAppStore } from '@/stores/app';
import { serverDiagnosticsRows } from '@/utils/mcpDiagnostics';
import { enhanceMotion } from '@/utils/motion';

const appStore = useAppStore();

const capabilityMeta: Record<
  string,
  { label: string; icon: typeof Compass; tile: string }
> = {
  train: { label: '12306 · 城际交通', icon: TrainFront, tile: 'tile-blue' },
  route: { label: '高德 · 路线规划', icon: Route, tile: 'tile-teal' },
  weather: { label: '高德 · 天气', icon: Cloud, tile: 'tile-blue' },
  poi: { label: '高德 · POI 搜索', icon: MapPin, tile: 'tile-teal' },
  hotel: { label: '酒店查询', icon: BedDouble, tile: 'tile-orange' },
  ticket: { label: '门票查询', icon: Ticket, tile: 'tile-yellow' },
  web: { label: 'Tavily · 攻略检索', icon: Globe, tile: 'tile-iris' },
  geocode: { label: '地理编码', icon: Navigation, tile: 'tile-teal' },
  reverse_geocode: { label: '逆地理编码', icon: Navigation, tile: 'tile-teal' },
  poi_detail: { label: 'POI 详情', icon: MapPin, tile: 'tile-teal' },
  nearby: { label: '周边搜索', icon: Search, tile: 'tile-teal' },
  distance: { label: '距离测量', icon: Route, tile: 'tile-teal' },
  nav_link: { label: '导航链接', icon: Navigation, tile: 'tile-blue' },
  taxi_link: { label: '打车链接', icon: Navigation, tile: 'tile-orange' },
  personal_map: { label: '专属地图', icon: MapPin, tile: 'tile-coral' },
};

const capabilityRows = computed(() =>
  appStore.availabilityList.map((item) => ({
    ...item,
    label: capabilityMeta[item.capability]?.label ?? item.capability,
    icon: capabilityMeta[item.capability]?.icon ?? Compass,
    tile: capabilityMeta[item.capability]?.tile ?? 'tile-teal',
  })),
);

const registeredCount = computed(() => appStore.toolsStatus?.registered.length ?? 0);
const serverRows = computed(() =>
  serverDiagnosticsRows(appStore.toolsStatus?.servers, Date.now()),
);

async function refresh(force: boolean): Promise<void> {
  await appStore.fetchToolsStatus(force);
  await nextTick();
  enhanceMotion(document);
}

onMounted(async () => {
  await refresh(false);
});
</script>

<template>
  <div class="tools-view">
    <div class="page-head">
      <div>
        <span class="pill pill-teal" style="margin-bottom: 10px"><layers :size="13" />MCP 数据源</span>
        <h1><layers :size="28" />工具状态</h1>
        <p>查看已注册的工具能力与 MCP 数据源可用性，数据来自后端 `/tools/status`。</p>
      </div>
      <button
        class="btn btn-ghost"
        type="button"
        :disabled="appStore.toolsLoading"
        title="强制重新发现 MCP 工具"
        @click="refresh(true)"
      >
        <refresh-cw :size="15" :class="{ spin: appStore.toolsLoading }" />刷新状态
      </button>
    </div>

    <div v-if="appStore.toolsError" class="error-banner">
      <span>{{ appStore.toolsError }}</span>
      <button class="btn btn-ghost btn-sm" type="button" @click="refresh(true)">重试</button>
    </div>

    <section class="metric-strip" aria-label="工具概览">
      <div class="metric-card">
        <span class="tile tile-teal"><layers :size="19" /></span>
        <div><span>已注册工具</span><b class="num">{{ registeredCount }} 个</b></div>
      </div>
      <div class="metric-card">
        <span class="tile tile-green"><wifi :size="19" /></span>
        <div><span>可用能力</span><b class="num">{{ appStore.availableCount }} / {{ appStore.totalCount }}</b></div>
      </div>
      <div class="metric-card">
        <span class="tile tile-blue"><shield :size="19" /></span>
        <div><span>查询策略</span><b>只读 · 不代订</b></div>
      </div>
      <div class="metric-card">
        <span class="tile tile-orange"><loader-circle :size="19" :class="{ spin: appStore.toolsLoading }" /></span>
        <div>
          <span>后端状态</span>
          <b>{{ appStore.toolsStatus ? '已连接' : appStore.toolsLoading ? '检测中' : '未连接' }}</b>
        </div>
      </div>
    </section>

    <div v-if="appStore.toolsLoading && !appStore.toolsStatus" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在检测工具可用性…
    </div>

    <template v-else-if="appStore.toolsStatus">
      <section class="panel-card" aria-labelledby="capabilities-title">
        <div class="panel-title">
          <h2 id="capabilities-title"><compass :size="20" />能力可用性</h2>
          <span class="panel-sub">共 {{ capabilityRows.length }} 项能力</span>
        </div>
        <div v-if="capabilityRows.length" class="capability-grid">
          <article
            v-for="row in capabilityRows"
            :key="row.capability"
            class="capability-card"
            :class="{ 'is-unavailable': !row.available }"
          >
            <span class="tile" :class="row.tile">
              <component :is="row.icon" :size="18" />
            </span>
            <div class="capability-info">
              <strong>{{ row.label }}</strong>
              <span v-if="row.available">
                {{ row.servers?.length ? row.servers.join(' / ') : '已连接' }}
              </span>
              <span v-else>{{ row.reason || '未配置可用数据源' }}</span>
            </div>
            <span class="pill" :class="row.available ? 'pill-teal' : 'pill-neutral'">
              <circle-check v-if="row.available" :size="12" />
              <triangle-exclamation-point v-else :size="12" />
              {{ row.available ? '可用' : '不可用' }}
            </span>
          </article>
        </div>
        <p v-else class="empty-hint">后端暂未返回能力可用性信息。</p>
      </section>

      <section class="panel-card" style="margin-top: 22px" aria-labelledby="servers-title">
        <div class="panel-title">
          <h2 id="servers-title"><server :size="20" />MCP 服务诊断</h2>
          <span class="panel-sub">
            {{ serverRows.length ? `共 ${serverRows.length} 个服务` : '暂无诊断数据' }}
          </span>
        </div>
        <div v-if="serverRows.length" class="server-grid">
          <article
            v-for="row in serverRows"
            :key="row.key"
            class="server-card"
            :class="{ 'is-unavailable': !row.available }"
          >
            <div class="server-card-head">
              <div class="server-identity">
                <span class="tile" :class="row.tileClass">
                  <server :size="18" />
                </span>
                <div class="server-name">
                  <strong>{{ row.label }}</strong>
                  <small>{{ row.key }}</small>
                </div>
              </div>
              <div class="server-badges">
                <span class="pill" :class="row.statusTone">
                  <circle-check v-if="row.available" :size="12" />
                  <triangle-exclamation-point v-else :size="12" />
                  {{ row.statusLabel }}
                </span>
                <span class="pill" :class="row.circuitTone">
                  <shield :size="12" />{{ row.circuitLabel }}
                </span>
              </div>
            </div>

            <div class="server-meta">
              <div class="server-meta-item">
                <span>发现工具</span>
                <b class="num">{{ row.toolCount }} 个</b>
              </div>
              <div class="server-meta-item">
                <span>发现耗时</span>
                <b class="num">{{ row.discoveryLatencyLabel }}</b>
              </div>
              <div class="server-meta-item">
                <span>最近检查</span>
                <b :title="row.lastCheckedTitle">{{ row.lastCheckedLabel }}</b>
              </div>
              <div class="server-meta-item">
                <span>调用次数</span>
                <b class="num">{{ row.callCount }} 次</b>
              </div>
              <div class="server-meta-item">
                <span>调用失败</span>
                <b class="num">{{ row.callFailures }} 次</b>
              </div>
              <div class="server-meta-item">
                <span>平均耗时</span>
                <b class="num">{{ row.callLatencyAvgLabel }}</b>
              </div>
            </div>

            <div class="server-subline">
              <span>{{ row.discoverySummary }}</span>
              <span v-if="row.circuitFailureCount">熔断计数 {{ row.circuitFailureCount }}</span>
              <span v-if="row.cooldownLabel">冷却剩余 {{ row.cooldownLabel }}</span>
              <span v-if="row.nextRetryLabel">下次重试 {{ row.nextRetryLabel }}</span>
            </div>

            <ul v-if="row.errors.length" class="server-errors">
              <li v-for="entry in row.errors" :key="entry.key" class="server-error">
                <b>{{ entry.label }}</b>
                <span>{{ entry.message }}</span>
              </li>
            </ul>

            <div v-if="row.tools.length" class="server-tools">
              <div class="server-tools-head">
                <span><activity :size="13" />工具调用</span>
                <span>{{ row.tools.length }} 个</span>
              </div>
              <ul class="server-tool-list">
                <li v-for="tool in row.topTools" :key="tool.key" class="server-tool-row">
                  <code>{{ tool.toolName }}</code>
                  <span class="server-tool-metrics">
                    {{ tool.callCount }} 次<template v-if="tool.callFailures > 0">
                      · {{ tool.callFailures }} 失败</template>
                    · {{ tool.avgLatencyLabel }}
                  </span>
                  <small v-if="tool.lastError" class="server-tool-error">{{ tool.lastError }}</small>
                </li>
              </ul>
              <details v-if="row.restTools.length" class="server-tools-more">
                <summary>展开其余 {{ row.restTools.length }} 个工具</summary>
                <ul class="server-tool-list">
                  <li v-for="tool in row.restTools" :key="tool.key" class="server-tool-row">
                    <code>{{ tool.toolName }}</code>
                    <span class="server-tool-metrics">
                      {{ tool.callCount }} 次<template v-if="tool.callFailures > 0">
                        · {{ tool.callFailures }} 失败</template>
                      · {{ tool.avgLatencyLabel }}
                    </span>
                    <small v-if="tool.lastError" class="server-tool-error">{{ tool.lastError }}</small>
                  </li>
                </ul>
              </details>
            </div>
          </article>
        </div>
        <p v-else class="empty-hint">
          后端暂未返回 MCP 服务诊断信息（旧版本后端或尚未执行发现）。
        </p>
      </section>

      <section class="panel-card" style="margin-top: 22px">
        <div class="panel-title">
          <h3><layers :size="18" />已注册工具</h3>
          <span class="panel-sub">{{ appStore.toolsStatus.registered.length }} 个</span>
        </div>
        <ul class="source-row" style="margin-top: 0">
          <li v-for="name in appStore.toolsStatus.registered" :key="name" class="source-chip">
            <i />{{ name }}
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>
