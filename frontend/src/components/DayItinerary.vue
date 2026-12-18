<script setup lang="ts">
import {
  BedDouble,
  CalendarDays,
  Cloud,
  ExternalLink,
  Landmark,
  MapPin,
  Navigation,
  Route,
  Sparkles,
  Sun,
  Ticket,
  TrainFront,
  UtensilsCrossed,
} from '@lucide/vue';
import { computed, ref, watch } from 'vue';
import type { Itinerary, ItineraryItem } from '@/api/types';
import {
  bookingStatusLabel,
  formatDateShort,
  formatMoney,
  formatTime,
  infoStatusLabel,
  infoStatusTone,
  kindLabel,
  kindTone,
} from '@/utils/labels';
import { webMapUrl } from '@/utils/links';

const props = defineProps<{
  itinerary: Itinerary;
}>();

const selectedDay = ref(1);

watch(
  () => [props.itinerary.trip_id, props.itinerary.revision] as const,
  () => {
    selectedDay.value = props.itinerary.days[0]?.day ?? 1;
  },
);

const days = computed(() => [...props.itinerary.days].sort((a, b) => a.day - b.day));
const activeDay = computed(() => days.value.find((day) => day.day === selectedDay.value) ?? days.value[0]);

const kindIcons = {
  transport: TrainFront,
  attraction: Landmark,
  hotel: BedDouble,
  ticket: Ticket,
  meal: UtensilsCrossed,
  free_time: Sun,
  other: MapPin,
} as const;

const kindTiles: Record<string, string> = {
  transport: 'tile-blue',
  attraction: 'tile-coral',
  hotel: 'tile-iris',
  ticket: 'tile-yellow',
  meal: 'tile-orange',
  free_time: 'tile-green',
  other: 'tile-teal',
};

function itemIcon(item: ItineraryItem) {
  return kindIcons[item.kind as keyof typeof kindIcons] ?? MapPin;
}

function itemTile(item: ItineraryItem): string {
  return kindTiles[item.kind] ?? 'tile-teal';
}

function itemCostText(item: ItineraryItem): string {
  if (item.cost_known === false) {
    return item.cost > 0
      ? `估算 ${formatMoney(item.cost, item.currency || 'CNY')}`
      : '待确认';
  }
  if (!item.cost) return '免费';
  return formatMoney(item.cost, item.currency || 'CNY');
}

function itemPlace(item: ItineraryItem): string {
  return item.location || item.city || '位置待确认';
}

function isFree(item: ItineraryItem): boolean {
  return item.cost_known !== false && item.cost === 0;
}

function legMeta(leg: { mode?: string | null; distance_meters?: number | null; duration_minutes?: number | null }): string {
  const parts: string[] = [];
  if (leg.distance_meters) {
    parts.push(leg.distance_meters >= 1000 ? `${(leg.distance_meters / 1000).toFixed(1)} 公里` : `${Math.round(leg.distance_meters)} 米`);
  }
  if (leg.duration_minutes) parts.push(`约 ${Math.round(leg.duration_minutes)} 分钟`);
  return parts.join(' · ');
}

function dayHeading(day: { day: number; date: string; title?: string }): string {
  return day.title?.trim() || `第 ${day.day} 天`;
}

function itemActionUrl(item: ItineraryItem): string | null {
  return webMapUrl(item.action_url, item.title);
}

function itemSourceUrl(item: ItineraryItem): string | null {
  return webMapUrl(item.source_url, item.title);
}

function itemMapUrl(item: ItineraryItem): string | null {
  return webMapUrl(item.map_url, item.title);
}

function taxiRouteUrl(url?: string | null): string | null {
  return webMapUrl(url);
}
</script>

