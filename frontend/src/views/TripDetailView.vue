<script setup lang="ts">
import {
  ArrowRight,
  Bot,
  CalendarDays,
  Check,
  ChevronRight,
  Clock,
  LoaderCircle,
  Shield,
  Sparkles,
  Users,
  Wallet,
} from '@lucide/vue';
import { NButton, NInput, useMessage } from 'naive-ui';
import { computed, nextTick, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import type { ClarificationQuestion } from '@/api/types';
import DayItinerary from '@/components/DayItinerary.vue';
import TripBanner from '@/components/TripBanner.vue';
import TripSubnav from '@/components/TripSubnav.vue';
import { useTripsStore } from '@/stores/trips';
import {
  budgetCategoryLabel,
  formatMoney,
  statusCategory,
  tripDayCount,
  workflowStatusLabel,
} from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const route = useRoute();
const message = useMessage();
const tripsStore = useTripsStore();

const tripId = computed(() => String(route.params.tripId ?? ''));
const trip = computed(() => tripsStore.currentTrip);
const clarification = computed(() => {
  const interrupt = trip.value?.interrupts.find((item) => item.type === 'clarification');
  return interrupt ?? null;
});
const questions = computed<ClarificationQuestion[]>(() => clarification.value?.questions ?? []);
const answers = reactive<Record<string, string>>({});
const submitting = ref(false);

async function loadTrip(): Promise<void> {
  const id = tripId.value;
  if (!id) return;
  await tripsStore.fetchTrip(id);
  await tripsStore.syncTripLive(id);
  for (const question of questions.value) {
    if (!(question.field in answers)) answers[question.field] = '';
  }
  await nextTick();
  enhanceMotion(document);
}

watch(tripId, loadTrip, { immediate: true });

async function submitClarification(): Promise<void> {
  if (submitting.value || !trip.value) return;
  const payload: Record<string, unknown> = {};
  for (const question of questions.value) {
    const value = (answers[question.field] ?? '').trim();
    if (value) payload[question.field] = value;
  }
  if (!Object.keys(payload).length) {
    message.warning('请至少回答一个问题');
    return;
  }
  submitting.value = true;
  try {
    const id = trip.value.trip_id;
    await tripsStore.resumeTrip(id, { answers: payload });
    const result = await tripsStore.waitForTripSettled(id);
    await tripsStore.fetchTrip(id);
    if (result.ok) {
      for (const key of Object.keys(answers)) answers[key] = '';
      message.success('已提交澄清回答，继续为你规划');
    } else {
      message.error(result.error ?? '提交澄清回答失败');
    }
    await nextTick();
    enhanceMotion(document);
  } catch (error) {
    message.error(error instanceof Error ? error.message : '提交澄清回答失败');
  } finally {
    submitting.value = false;
  }
}

const liveState = computed(() => tripsStore.liveTrips[tripId.value] ?? null);
const liveActive = computed(() => Boolean(liveState.value?.active));
const effectiveStatus = computed(() => {
  if (liveActive.value && liveState.value?.status) return liveState.value.status;
  return trip.value?.status ?? 'clarifying';
});
const effectiveProgress = computed(() => {
  if (liveActive.value && liveState.value) return liveState.value.progress;
  return trip.value?.progress ?? 0;
});

const itinerary = computed(() => trip.value?.itinerary ?? null);
const budget = computed(() => itinerary.value?.budget ?? null);
const constraints = computed(() => trip.value?.request?.constraints);
const dayCount = computed(() => {
  if (!trip.value) return null;
  return tripDayCount({
    trip_days: constraints.value?.trip_days ?? null,
    start_date: constraints.value?.date_range?.start_date ?? itinerary.value?.date_range?.start_date ?? null,
    end_date: constraints.value?.date_range?.end_date ?? itinerary.value?.date_range?.end_date ?? null,
  });
});
const budgetPercent = computed(() => {
  if (!budget.value || !budget.value.limit) return null;
  return Math.min(100, Math.round((budget.value.total / budget.value.limit) * 100));
});
const withinBudget = computed(() => {
  if (!budget.value) return null;
  if (budget.value.within_budget !== null && budget.value.within_budget !== undefined) {
    return budget.value.within_budget;
  }
  if (budget.value.limit) return budget.value.total <= budget.value.limit;
  return null;
});

const statusIndex = computed(() => {
  const status = effectiveStatus.value;
  if (status === 'clarifying') return 0;
  if (status === 'planning' || status === 'researching') return 1;
  if (status === 'scheduling') return 2;
  if (status === 'validating' || status === 'repairing') return 3;
  if (status === 'awaiting_approval') return 4;
  if (status === 'saving' || status === 'completed') return 5;
  return -1;
});

const planningSteps = computed(() => {
  const labels = ['需求澄清', '并行查证', '生成行程', '独立校验', '用户审批', '保存交付包'];
  const activeIndex = statusIndex.value;
  const closed = statusCategory(effectiveStatus.value) === 'closed';
  return labels.map((label, index) => ({
    label,
    done: activeIndex > index && activeIndex >= 0,
    active: activeIndex === index && !closed,
  }));
});

const cta = computed(() => {
  if (!trip.value) return null;
  const status = trip.value.status;
  if (clarification.value) {
    return {
      title: '请先补充旅行需求',
      description: '回答右侧或下方的问题后，行迹会继续查询交通、景点与酒店。',
      to: '',
      label: '',
    };
  }
  if (status === 'awaiting_approval') {
    return {
      title: '下一步：查看校验并审批',
      description: '行程已生成并通过校验，批准后才会保存交付包，所有动作都会写入审计日志。',
      to: `/trips/${trip.value.trip_id}/approval`,
      label: '查看校验与审批',
    };
  }
  if (status === 'completed') {
    return {
      title: '交付包已生成',
      description: '可以预览行程指南或下载 HTML、Markdown、ICS 与 JSON 文件。',
      to: `/trips/${trip.value.trip_id}/package`,
      label: '查看行程交付包',
    };
  }
  if (status === 'cancelled' || status === 'blocked' || status === 'failed') {
    return {
      title: `行程${workflowStatusLabel(status)}`,
      description: '可以在审批页查看校验与审批结果，或重新提交新的旅行需求。',
      to: `/trips/${trip.value.trip_id}/approval`,
      label: '查看校验与审批',
    };
  }
  return {
    title: '正在为你规划行程',
    description: '可以查看 Agent 执行状态，了解当前所处节点与工具调用情况。',
    to: `/trips/${trip.value.trip_id}/agents`,
    label: '查看 Agent 执行状态',
  };
});
</script>

<template>
  <div class="trip-detail-view">
    <div v-if="tripsStore.currentLoading && !trip" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在加载行程…
    </div>

    <div v-else-if="tripsStore.currentError && !trip" class="error-banner">
      <span>{{ tripsStore.currentError }}</span>
      <router-link class="btn btn-ghost btn-sm" to="/trips">返回我的行程</router-link>
    </div>

    <template v-else-if="trip">
      <nav class="breadcrumb" aria-label="面包屑">
        <router-link to="/trips">我的行程</router-link>
        <chevron-right :size="14" />
        <span>{{ itinerary?.title || trip.request?.raw_input?.slice(0, 20) || trip.trip_id }}</span>
      </nav>

      <trip-banner :trip="trip" />

      <trip-subnav :trip-id="trip.trip_id" active="detail" />

      <div class="detail-layout">
        <div class="detail-main">
          <!-- 澄清问卷 -->
          <section v-if="clarification" class="panel-card clarification-card">
            <div class="panel-title">
              <h2><sparkles :size="20" />还需要你补充一些信息</h2>
              <span class="pill pill-orange">{{ questions.length }} 个问题</span>
            </div>
            <p class="panel-sub" style="margin-bottom: 16px">
              这些信息会直接影响查数结果与行程排程，可以按需填写。
            </p>
            <form class="clarification-form" @submit.prevent="submitClarification">
              <div v-for="question in questions" :key="question.question_id" class="question-field">
                <label :for="`q-${question.question_id}`">{{ question.prompt }}</label>
                <n-input
                  :id="`q-${question.question_id}`"
                  v-model:value="answers[question.field]"
                  :placeholder="`请填写${question.field}`"
                  clearable
                />
                <div v-if="question.options?.length" class="question-options">
                  <button
                    v-for="option in question.options"
                    :key="option"
                    type="button"
                    class="idea-chip"
                    @click="answers[question.field] = option"
                  >
                    {{ option }}
                  </button>
                </div>
              </div>
              <div class="clarification-actions">
                <n-button type="primary" attr-type="submit" :loading="submitting">
                  <template #icon><sparkles :size="16" /></template>
                  提交并继续规划
                </n-button>
              </div>
            </form>
          </section>

          <!-- 行程内容 -->
          <template v-if="itinerary">
            <day-itinerary :itinerary="itinerary" />

            <section v-if="itinerary.risks?.length || itinerary.pending_confirmations?.length || itinerary.assumptions?.length" class="panel-card info-card">
              <div class="panel-title">
                <h2><shield :size="20" />需要留意</h2>
              </div>
              <ul v-if="itinerary.risks?.length" class="note-list">
                <li v-for="(risk, index) in itinerary.risks" :key="`risk-${index}`">
                  <span><b>风险提示：</b>{{ risk }}</span>
                </li>
              </ul>
              <ul v-if="itinerary.pending_confirmations?.length" class="note-list">
                <li v-for="(pending, index) in itinerary.pending_confirmations" :key="`pending-${index}`">
                  <span><b>待确认：</b>{{ pending }}</span>
                </li>
              </ul>
              <ul v-if="itinerary.assumptions?.length" class="note-list">
                <li v-for="(assumption, index) in itinerary.assumptions" :key="`assumption-${index}`">
                  <span><b>默认假设：</b>{{ assumption }}</span>
                </li>
              </ul>
            </section>
          </template>

          <section v-else-if="!clarification" class="panel-card waiting-card">
            <span class="tile tile-teal"><loader-circle class="spin" :size="22" /></span>
            <div>
              <h2>
                {{ workflowStatusLabel(effectiveStatus) }}
                <template v-if="liveActive && liveState?.current_node">
                  · {{ liveState.current_node }}
                </template>
              </h2>
              <p>
                当前进度 {{ Math.round(effectiveProgress * 100) }}%。行程生成后会在这里展示每日安排、预算与校验结果。
              </p>
            </div>
            <router-link class="btn btn-soft btn-sm" :to="`/trips/${trip.trip_id}/agents`">
              <bot :size="15" />查看执行状态
            </router-link>
          </section>
        </div>

        <aside class="side-stack" aria-label="行程概要与进度">
          <section class="panel-card">
            <div class="panel-title">
              <h3><wallet :size="18" />行程概要</h3>
              <span
                v-if="withinBudget !== null"
                class="pill"
                :class="withinBudget ? 'pill-green' : 'pill-orange'"
              >
                {{ withinBudget ? '未超预算' : '超出预算' }}
              </span>
              <span v-else-if="trip.itinerary" class="pill pill-teal">预算待确认</span>
            </div>
            <div class="facts-grid">
              <div class="fact">
                <span><calendar-days :size="13" />天数</span>
                <b>{{ dayCount ? `${dayCount} 天` : '待确定' }}</b>
              </div>
              <div class="fact">
                <span><users :size="13" />同行</span>
                <b>{{ constraints?.travelers ? `${constraints.travelers} 人` : '待确定' }}</b>
              </div>
              <div class="fact">
                <span><wallet :size="13" />已知费用</span>
                <b class="num">{{ budget ? formatMoney(budget.total, budget.currency) : '—' }}</b>
              </div>
              <div class="fact">
                <span><wallet :size="13" />预算上限</span>
                <b class="num">{{ budget?.limit ? formatMoney(budget.limit, budget.currency) : '未设置' }}</b>
              </div>
            </div>
            <div v-if="budgetPercent !== null" class="trip-progress" style="margin-top: 14px">
              <div class="progress-label">
                <span>已用预算</span>
                <span>{{ budgetPercent }}%</span>
              </div>
              <div class="progress-track"><i :style="{ width: `${budgetPercent}%` }" /></div>
            </div>
            <ul v-if="budget?.lines?.length" class="budget-lines">
              <li v-for="(line, index) in budget.lines" :key="index" class="budget-line-row">
                <span>{{ budgetCategoryLabel(line.category) }} · {{ line.label }}</span>
                <b>{{ line.cost_known === false ? '待确认' : formatMoney(line.amount, budget.currency) }}</b>
              </li>
            </ul>
            <p v-if="budget?.unconfirmed_count" class="budget-unconfirmed">
              {{ budget.unconfirmed_count }} 项待确认
              <template v-if="budget.unconfirmed_labels?.length">
                ：{{ budget.unconfirmed_labels.join('、') }}
              </template>
            </p>
          </section>

          <section class="panel-card">
            <div class="panel-title">
              <h3><clock :size="18" />规划进度</h3>
              <span class="panel-sub">{{ Math.round(effectiveProgress * 100) }}%</span>
            </div>
            <ol class="step-list">
              <li
                v-for="(step, index) in planningSteps"
                :key="step.label"
                class="step-row"
                :class="{ 'is-done': step.done, 'is-active': step.active }"
              >
                <span class="step-dot">
                  <check v-if="step.done" :size="12" />
                  <template v-else>{{ index + 1 }}</template>
                </span>
                {{ step.label }}
                <small>
                  {{ step.done ? '完成' : step.active ? workflowStatusLabel(effectiveStatus) : '未开始' }}
                </small>
              </li>
            </ol>
            <router-link
              class="btn btn-soft btn-sm btn-block"
              style="margin-top: 14px"
              :to="`/trips/${trip.trip_id}/agents`"
            >
              <bot :size="15" />查看 Agent 执行状态
            </router-link>
          </section>

          <section v-if="cta && cta.to" class="cta-panel">
            <h3><shield :size="18" />{{ cta.title }}</h3>
            <p>{{ cta.description }}</p>
            <router-link class="btn btn-block" :to="cta.to">
              <arrow-right :size="15" />{{ cta.label }}
            </router-link>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>
