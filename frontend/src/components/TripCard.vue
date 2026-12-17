<script setup lang="ts">
import {
  ArrowRight,
  CalendarDays,
  Check,
  Clock,
  Eye,
  MapPin,
  Package,
  Shield,
  Users,
  Wallet,
} from '@lucide/vue';
import { computed } from 'vue';
import type { TripSummary } from '@/api/types';
import {
  formatDateRange,
  formatMoney,
  relativeTime,
  statusCategory,
  tripDayCount,
  workflowStatusLabel,
} from '@/utils/labels';

const props = defineProps<{
  trip: TripSummary;
}>();

const coverClass = computed(() => {
  const names = [
    'cover-beijing',
    'cover-hangzhou',
    'cover-chengdu',
    'cover-xiamen',
    'cover-yunnan',
    'cover-xian',
  ];
  const seed = props.trip.title + props.trip.trip_id + props.trip.destinations.join('');
  let total = 0;
  for (const char of seed) total += char.charCodeAt(0);
  return names[total % names.length];
});

const category = computed(() => statusCategory(props.trip.status));
const days = computed(() => tripDayCount(props.trip));
const routeText = computed(() => {
  const origin = props.trip.origin?.trim();
  const destination = props.trip.destinations.filter(Boolean).join(' / ');
  if (origin && destination) return `${origin} → ${destination}`;
  if (destination) return destination;
  return '目的地待确定';
});
const progressPercent = computed(() => Math.round(Math.max(0, Math.min(1, props.trip.progress)) * 100));
const statusLabel = computed(() => workflowStatusLabel(props.trip.status));
const statusBadge = computed(() => {
  switch (category.value) {
    case 'reviewing':
      return '待审批';
    case 'completed':
      return '已完成';
    case 'closed':
      return props.trip.status === 'cancelled' ? '已取消' : props.trip.status === 'failed' ? '失败' : '已阻塞';
    default:
      return '规划中';
  }
});
</script>

<template>
  <article class="trip-card">
    <div class="trip-cover" :class="coverClass">
      <div class="trip-cover-top">
        <span class="cover-route"><map-pin :size="14" />{{ routeText }}</span>
        <span class="cover-badge">{{ statusBadge }}</span>
      </div>
      <h3 class="cover-title">{{ trip.title }}</h3>
    </div>

    <div class="trip-body">
      <ul class="trip-meta">
        <li>
          <calendar-days :size="15" />
          {{ formatDateRange(trip.start_date, trip.end_date) }}<template v-if="days"> · {{ days }}天</template>
        </li>
        <li>
          <users :size="15" />
          <template v-if="trip.travelers">{{ trip.travelers }} 人同行</template>
          <template v-else>人数待确定</template>
          <template v-if="trip.budget_limit"> · 预算 {{ formatMoney(trip.budget_limit, trip.currency) }}</template>
        </li>
        <li v-if="category === 'completed' && trip.package_available">
          <package :size="15" />交付包已生成 · 第 {{ trip.revision }} 版
        </li>
        <li v-else-if="category === 'completed' && trip.known_cost !== null && trip.known_cost !== undefined">
          <wallet :size="15" />已知费用 {{ formatMoney(trip.known_cost, trip.currency) }}
        </li>
        <li v-else>
          <clock :size="15" />{{ relativeTime(trip.updated_at) }} · 第 {{ trip.revision }} 版
        </li>
      </ul>

      <div v-if="category === 'planning'" class="trip-progress">
        <div class="progress-label">
          <span>{{ statusLabel }}</span>
          <span>{{ progressPercent }}%</span>
        </div>
        <div class="progress-track"><i :style="{ width: `${Math.max(progressPercent, 4)}%` }" /></div>
      </div>

      <div class="trip-footer">
        <template v-if="category === 'reviewing'">
          <router-link class="btn btn-ghost btn-sm" :to="`/trips/${trip.trip_id}`">
            <eye :size="15" />查看行程
          </router-link>
          <router-link class="btn btn-primary btn-sm" :to="`/trips/${trip.trip_id}/approval`">
            <shield :size="15" />去审批
          </router-link>
        </template>
        <template v-else-if="category === 'completed'">
          <router-link class="btn btn-ghost btn-sm" :to="`/trips/${trip.trip_id}`">
            <eye :size="15" />看行程
          </router-link>
          <router-link
            v-if="trip.package_available"
            class="btn btn-soft btn-sm"
            :to="`/trips/${trip.trip_id}/package`"
          >
            <package :size="15" />行程包
          </router-link>
          <router-link
            v-else
            class="btn btn-soft btn-sm"
            :to="`/trips/${trip.trip_id}/approval`"
          >
            <check :size="15" />去审批
          </router-link>
        </template>
        <template v-else-if="category === 'planning'">
          <router-link class="btn btn-dark btn-sm" :to="`/trips/${trip.trip_id}`">
            <arrow-right :size="15" />继续规划
          </router-link>
        </template>
        <template v-else>
          <router-link class="btn btn-ghost btn-sm" :to="`/trips/${trip.trip_id}`">
            <eye :size="15" />查看详情
          </router-link>
        </template>
      </div>
    </div>
  </article>
</template>
