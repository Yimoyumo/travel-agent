<script setup lang="ts">
import {
  ArrowLeft,
  CalendarDays,
  ChevronRight,
  CircleCheck,
  Code,
  Download,
  ExternalLink,
  Eye,
  FileText,
  Image,
  Package,
  Shield,
  Users,
} from '@lucide/vue';
import { computed, nextTick, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { api } from '@/api/client';
import TripSubnav from '@/components/TripSubnav.vue';
import { useTripsStore } from '@/stores/trips';
import { budgetDisplay, formatDateTime, formatMoney } from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const route = useRoute();
const tripsStore = useTripsStore();

const tripId = computed(() => String(route.params.tripId ?? ''));
const trip = computed(() => tripsStore.currentTrip);
const packageView = computed(() => tripsStore.packages[tripId.value] ?? null);
const packageLoading = computed(() => Boolean(tripsStore.packageLoading[tripId.value]));
const packageError = computed(() => tripsStore.packageError[tripId.value] ?? null);

const fileDescriptions: Record<string, string> = {
  'itinerary.html': '精简离线行程指南 · 主视图',
  'itinerary.md': '随身文字版行程卡',
  'itinerary.ics': '可导入手机 / 日历应用',
  'trip.json': '完整行程结构化数据',
  'evidence.json': '完整证据与溯源数据',
  'budget.md': '预算汇总与待确认费用',
  'booking-checklist.md': '预订与确认清单',
  'manifest.json': '文件哈希、大小与版本清单',
};

const fileIcons: Record<string, typeof FileText> = {
  'itinerary.html': Image,
  'itinerary.md': FileText,
  'itinerary.ics': CalendarDays,
  'trip.json': Code,
  'evidence.json': Shield,
  'budget.md': FileText,
  'booking-checklist.md': CalendarDays,
  'manifest.json': Code,
};

const fileTiles: Record<string, string> = {
  'itinerary.html': 'tile-coral',
  'itinerary.md': 'tile-blue',
  'itinerary.ics': 'tile-iris',
  'trip.json': 'tile-teal',
  'evidence.json': 'tile-green',
  'budget.md': 'tile-orange',
  'booking-checklist.md': 'tile-yellow',
  'manifest.json': 'tile-rose',
};

const files = computed(() => packageView.value?.files ?? []);

function fileEntry(filename: string): Record<string, unknown> | undefined {
  return packageView.value?.file_entries.find((entry) => entry.path === filename);
}

function formatBytes(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return '';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function fileSize(filename: string): string {
  const entry = fileEntry(filename);
  if (!entry) return '';
  const size = entry.size_bytes ?? entry.size ?? entry.bytes;
  return formatBytes(size);
}

function fileDescription(filename: string): string {
  const base = fileDescriptions[filename] ?? '交付包文件';
  const size = fileSize(filename);
  return size ? `${base} · ${size}` : base;
}

const totalSize = computed(() => {
  let total = 0;
  for (const entry of packageView.value?.file_entries ?? []) {
    const size = entry.size_bytes ?? entry.size ?? entry.bytes;
    if (typeof size === 'number' && Number.isFinite(size)) total += size;
  }
  return formatBytes(total);
});

const shortHash = computed(() => {
  const hash = packageView.value?.content_hash || '';
  if (!hash) return '—';
  return hash.length > 18 ? `${hash.slice(0, 12)}…${hash.slice(-6)}` : hash;
});

const packageGeneratedAt = computed(() => {
  const manifest = packageView.value?.manifest;
  if (!manifest) return null;
  for (const key of ['generated_at', 'created_at', 'saved_at']) {
    const value = manifest[key];
    if (typeof value === 'string' && value) return value;
  }
  return null;
});

const tripTitle = computed(() => {
  const title = trip.value?.itinerary?.title?.trim();
  if (title) return title;
  return trip.value?.request?.raw_input?.slice(0, 26) || '未命名行程';
});

const budgetState = computed(() => budgetDisplay(trip.value?.itinerary?.budget));

function budgetValueText(value: number | null | undefined): string {
  if (value === null) return '待确认';
  if (value === undefined) return '—';
  return formatMoney(value, trip.value?.itinerary?.budget.currency ?? 'CNY');
}

function previewUrl(filename: string): string {
  return api.packageFileUrl(tripId.value, filename);
}

function downloadUrl(filename: string): string {
  return api.packageFileUrl(tripId.value, filename, true);
}

function openPreview(filename: string): void {
  window.open(previewUrl(filename), '_blank', 'noopener,noreferrer');
}

const previewingMd = ref<string | null>(null);
const mdContent = ref('');
const mdLoading = ref(false);

async function toggleMarkdownPreview(filename: string): Promise<void> {
  if (previewingMd.value === filename) {
    previewingMd.value = null;
    return;
  }
  previewingMd.value = filename;
  mdLoading.value = true;
  mdContent.value = '';
  try {
    const response = await fetch(previewUrl(filename));
    if (!response.ok) throw new Error(`读取失败 (${response.status})`);
    mdContent.value = await response.text();
  } catch (error) {
    mdContent.value = error instanceof Error ? error.message : '读取文件失败';
  } finally {
    mdLoading.value = false;
  }
}

async function loadData(): Promise<void> {
  const id = tripId.value;
  if (!id) return;
  await Promise.all([tripsStore.fetchTrip(id), tripsStore.fetchPackage(id, true)]);
  await nextTick();
  enhanceMotion(document);
}

watch(tripId, loadData, { immediate: true });
</script>

<template>
  <div class="trip-package-view">
    <div v-if="(tripsStore.currentLoading || packageLoading) && !packageView" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在加载交付包…
    </div>

    <div v-else-if="(tripsStore.currentError || packageError) && !packageView" class="error-banner">
      <span>{{ tripsStore.currentError || packageError }}</span>
      <router-link class="btn btn-ghost btn-sm" :to="`/trips/${tripId}`">返回行程详情</router-link>
    </div>

    <template v-else>
      <nav class="breadcrumb" aria-label="面包屑">
        <router-link to="/trips">我的行程</router-link>
        <chevron-right :size="14" />
        <router-link :to="`/trips/${tripId}`">{{ tripTitle }}</router-link>
        <chevron-right :size="14" />
        <span>行程交付包</span>
      </nav>

      <div class="page-head">
        <div>
          <span v-if="packageView" class="pill pill-green" style="margin-bottom: 10px">
            <circle-check :size="13" />已批准 · 交付包已生成
          </span>
          <span v-else class="pill pill-orange" style="margin-bottom: 10px">
            <shield :size="13" />尚未生成交付包
          </span>
          <h1><package :size="28" />行程交付包</h1>
          <p v-if="packageView">
            {{ tripTitle }} · 第 {{ packageView.revision ?? trip?.revision ?? 1 }} 版
            <template v-if="packageGeneratedAt"> · 生成于 {{ formatDateTime(packageGeneratedAt) }}</template>
          </p>
          <p v-else>需要先在审批页批准当前行程版本，保存后才会生成可下载的交付文件。</p>
        </div>
        <div style="display: flex; gap: 10px; flex-wrap: wrap">
          <router-link class="btn btn-ghost" :to="`/trips/${tripId}`">
            <arrow-left :size="15" />返回行程
          </router-link>
          <template v-if="packageView">
            <button
              class="btn btn-ghost"
              type="button"
              @click="openPreview('itinerary.html')"
            >
              <eye :size="15" />在线预览
            </button>
            <a
              class="btn btn-primary"
              :href="previewUrl('itinerary.html')"
              target="_blank"
              rel="noopener noreferrer"
            >
              <external-link :size="15" />打开行程指南
            </a>
          </template>
        </div>
      </div>

      <trip-subnav :trip-id="tripId" active="package" />

      <div v-if="!packageView" class="empty-state-card" style="margin-top: 22px">
        <span class="tile tile-orange"><shield :size="22" /></span>
        <div>
          <h3>交付包尚未生成</h3>
          <p>
            当前行程状态为「{{ trip?.status ?? '未知' }}」。批准审批请求后，系统会写入 8 个交付文件并在此展示预览与下载入口。
          </p>
        </div>
        <router-link class="btn btn-primary" :to="`/trips/${tripId}/approval`">
          <circle-check :size="15" />前往校验与审批
        </router-link>
      </div>

      <div v-else class="pkg-layout">
        <section class="preview-frame" aria-labelledby="preview-title">
          <div class="frame-bar">
            <div class="frame-dots" aria-hidden="true"><i /><i /><i /></div>
            <div class="frame-address"><file-text :size="14" />output/{{ tripId }}/itinerary.html</div>
            <span class="pill pill-neutral">离线可用</span>
          </div>
          <div class="preview-canvas package-preview-canvas">
            <iframe
              class="package-iframe"
              :src="previewUrl('itinerary.html')"
              :title="`${tripTitle} 行程指南预览`"
              loading="lazy"
            ></iframe>
          </div>
        </section>

        <aside class="pkg-side" aria-label="交付包信息与文件">
          <section class="panel-card">
            <div class="panel-title">
              <h3><package :size="18" />交付包信息</h3>
              <span class="pill pill-green">已校验</span>
            </div>
            <div class="pkg-info">
              <div class="fact">
                <span><calendar-days :size="13" />版本</span>
                <b>第 {{ packageView.revision ?? trip?.revision ?? 1 }} 版</b>
              </div>
              <div class="fact">
                <span><file-text :size="13" />文件</span>
                <b>{{ files.length }} 个</b>
              </div>
              <div class="fact">
                <span><shield :size="13" />大小</span>
                <b>{{ totalSize || '—' }}</b>
              </div>
            </div>
            <div class="facts-grid" style="margin-top: 12px; grid-template-columns: 1fr">
              <div class="fact">
                <span><code :size="13" />内容哈希</span>
                <b style="font-family: ui-monospace, Consolas, monospace; font-size: 12.5px; font-weight: 500">
                  {{ shortHash }}
                </b>
              </div>
              <div v-if="budgetState" class="fact">
                <span><shield :size="13" />{{ budgetState.totalLabel }}</span>
                <b>{{ budgetValueText(budgetState.total) }}</b>
              </div>
              <div v-if="budgetState" class="fact">
                <span><users :size="13" />{{ budgetState.perPersonLabel }}</span>
                <b>{{ budgetValueText(budgetState.perPerson) }}</b>
              </div>
            </div>
          </section>

          <section class="panel-card">
            <div class="panel-title">
              <h3><download :size="18" />包含的文件</h3>
              <span class="panel-sub">点击预览或下载</span>
            </div>
            <ul class="file-list">
              <li v-for="filename in files" :key="filename" class="file-row">
                <span class="tile" :class="fileTiles[filename] ?? 'tile-teal'">
                  <component :is="fileIcons[filename] ?? FileText" :size="17" />
                </span>
                <div class="file-info">
                  <strong>{{ filename }}</strong>
                  <span>{{ fileDescription(filename) }}</span>
                </div>
                <div class="file-actions">
                  <button
                    v-if="filename.endsWith('.md')"
                    class="icon-btn"
                    type="button"
                    :title="previewingMd === filename ? '收起预览' : '预览'"
                    @click="toggleMarkdownPreview(filename)"
                  >
                    <eye :size="15" />
                  </button>
                  <button
                    v-else
                    class="icon-btn"
                    type="button"
                    title="预览"
                    @click="openPreview(filename)"
                  >
                    <eye :size="15" />
                  </button>
                  <a
                    class="icon-btn"
                    :href="downloadUrl(filename)"
                    :download="filename"
                    title="下载"
                  >
                    <download :size="15" />
                  </a>
                </div>
              </li>
            </ul>
          </section>

          <section v-if="previewingMd" class="panel-card">
            <div class="panel-title">
              <h3><file-text :size="18" />{{ previewingMd }}</h3>
              <button class="btn btn-quiet" type="button" @click="previewingMd = null">关闭</button>
            </div>
            <div v-if="mdLoading" class="loading-panel"><span class="spinner" />读取中…</div>
            <pre v-else class="md-preview">{{ mdContent }}</pre>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>
