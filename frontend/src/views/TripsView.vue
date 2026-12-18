<script setup lang="ts">
import { ClockArrowUp, Plus, Search } from '@lucide/vue';
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import TripCard from '@/components/TripCard.vue';
import { useTripsStore } from '@/stores/trips';
import { filterCategory } from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const tripsStore = useTripsStore();
const activeFilter = ref<'all' | 'planning' | 'reviewing' | 'completed'>('all');
const keyword = ref('');

const counts = computed(() => {
  const result = { planning: 0, reviewing: 0, completed: 0 };
  for (const trip of tripsStore.trips) {
    const category = filterCategory(trip);
    if (category in result) {
      result[category as keyof typeof result] += 1;
    }
  }
  return result;
});

const filteredTrips = computed(() => {
  const query = keyword.value.trim().toLowerCase();
  return tripsStore.trips.filter((trip) => {
    const matchFilter = activeFilter.value === 'all' || filterCategory(trip) === activeFilter.value;
    if (!matchFilter) return false;
    if (!query) return true;
    const haystack = [
      trip.title,
      trip.raw_input ?? '',
      trip.origin ?? '',
      ...trip.destinations,
    ]
      .join(' ')
      .toLowerCase();
    return haystack.includes(query);
  });
});

const filters = computed(() => [
  { key: 'all' as const, label: '全部', count: tripsStore.trips.length },
  { key: 'planning' as const, label: '规划中', count: counts.value.planning },
  { key: 'reviewing' as const, label: '待审批', count: counts.value.reviewing },
  { key: 'completed' as const, label: '已完成', count: counts.value.completed },
]);

watch([filteredTrips, activeFilter], async () => {
  await nextTick();
  enhanceMotion(document);
});

onMounted(async () => {
  await tripsStore.fetchTrips();
  enhanceMotion(document);
});
</script>

<template>
  <div class="trips-view">
    <div class="page-head">
      <div>
        <span class="pill pill-orange" style="margin-bottom: 10px">
          <clock-arrow-up :size="13" />历史任务
        </span>
        <h1><clock-arrow-up :size="28" />我的行程</h1>
        <p>
          共 {{ tripsStore.trips.length }} 段行程：{{ counts.reviewing }} 段等待审批，{{ counts.planning }} 段正在规划，{{
            counts.completed
          }}
          段已完成。
        </p>
      </div>
      <router-link class="btn btn-primary" to="/#new-trip">
        <plus :size="16" />添加旅行任务
      </router-link>
    </div>

    <div class="filter-bar">
      <div class="filter-tabs" role="tablist" aria-label="按状态筛选">
        <button
          v-for="filter in filters"
          :key="filter.key"
          type="button"
          :class="{ 'is-active': activeFilter === filter.key }"
          @click="activeFilter = filter.key"
        >
          {{ filter.label }} <span>{{ filter.count }}</span>
        </button>
      </div>
      <label class="search-box">
        <search :size="16" />
        <input v-model="keyword" type="search" placeholder="搜索目的地或行程名称" />
      </label>
    </div>

    <div v-if="tripsStore.tripsLoading && !tripsStore.trips.length" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在加载历史行程…
    </div>

    <div v-else-if="tripsStore.tripsError" class="error-banner">
      <span>{{ tripsStore.tripsError }}</span>
      <button class="btn btn-ghost btn-sm" type="button" @click="tripsStore.fetchTrips()">重试</button>
    </div>

    <div v-else-if="!tripsStore.trips.length" class="empty-state-card">
      <span class="tile tile-teal"><clock-arrow-up :size="22" /></span>
      <div>
        <h3>还没有历史行程</h3>
        <p>创建第一个旅行任务后，可以在这里继续规划、审批和下载交付包。</p>
      </div>
      <router-link class="btn btn-primary" to="/#new-trip"><plus :size="15" />新建行程</router-link>
    </div>

    <div v-else-if="!filteredTrips.length" class="empty-state-card">
      <span class="tile tile-blue"><search :size="22" /></span>
      <div>
        <h3>没有找到匹配的行程</h3>
        <p>可以尝试切换筛选条件，或更换搜索关键词。</p>
      </div>
      <button class="btn btn-ghost" type="button" @click="keyword = ''; activeFilter = 'all'">
        清空筛选
      </button>
    </div>

    <div v-else class="trip-grid">
      <trip-card
        v-for="trip in filteredTrips"
        :key="trip.trip_id"
        :trip="trip"
        deletable
      />
    </div>
  </div>
</template>
