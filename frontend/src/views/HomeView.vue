<script setup lang="ts">
import {
  ArrowRight,
  CalendarDays,
  ClockArrowUp,
  Compass,
  Download,
  MapPin,
  Navigation,
  Pencil,
  Plane,
  Plus,
  Route,
  ShieldCheck,
  Sparkles,
  Sun,
  Users,
  UtensilsCrossed,
  Wallet,
} from '@lucide/vue';
import { NButton, NDatePicker, NInput, NInputNumber, useMessage } from 'naive-ui';
import { nextTick, onMounted, ref } from 'vue';
import { useRouter } from 'vue-router';
import type { CreateTripPayload } from '@/api/types';
import TripCard from '@/components/TripCard.vue';
import { useTripsStore } from '@/stores/trips';
import { isDateBeforeToday } from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const router = useRouter();
const message = useMessage();
const tripsStore = useTripsStore();

const rawInput = ref(
  '12月26日从上海去北京玩3天，2个人，预算6000元，喜欢历史文化和胡同',
);
const origin = ref('');
const destination = ref('');
const dateRange = ref<[number, number] | null>(null);
const travelers = ref<number | null>(null);
const budget = ref<number | null>(null);

const ideas = [
  {
    label: '周末江南',
    prompt: '元旦去杭州玩2天，2个人，预算2500元，喜欢西湖和茶园',
    icon: Sun,
  },
  {
    label: '美食慢游',
    prompt: '春节带父母去成都玩5天，3个人，预算9000元，喜欢美食和慢节奏',
    icon: UtensilsCrossed,
  },
  {
    label: '亲子海边',
    prompt: '寒假带孩子去厦门玩4天，3个人，预算8000元，喜欢海边和科技馆',
    icon: Users,
  },
  {
    label: '历史人文',
    prompt: '下个月去西安玩4天，2个人，预算7000元，喜欢历史博物馆',
    icon: Compass,
  },
];

function applyIdea(prompt: string): void {
  rawInput.value = prompt;
}

function disablePastDate(timestamp: number): boolean {
  return isDateBeforeToday(timestamp);
}

