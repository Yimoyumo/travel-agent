<script setup lang="ts">
import {
  ArrowLeft,
  ArrowRight,
  CalendarDays,
  CircleCheck,
  Clock,
  MapPin,
  Shield,
  TrainFront,
  Users,
  Wallet,
} from '@lucide/vue';
import { computed } from 'vue';
import type { TripView } from '@/api/types';
import { useTripsStore } from '@/stores/trips';
import {
  formatDateRange,
  formatMoney,
  workflowStatusLabel,
  workflowTone,
} from '@/utils/labels';

const props = defineProps<{
  trip: TripView;
}>();

const tripsStore = useTripsStore();
const liveState = computed(() => tripsStore.liveTrips[props.trip.trip_id] ?? null);
const effectiveStatus = computed(() => {
  const live = liveState.value;
  if (live?.active && live.status) return live.status;
  if (
    live?.run_status === 'failed' &&
    (props.trip.status === 'planning' || props.trip.status === 'clarifying')
  ) {
    return 'failed';
  }
  return props.trip.status;
});
const liveNode = computed(() => {
  const live = liveState.value;
  return live?.active && live.current_node ? live.current_node : null;
});

const title = computed(() => {
  const itineraryTitle = props.trip.itinerary?.title?.trim();
  if (itineraryTitle) return itineraryTitle;
  return props.trip.request?.raw_input?.slice(0, 26) || '未命名行程';
});
const constraints = computed(() => props.trip.request?.constraints);
const origin = computed(() => constraints.value?.origin || props.trip.itinerary?.origin || '');
const destinations = computed(() => {
  const list = constraints.value?.destinations ?? props.trip.itinerary?.destinations ?? [];
  return list.filter(Boolean).join(' / ');
});
const dateRange = computed(
  () =>
    constraints.value?.date_range ??
    props.trip.itinerary?.date_range ??
    null,
);
const travelers = computed(() => constraints.value?.travelers ?? null);
const budgetLimit = computed(() => {
  return props.trip.itinerary?.budget.limit ?? constraints.value?.budget_range?.max_amount ?? null;
});
const validationPassed = computed(() => props.trip.validation?.status === 'pass');
const statusTone = computed(() => workflowTone(effectiveStatus.value));
const statusLabel = computed(() => {
  const label = workflowStatusLabel(effectiveStatus.value);
  return liveNode.value ? `${label} · ${liveNode.value}` : label;
});
const revisionLabel = computed(() => `第 ${props.trip.revision} 版行程`);
</script>

<template>
  <section class="trip-banner" aria-labelledby="trip-title">
    <div>
      <div class="banner-tags">
        <span class="banner-tag">
          <clock :size="14" />{{ statusLabel }}
        </span>
        <span v-if="validationPassed" class="banner-tag">
          <circle-check :size="14" />校验已通过
        </span>
        <span class="banner-tag">{{ revisionLabel }}</span>
      </div>
      <h1 id="trip-title">{{ title }}</h1>
      <p class="banner-route">
        <map-pin :size="16" />
        <template v-if="origin">{{ origin }}</template>
        <template v-if="origin && destinations">
          <arrow-right :size="15" />
        </template>
        <template v-if="destinations">{{ destinations }}</template>
        <template v-if="!origin && !destinations">目的地待确定</template>
        <template v-if="origin || destinations">
          <train-front :size="16" />
        </template>
      </p>
      <div class="banner-meta">
        <span><calendar-days :size="15" />{{ formatDateRange(dateRange?.start_date, dateRange?.end_date) }}</span>
        <span v-if="travelers"><users :size="15" />{{ travelers }} 人同行</span>
        <span v-if="budgetLimit"><wallet :size="15" />预算上限 {{ formatMoney(budgetLimit) }}</span>
      </div>
    </div>
    <div class="banner-actions">
      <router-link class="btn btn-ghost" to="/trips">
        <arrow-left :size="15" />返回列表
      </router-link>
      <router-link class="btn btn-primary" :to="`/trips/${trip.trip_id}/approval`">
        <shield :size="15" />查看校验与审批
      </router-link>
    </div>
  </section>
  <span class="sr-only" :data-tone="statusTone">{{ statusLabel }}</span>
</template>