<template>
  <section class="panel-card" aria-labelledby="days-title">
    <div class="panel-title">
      <h2 id="days-title"><calendar-days :size="20" />每日行程</h2>
      <span class="panel-sub">每次只看一天，更轻松</span>
    </div>

    <template v-if="days.length">
      <div class="day-strip" role="tablist" aria-label="按天切换行程">
        <button
          v-for="day in days"
          :key="day.day"
          class="day-btn"
          type="button"
          role="tab"
          :aria-selected="day.day === selectedDay"
          @click="selectedDay = day.day"
        >
          <span class="day-index">{{ String(day.day).padStart(2, '0') }}</span>
          <span>
            <strong>{{ dayHeading(day) }}</strong>
            <span>{{ formatDateShort(day.date) }}</span>
          </span>
        </button>
      </div>

      <div v-if="activeDay" class="day-panel">
        <p class="day-summary">
          <sparkles :size="16" />
          <span>
            <strong>当天安排：</strong>
            {{ activeDay.title || `第 ${activeDay.day} 天` }}，共 {{ activeDay.items.length }} 个日程项。
          </span>
        </p>

        <div v-if="activeDay.notes?.length" class="day-notes-box">
          <strong>当天提示</strong>
          <ul>
            <li v-for="(note, index) in activeDay.notes" :key="index">{{ note }}</li>
          </ul>
        </div>

        <ol v-if="activeDay.items.length" class="timeline">
          <template v-for="(item, index) in activeDay.items" :key="item.item_id">
            <li class="stay-card">
              <span class="tile" :class="itemTile(item)">
                <component :is="itemIcon(item)" :size="20" />
              </span>
              <div class="stay-main">
                <div class="stay-top">
                  <div class="stay-time">
                    <span>{{ formatTime(item.start_at) }}<template v-if="item.end_at"> – {{ formatTime(item.end_at) }}</template></span>
                    <span class="cost">{{ itemCostText(item) }}</span>
                  </div>
                </div>
                <h3>{{ item.title }}</h3>
                <p class="stay-place">
                  <map-pin :size="14" />{{ itemPlace(item) }}
                </p>
                <div class="stay-tags">
                  <span class="pill" :class="kindTone(item.kind)">{{ kindLabel(item.kind) }}</span>
                  <span class="pill" :class="infoStatusTone(item.information_status)">
                    {{ infoStatusLabel(item.information_status) }}
                  </span>
                  <span v-if="isFree(item)" class="pill pill-iris">免费项目</span>
                  <span
                    v-else-if="item.booking_status && item.booking_status !== 'not_booked'"
                    class="pill pill-orange"
                  >
                    {{ bookingStatusLabel(item.booking_status) }}
                  </span>
                </div>
                <div
                  v-if="itemActionUrl(item) || itemSourceUrl(item) || itemMapUrl(item)"
                  class="stay-links"
                >
                  <a
                    v-if="itemActionUrl(item)"
                    class="text-link"
                    :href="itemActionUrl(item) ?? undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <external-link :size="14" />查看预订 / 来源
                  </a>
                  <a
                    v-if="itemSourceUrl(item)"
                    class="text-link"
                    :href="itemSourceUrl(item) ?? undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <external-link :size="14" />查看依据
                  </a>
                  <a
                    v-if="itemMapUrl(item)"
                    class="text-link"
                    :href="itemMapUrl(item) ?? undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <navigation :size="14" />高德地图
                  </a>
                </div>
                <details v-if="item.notes?.length || item.provider || item.evidence_ids?.length" class="item-details">
                  <summary>展开详情</summary>
                  <dl class="facts">
                    <div v-if="item.provider"><dt>数据来源</dt><dd>{{ item.provider }}</dd></div>
                    <div v-if="item.evidence_ids?.length">
                      <dt>关联证据</dt>
                      <dd>{{ item.evidence_ids.length }} 条</dd>
                    </div>
                    <div v-for="(note, noteIndex) in item.notes ?? []" :key="noteIndex">
                      <dt>提示</dt>
                      <dd>{{ note }}</dd>
                    </div>
                  </dl>
                </details>
              </div>
            </li>

            <li
              v-if="activeDay.transit_legs?.[index]"
              class="transit-line"
            >
              <route :size="15" />
              <b>
                {{ activeDay.transit_legs[index].mode || '前往下一站' }}
              </b>
              <span>
                {{ activeDay.transit_legs[index].from_name }} → {{ activeDay.transit_legs[index].to_name }}
                <template v-if="legMeta(activeDay.transit_legs[index])">
                  · {{ legMeta(activeDay.transit_legs[index]) }}
                </template>
              </span>
              <a
                v-if="taxiRouteUrl(activeDay.transit_legs[index].taxi_url)"
                :href="taxiRouteUrl(activeDay.transit_legs[index].taxi_url) ?? undefined"
                target="_blank"
                rel="noopener noreferrer"
              >
                高德路线
              </a>
            </li>
          </template>
        </ol>
        <p v-else class="empty-hint">当天暂无日程安排。</p>

        <div
          v-for="(backup, backupIndex) in activeDay.weather_backups ?? []"
          :key="`backup-${backupIndex}`"
          class="weather-tip"
        >
          <span class="tile tile-blue"><cloud :size="17" /></span>
          <p>
            <strong>
              雨天备选 · {{ formatDateShort(backup.date) }}
              <template v-if="backup.weather"> · {{ backup.weather }}</template>
            </strong>
            <template v-if="backup.is_fallback_missing">暂无合适室内备选。</template>
            <template v-else>
              {{ backup.backup_name }}
              <template v-if="backup.address"> · {{ backup.address }}</template>
              <template v-if="backup.reason"> · {{ backup.reason }}</template>
            </template>
            <a
              v-if="taxiRouteUrl(backup.source_url)"
              class="text-link"
              :href="taxiRouteUrl(backup.source_url) ?? undefined"
              target="_blank"
              rel="noopener noreferrer"
              style="margin-left: 8px"
            >
              <external-link :size="13" />来源
            </a>
          </p>
        </div>
      </div>
    </template>
    <p v-else class="empty-hint">行程尚未生成每日安排。</p>
  </section>
</template>
