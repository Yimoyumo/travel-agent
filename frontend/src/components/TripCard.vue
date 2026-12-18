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
  Trash2,
  Users,
  Wallet,
} from '@lucide/vue';
import { NPopconfirm, useMessage } from 'naive-ui';
import { computed, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import type { TripSummary } from '@/api/types';
import { useTripsStore } from '@/stores/trips';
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
  deletable?: boolean;
}>();

const tripsStore = props.deletable ? useTripsStore() : null;
const route = props.deletable ? useRoute() : null;
const router = props.deletable ? useRouter() : null;
const message = props.deletable ? useMessage() : null;
const deleting = ref(false);

async function handleDelete(): Promise<void> {
  if (!tripsStore || !message || !router || deleting.value) return;
  deleting.value = true;
  try {
    await tripsStore.deleteTrip(props.trip.trip_id);
    message.success('行程及其交付包已删除');
    if (route && String(route.params.tripId ?? '') === props.trip.trip_id) {
      await router.push('/trips');
    }
  } catch (error) {
    message.error(error instanceof Error ? error.message : '删除行程失败');
  } finally {
    deleting.value = false;
  }
}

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
        <li
          v-else-if="
            category === 'completed' &&
            (trip.reference_cost ?? trip.known_cost) !== null &&
            (trip.reference_cost ?? trip.known_cost) !== undefined
          "
        >
          <wallet :size="15" />{{ trip.reference_cost ? '参考费用' : '已知费用' }}
          {{ formatMoney(trip.reference_cost ?? trip.known_cost ?? 0, trip.currency) }}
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
        <n-popconfirm v-if="deletable" @positive-click="handleDelete">
          <template #trigger>
            <button
              class="btn btn-quiet btn-sm trip-delete"
              type="button"
              :disabled="deleting"
              aria-label="删除行程"
            >
              <trash-2 :size="14" />
            </button>
          </template>
          删除这段行程及其交付包？此操作不可撤销。
        </n-popconfirm>
      </div>
    </div>
  </article>
</template>
