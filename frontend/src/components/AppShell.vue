<script setup lang="ts">
import {
  ClockArrowUp,
  Compass,
  Layers,
  Plus,
  Sparkles,
} from '@lucide/vue';
import { useMessage } from 'naive-ui';
import { onBeforeUnmount, onMounted, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAppStore } from '@/stores/app';
import { useTripsStore } from '@/stores/trips';
import { enhanceMotion, installRipple } from '@/utils/motion';

const route = useRoute();
const router = useRouter();
const appStore = useAppStore();
const tripsStore = useTripsStore();
const message = useMessage();
const shownFailures = new Set<string>();

watch(
  () => tripsStore.liveTrips,
  (states) => {
    for (const [tripId, state] of Object.entries(states)) {
      if (state.run_status !== 'failed') continue;
      const error = state.error || '后台任务执行失败';
      const key = `${state.run_id ?? tripId}:${error}`;
      if (shownFailures.has(key)) continue;
      shownFailures.add(key);
      const trip = tripsStore.trips.find((item) => item.trip_id === tripId);
      const label = trip?.title || tripId;
      const detail = error.length > 180 ? `${error.slice(0, 180)}…` : error;
      message.error(`行程任务失败：${label}\n${detail}`, {
        duration: 10_000,
        closable: true,
      });
    }
  },
  { deep: true, immediate: true },
);

function refreshMotion(): void {
  void Promise.resolve().then(() => {
    requestAnimationFrame(() => {
      setTimeout(() => enhanceMotion(document), 40);
    });
  });
}

const removeAfterEach = router.afterEach(() => {
  refreshMotion();
});

onMounted(() => {
  installRipple();
  void appStore.fetchToolsStatus();
  refreshMotion();
});

onBeforeUnmount(() => {
  removeAfterEach();
});
</script>

<template>
  <div class="app-frame">
    <header class="topbar">
      <router-link class="brand" to="/">
        <span class="brand-mark"><compass :size="19" :stroke-width="2" /></span>
        行迹 <small>可复核旅行规划</small>
      </router-link>

      <nav class="topnav" aria-label="主导航">
        <router-link to="/" :aria-current="route.meta.nav === 'home' ? 'page' : undefined">
          <compass :size="15" />首页
        </router-link>
        <router-link to="/trips" :aria-current="route.meta.nav === 'trips' ? 'page' : undefined">
          <clock-arrow-up :size="15" />我的行程
        </router-link>
        <router-link to="/tools" :aria-current="route.meta.nav === 'tools' ? 'page' : undefined">
          <layers :size="15" />工具状态
        </router-link>
      </nav>

      <div class="topbar-right">
        <router-link class="online-link" to="/tools">
          <span class="online">
            <template v-if="appStore.toolsStatus">
              MCP 工具在线 {{ appStore.availableCount }} / {{ appStore.totalCount || 15 }}
            </template>
            <template v-else>工具状态检测中</template>
          </span>
        </router-link>
        <router-link class="btn btn-primary btn-sm" to="/#new-trip">
          <plus :size="15" />新建行程
        </router-link>
        <span class="avatar" title="本地演示"><sparkles :size="15" /></span>
      </div>
    </header>

    <main class="shell">
      <router-view v-slot="{ Component }">
        <transition name="page" mode="out-in">
          <component :is="Component" :key="route.fullPath" @loaded="refreshMotion" />
        </transition>
      </router-view>
    </main>
  </div>
</template>