function formatTimestamp(value: number): string {
  const date = new Date(value);
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function buildPayload(): CreateTripPayload {
  const payload: CreateTripPayload = { raw_input: rawInput.value.trim() };
  if (origin.value.trim()) payload.origin = origin.value.trim();
  const destinations = destination.value
    .split(/[,，、\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  if (destinations.length) payload.destinations = destinations;
  if (Array.isArray(dateRange.value)) {
    payload.date_range = {
      start_date: formatTimestamp(dateRange.value[0]),
      end_date: formatTimestamp(dateRange.value[1]),
    };
  }
  if (travelers.value) payload.travelers = travelers.value;
  if (budget.value) {
    payload.budget_range = { currency: 'CNY', min_amount: 0, max_amount: budget.value };
  }
  return payload;
}

async function submitTrip(): Promise<void> {
  if (!rawInput.value.trim()) {
    message.warning('请先用一句话描述你的旅行');
    return;
  }
  const payload = buildPayload();
  if (payload.date_range && payload.date_range.end_date < payload.date_range.start_date) {
    message.warning('结束日期不能早于开始日期');
    return;
  }
  try {
    const trip = await tripsStore.createTrip(payload);
    message.success('已创建行程，正在后台为你规划');
    await router.push(`/trips/${trip.trip_id}`);
  } catch (error) {
    message.error(error instanceof Error ? error.message : '创建行程失败');
  }
}

onMounted(async () => {
  await tripsStore.fetchTrips();
  enhanceMotion(document);
  if (window.location.hash === '#new-trip') {
    await nextTick();
    document.getElementById('new-trip')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
});
</script>

<template>
  <div class="home-view">
    <section id="new-trip" class="hero-new" aria-labelledby="hero-title">
      <svg class="hero-art" viewBox="0 0 1180 520" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
        <defs>
          <linearGradient id="sun" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stop-color="#ffd66b" />
            <stop offset="1" stop-color="#f29b4a" />
          </linearGradient>
        </defs>
        <circle cx="92" cy="62" r="170" fill="rgba(255,255,255,.05)" />
        <circle class="hero-sun" cx="985" cy="70" r="66" fill="url(#sun)" opacity=".9" />
        <circle cx="985" cy="70" r="98" fill="rgba(255,214,107,.14)" />
        <path d="M0 455 C150 380 240 440 360 400 S 560 330 720 405 S 1000 470 1180 370 L1180 520 L0 520 Z" fill="rgba(6,33,48,.18)" />
        <path d="M0 490 C180 430 290 480 430 445 S 650 390 800 450 S 1030 500 1180 425 L1180 520 L0 520 Z" fill="rgba(6,33,48,.25)" />
        <path class="hero-route" d="M60 250 C 220 210 320 300 480 250 S 760 190 940 250" fill="none" stroke="rgba(255,255,255,.16)" stroke-width="1.5" stroke-dasharray="5 8" />
        <path class="hero-route" d="M20 285 C 190 245 300 330 470 280 S 750 225 960 285" fill="none" stroke="rgba(255,255,255,.1)" stroke-width="1.5" stroke-dasharray="5 8" />
        <g transform="translate(884 38) rotate(8)">
          <g class="hero-ticket" stroke="rgba(255,255,255,.35)" fill="none">
            <path d="M0 0h120v28H0z" />
            <path d="M12 8v12M96 6v16" stroke-dasharray="3 3" />
          </g>
        </g>
      </svg>

      <div class="hero-copy">
        <span class="hero-eyebrow"><sparkles :size="14" />可复核 · 带证据的旅行规划</span>
        <h1 id="hero-title">下一段旅程，<br />从<em>一句话</em>开始。</h1>
        <p class="hero-desc">
          告诉我们想去哪里、什么时候出发。行迹会先向你确认需求，再并行查询交通、景点、酒店与天气，逐项校验后交给你审批。
        </p>
        <ul class="hero-highlights">
          <li><shield-check :size="15" />所有事实带来源</li>
          <li><route :size="15" />排程与预算自动校验</li>
          <li><download :size="15" />批准后生成交付包</li>
        </ul>
      </div>

      <form class="plan-card" @submit.prevent="submitTrip">
        <div class="plan-card-head">
          <h2><pencil :size="18" />规划新旅行</h2>
          <span class="pill pill-teal"><sparkles :size="13" />约 30 秒</span>
        </div>

        <label for="trip-input">用一句话描述你的旅行</label>
        <n-input
          id="trip-input"
          v-model:value="rawInput"
          type="textarea"
          placeholder="例如：12月26日从上海去北京玩3天，2个人，预算6000元，喜欢历史文化和胡同"
          :autosize="{ minRows: 3, maxRows: 5 }"
          class="plan-input-naive"
        />

        <div class="idea-chips" aria-label="灵感示例">
          <button
            v-for="idea in ideas"
            :key="idea.label"
            class="idea-chip"
            type="button"
            @click="applyIdea(idea.prompt)"
          >
            <component :is="idea.icon" :size="13" />{{ idea.label }}
          </button>
        </div>

        <div class="trip-form-grid">
          <label class="form-field">
            <span><map-pin :size="14" />出发地</span>
            <n-input v-model:value="origin" placeholder="例如：上海" size="small" />
          </label>
          <label class="form-field">
            <span><navigation :size="14" />目的地</span>
            <n-input v-model:value="destination" placeholder="例如：北京" size="small" />
          </label>
          <label class="form-field form-field-wide">
            <span><calendar-days :size="14" />出行日期（可选）</span>
            <n-date-picker
              v-model:value="dateRange"
              type="daterange"
              clearable
              size="small"
              :is-date-disabled="disablePastDate"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              style="width: 100%"
            />
          </label>
          <label class="form-field">
            <span><users :size="14" />同行人数</span>
            <n-input-number v-model:value="travelers" :min="1" :max="20" size="small" style="width: 100%" />
          </label>
          <label class="form-field">
            <span><wallet :size="14" />预算上限（元）</span>
            <n-input-number v-model:value="budget" :min="0" :step="500" size="small" style="width: 100%" />
          </label>
        </div>

        <div class="plan-actions">
          <small>只做查询与规划，不代订票或支付</small>
          <n-button
            type="primary"
            size="large"
            attr-type="submit"
            :loading="tripsStore.actionLoading"
          >
            <template #icon><sparkles :size="17" /></template>
            开始规划行程
          </n-button>
        </div>
      </form>
    </section>

    <section class="home-section" aria-labelledby="recent-title">
      <div class="section-head">
        <div>
          <h2 id="recent-title"><clock-arrow-up :size="22" />最近的行程</h2>
          <p>继续未完成的规划，或查看已生成的行程交付包。</p>
        </div>
        <router-link class="section-link" to="/trips">
          查看全部历史 <arrow-right :size="15" />
        </router-link>
      </div>

      <div v-if="tripsStore.tripsLoading && !tripsStore.trips.length" class="loading-panel">
        <span class="spinner" aria-hidden="true"></span>正在加载行程…
      </div>

      <div v-else-if="tripsStore.tripsError" class="error-banner">
        <span>{{ tripsStore.tripsError }}</span>
        <button class="btn btn-ghost btn-sm" type="button" @click="tripsStore.fetchTrips()">
          重试
        </button>
      </div>

      <div v-else-if="!tripsStore.trips.length" class="empty-state-card">
        <span class="tile tile-teal"><plane :size="22" /></span>
        <div>
          <h3>还没有行程</h3>
          <p>描述你想去的地方和日期，行迹会先确认需求，再给出带证据的行程方案。</p>
        </div>
        <a class="btn btn-primary" href="#new-trip"><plus :size="15" />开始第一段旅行</a>
      </div>

      <div v-else class="trip-grid">
        <trip-card v-for="trip in tripsStore.trips.slice(0, 3)" :key="trip.trip_id" :trip="trip" />
      </div>
    </section>
  </div>
</template>
