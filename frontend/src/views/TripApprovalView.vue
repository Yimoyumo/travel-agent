<script setup lang="ts">
import {
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronRight,
  CircleCheck,
  Clock,
  Info,
  LoaderCircle,
  Pencil,
  RotateCcw,
  Shield,
  Sparkles,
  TriangleExclamationPoint,
} from '@lucide/vue';
import { NButton, NInput, useMessage } from 'naive-ui';
import { computed, nextTick, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import type { TripView } from '@/api/types';
import TripSubnav from '@/components/TripSubnav.vue';
import { useTripsStore } from '@/stores/trips';
import {
  canRequestReplan,
  canRetryRepair,
  defaultReplanFeedback,
} from '@/utils/approval';
import {
  approvalStatusLabel,
  budgetDisplay,
  formatDateRange,
  formatMoney,
  workflowStatusLabel,
  workflowTone,
} from '@/utils/labels';
import { enhanceMotion } from '@/utils/motion';

const route = useRoute();
const router = useRouter();
const message = useMessage();
const tripsStore = useTripsStore();

const tripId = computed(() => String(route.params.tripId ?? ''));
const trip = computed(() => tripsStore.currentTrip);
const validation = computed(() => trip.value?.validation ?? null);
const itinerary = computed(() => trip.value?.itinerary ?? null);
const budgetSummary = computed(() => {
  const data = budgetDisplay(itinerary.value?.budget);
  if (!data) return '费用待确认';
  const currency = itinerary.value?.budget?.currency ?? 'CNY';
  const totalText = data.total === null ? '待确认' : formatMoney(data.total, currency);
  const perPersonText =
    data.perPerson === null ? '待确认' : formatMoney(data.perPerson, currency);
  return `${data.totalLabel} ${totalText}（${data.perPersonLabel} ${perPersonText}）`;
});

const approvalInterrupt = computed(
  () => trip.value?.interrupts.find((item) => item.type === 'approval') ?? null,
);
const approvalRequest = computed(() => trip.value?.approval?.request ?? null);
const approvalId = computed(
  () => approvalInterrupt.value?.approval_id ?? approvalRequest.value?.approval_id ?? null,
);
const approvalParams = computed<Record<string, unknown>>(() => {
  const fromInterrupt = approvalInterrupt.value?.params;
  if (fromInterrupt) return fromInterrupt;
  const params = approvalRequest.value?.params;
  if (!params) return {};
  return { ...params };
});
const approvalFormats = computed<string[]>(() => {
  const formats = approvalParams.value.formats;
  return Array.isArray(formats) ? formats.map((item) => String(item)) : [];
});
const requiredScope = computed(
  () =>
    approvalInterrupt.value?.action
      ? approvalRequest.value?.required_scope ?? 'itinerary:write'
      : approvalRequest.value?.required_scope ?? 'itinerary:write',
);
const liveState = computed(() => tripsStore.liveTrips[tripId.value] ?? null);
const liveActive = computed(() => Boolean(liveState.value?.active));
const contentHash = computed(() => {
  const hash = approvalParams.value.content_hash;
  if (typeof hash !== 'string' || !hash) return '—';
  return hash.length > 18 ? `${hash.slice(0, 12)}…${hash.slice(-6)}` : hash;
});
const approvalStatus = computed(() => trip.value?.approval_status ?? trip.value?.approval?.status ?? null);
const pendingApproval = computed(
  () => Boolean(approvalId.value) && approvalStatus.value === 'pending' && Boolean(approvalInterrupt.value),
);
const approved = computed(() => approvalStatus.value === 'approved');

const passStats = computed(() => ({
  hardErrors: validation.value?.hard_errors.length ?? 0,
  warnings: validation.value?.warnings.length ?? 0,
  gaps: validation.value?.evidence_gaps.length ?? 0,
}));

const validationTitle = computed(() => {
  switch (validation.value?.status) {
    case 'pass':
      return '行程校验通过';
    case 'needs_repair':
      return '行程需要修复';
    case 'blocked':
      return '校验未通过，行程已阻塞';
    default:
      return '等待独立校验';
  }
});
const validationDescription = computed(() => {
  switch (validation.value?.status) {
    case 'pass':
      return '独立校验 Agent 与确定性规则共同检查，可以进入审批。';
    case 'needs_repair':
      return '校验发现问题，Planner 会自动修复后重新校验。';
    case 'blocked':
      return '存在硬约束问题且已达到自动修复上限；系统会放行到人工审批，请逐项确认后再决定批准或重新规划。';
    default:
      return '行程生成后会由 Validator Agent 与确定性服务共同校验。';
  }
});

const pendingItems = computed(() => {
  const items: Array<{ title: string; text: string; warn?: boolean }> = [];
  for (const issue of validation.value?.hard_errors ?? []) {
    items.push({ title: '硬约束问题', text: issue.message, warn: true });
  }
  for (const warning of validation.value?.warnings ?? []) {
    items.push({ title: '校验提醒', text: warning.message, warn: true });
  }
  for (const gap of validation.value?.evidence_gaps ?? []) {
    items.push({ title: '证据缺口', text: gap.description, warn: true });
  }
  for (const pending of itinerary.value?.pending_confirmations ?? []) {
    items.push({ title: '待确认', text: pending, warn: true });
  }
  for (const risk of itinerary.value?.risks ?? []) {
    items.push({ title: '风险提示', text: risk, warn: true });
  }
  return items;
});

const rejectOpen = ref(false);
const rejectFeedback = ref('');
const replanFeedback = ref('');
const approving = ref(false);
const rejecting = ref(false);
const cancelling = ref(false);
const replanning = ref(false);

const canReplan = computed(() => {
  const state = trip.value;
  if (!state) return false;
  return canRequestReplan(
    state.status,
    state.approval?.round,
    state.approval?.max_rounds,
  );
});
const canRetry = computed(() => {
  const state = trip.value;
  if (!state) return false;
  return canRetryRepair(state.status, state.approval?.round, state.approval?.max_rounds);
});

async function loadTrip(): Promise<void> {
  const id = tripId.value;
  if (!id) return;
  await tripsStore.fetchTrip(id);
  await tripsStore.syncTripLive(id);
  await nextTick();
  enhanceMotion(document);
}

watch(tripId, loadTrip, { immediate: true });

async function approve(): Promise<void> {
  if (!trip.value || approving.value) return;
  approving.value = true;
  const id = trip.value.trip_id;
  try {
    await tripsStore.resumeTrip(id, {
      decision: 'approve',
      approval_id: approvalId.value ?? undefined,
      granted_scopes: [requiredScope.value],
    });
    const result = await tripsStore.waitForTripSettled(id);
    await tripsStore.fetchTrip(id);
    if (!result.ok) {
      message.error(result.error ?? '审批执行失败');
      return;
    }
    message.success('审批已通过，正在生成行程交付包');
    await router.push(`/trips/${id}/package`);
  } catch (error) {
    message.error(error instanceof Error ? error.message : '审批失败');
  } finally {
    approving.value = false;
  }
}

async function reject(): Promise<void> {
  if (!trip.value || rejecting.value) return;
  const feedback = rejectFeedback.value.trim();
  if (!feedback) {
    message.warning('驳回需要填写修改意见');
    return;
  }
  rejecting.value = true;
  const id = trip.value.trip_id;
  try {
    await tripsStore.resumeTrip(id, {
      decision: 'reject',
      feedback,
      approval_id: approvalId.value ?? undefined,
    });
    const result = await tripsStore.waitForTripSettled(id);
    await tripsStore.fetchTrip(id);
    rejectFeedback.value = '';
    rejectOpen.value = false;
    if (result.ok) {
      message.success('已提交驳回意见，正在重新规划行程');
    } else {
      message.error(result.error ?? '驳回失败');
    }
    await nextTick();
    enhanceMotion(document);
  } catch (error) {
    message.error(error instanceof Error ? error.message : '驳回失败');
  } finally {
    rejecting.value = false;
  }
}

async function cancelTrip(): Promise<void> {
  if (!trip.value || cancelling.value) return;
  cancelling.value = true;
  const id = trip.value.trip_id;
  try {
    await tripsStore.resumeTrip(id, {
      decision: 'cancel',
      approval_id: approvalId.value ?? undefined,
    });
    const result = await tripsStore.waitForTripSettled(id);
    await tripsStore.fetchTrip(id);
    if (result.ok) {
      message.success('已取消本次规划');
    } else {
      message.error(result.error ?? '取消失败');
    }
  } catch (error) {
    message.error(error instanceof Error ? error.message : '取消失败');
  } finally {
    cancelling.value = false;
  }
}

async function retryRepair(): Promise<void> {
  if (!trip.value) return;
  replanFeedback.value = defaultReplanFeedback(trip.value.status);
  await replan();
}

async function replan(): Promise<void> {
  if (!trip.value || replanning.value) return;
  const feedback =
    replanFeedback.value.trim() || defaultReplanFeedback(trip.value.status);
  replanning.value = true;
  const id = trip.value.trip_id;
  try {
    await tripsStore.replanTrip(id, { feedback });
    const result = await tripsStore.waitForTripSettled(id);
    await tripsStore.fetchTrip(id);
    if (result.ok) {
      replanFeedback.value = '';
      message.success('已提交修改意见，行程已更新');
    } else {
      message.error(result.error ?? '重新规划失败');
    }
    await nextTick();
    enhanceMotion(document);
  } catch (error) {
    message.error(error instanceof Error ? error.message : '重新规划失败');
  } finally {
    replanning.value = false;
  }
}

function tripTitle(state: TripView): string {
  return state.itinerary?.title || state.request?.raw_input?.slice(0, 26) || '未命名行程';
}
</script>

<template>
  <div class="trip-approval-view">
    <div v-if="tripsStore.currentLoading && !trip" class="loading-panel">
      <span class="spinner" aria-hidden="true"></span>正在加载校验与审批…
    </div>

    <div v-else-if="tripsStore.currentError && !trip" class="error-banner">
      <span>{{ tripsStore.currentError }}</span>
      <router-link class="btn btn-ghost btn-sm" to="/trips">返回我的行程</router-link>
    </div>

    <template v-else-if="trip">
      <nav class="breadcrumb" aria-label="面包屑">
        <router-link to="/trips">我的行程</router-link>
        <chevron-right :size="14" />
        <router-link :to="`/trips/${trip.trip_id}`">{{ tripTitle(trip) }}</router-link>
        <chevron-right :size="14" />
        <span>校验与审批</span>
      </nav>

      <div class="page-head">
        <div>
          <span class="pill" :class="workflowTone(trip.status)" style="margin-bottom: 10px">
            <shield :size="13" />{{ workflowStatusLabel(trip.status) }}
            <template v-if="liveActive && liveState?.current_node"> · {{ liveState.current_node }}</template>
          </span>
          <h1><shield :size="28" />校验与审批</h1>
          <p>
            {{ tripTitle(trip) }} · 第 {{ trip.revision }} 版
            <template v-if="trip.request?.constraints">
              · {{ trip.request.constraints.origin || '出发地待定' }} →
              {{ (trip.request.constraints.destinations ?? []).join(' / ') || '目的地待定' }}
              · {{ formatDateRange(trip.request.constraints.date_range?.start_date, trip.request.constraints.date_range?.end_date) }}
            </template>
          </p>
        </div>
        <router-link class="btn btn-ghost" :to="`/trips/${trip.trip_id}`">
          <arrow-left :size="15" />返回行程详情
        </router-link>
      </div>

      <trip-subnav :trip-id="trip.trip_id" active="approval" />

      <div class="approval-layout">
        <div class="approval-main">
          <section class="pass-banner" :class="{ 'is-failed': validation?.status === 'blocked' }" aria-labelledby="pass-title">
            <span class="pass-icon">
              <circle-check v-if="validation?.status === 'pass'" :size="26" />
              <triangle-exclamation-point v-else-if="validation?.status === 'blocked'" :size="26" />
              <loader-circle v-else class="spin" :size="26" />
            </span>
            <div>
              <h2 id="pass-title">{{ validationTitle }}</h2>
              <p>{{ validationDescription }}</p>
            </div>
            <div class="pass-stats">
              <div><b>{{ passStats.hardErrors }}</b><span>硬约束错误</span></div>
              <div><b>{{ passStats.warnings }}</b><span>条提醒</span></div>
              <div><b>{{ passStats.gaps }}</b><span>证据缺口</span></div>
            </div>
          </section>

          <div class="checks">
            <article v-if="validation?.status === 'pass'" class="check-card">
              <span class="check-icon"><circle-check :size="16" /></span>
              <div>
                <strong>确定性硬约束校验通过</strong>
                <p>
                  预算、排程、时间冲突、来源状态与链接检查全部通过；{{ budgetSummary }}。
                </p>
              </div>
            </article>

            <article
              v-for="issue in validation?.hard_errors ?? []"
              :key="`hard-${issue.code}-${issue.item_id ?? ''}`"
              class="check-card is-warn"
            >
              <span class="check-icon"><triangle-exclamation-point :size="15" /></span>
              <div>
                <strong>硬约束错误 · {{ issue.code }}</strong>
                <p>
                  {{ issue.message }}
                  <template v-if="issue.suggested_fix"> · 建议：{{ issue.suggested_fix }}</template>
                </p>
              </div>
            </article>

            <article
              v-for="warning in validation?.warnings ?? []"
              :key="`warn-${warning.code}-${warning.item_id ?? ''}`"
              class="check-card is-warn">
              <span class="check-icon"><triangle-exclamation-point :size="15" /></span>
              <div>
                <strong>提醒 · {{ warning.code }}</strong>
                <p>
                  {{ warning.message }}
                  <template v-if="warning.suggested_fix"> · 建议：{{ warning.suggested_fix }}</template>
                </p>
              </div>
            </article>

            <article v-if="validation?.suggested_actions?.length" class="check-card">
              <span class="check-icon"><info :size="16" /></span>
              <div>
                <strong>建议动作</strong>
                <p>{{ validation.suggested_actions.join('；') }}</p>
              </div>
            </article>
          </div>

          <section class="panel-card" style="margin-top: 22px">
            <div class="panel-title">
              <h3><triangle-exclamation-point :size="18" />需要留意</h3>
              <span class="pill pill-orange">{{ pendingItems.length }} 项</span>
            </div>
            <ul v-if="pendingItems.length" class="pending-list">
              <li v-for="(item, index) in pendingItems" :key="index">
                <triangle-exclamation-point :size="15" />
                <span><strong>{{ item.title }}：</strong>{{ item.text }}</span>
              </li>
            </ul>
            <p v-else class="empty-hint">暂无额外风险或待确认项。</p>
            <div class="source-row" aria-label="本次证据来源">
              <span class="source-chip"><i />证据 <b>{{ trip.evidence_count }} 条</b></span>
              <span class="source-chip"><i class="cached" />候选 <b>{{ trip.candidate_count }} 个</b></span>
              <span class="source-chip"><i class="est" />版本 <b>revision {{ trip.revision }}</b></span>
              <span class="source-chip"><i />记录 <b>{{ trip.thread_id }}</b></span>
            </div>
          </section>

          <section v-if="canReplan" class="panel-card" style="margin-top: 22px">
            <div class="panel-title">
              <h3><rotate-ccw :size="18" />重新规划行程</h3>
              <span class="panel-sub">已用审批轮次 {{ trip.approval?.round ?? 0 }} / {{ trip.approval?.max_rounds ?? 2 }}</span>
            </div>
            <p class="panel-sub" style="margin-bottom: 12px">
              如果对当前行程还不满意，可以填写修改意见，Planner 会生成新的修订版本。
            </p>
            <n-input
              v-model:value="replanFeedback"
              type="textarea"
              :autosize="{ minRows: 2, maxRows: 4 }"
              placeholder="例如：希望第二天更轻松，减少一个付费景点，酒店换成更经济的选项。"
            />
            <div class="clarification-actions" style="margin-top: 12px">
              <n-button type="primary" :loading="replanning" @click="replan">
                <template #icon><rotate-ccw :size="15" /></template>
                提交并重新规划
              </n-button>
            </div>
          </section>
        </div>

        <!-- 审批卡片 -->
        <aside class="approval-card" aria-labelledby="approval-title">
          <div class="approval-head">
            <span class="pill" :class="pendingApproval ? 'pill-coral' : approved ? 'pill-green' : 'pill-neutral'">
              <shield :size="13" />{{ pendingApproval ? '等待你的审批' : approvalStatusLabel(approvalStatus) }}
            </span>
            <h2 id="approval-title">
              {{ pendingApproval ? '保存这份行程交付包' : approved ? '行程交付包已批准' : '当前无可审批请求' }}
            </h2>
            <p v-if="pendingApproval">批准后将写入本机输出目录，可随时下载与打印。</p>
            <p v-else-if="approved">当前版本已批准，可以前往交付包页面查看与下载文件。</p>
            <p v-else>行程到达审批阶段后，会在这里展示结构化写参数与审批按钮。</p>
          </div>
          <div class="approval-body">
            <template v-if="pendingApproval">
              <dl class="params">
                <div><dt>动作</dt><dd>{{ approvalInterrupt?.action || 'save-itinerary' }}</dd></div>
                <div><dt>行程版本</dt><dd>revision {{ trip.revision }}</dd></div>
                <div><dt>所需权限</dt><dd>{{ requiredScope }}</dd></div>
                <div v-if="approvalFormats.length">
                  <dt>输出格式</dt>
                  <dd class="chips">
                    <span v-for="format in approvalFormats" :key="format">{{ format }}</span>
                  </dd>
                </div>
                <div><dt>内容哈希</dt><dd class="hash">{{ contentHash }}</dd></div>
              </dl>

              <div class="approval-actions">
                <n-button
                  type="primary"
                  size="large"
                  block
                  :loading="approving"
                  @click="approve"
                >
                  <template #icon><check :size="17" /></template>
                  批准并生成行程包
                </n-button>
                <button
                  class="btn btn-danger-ghost btn-block"
                  type="button"
                  :aria-expanded="rejectOpen"
                  aria-controls="reject-box"
                  @click="rejectOpen = !rejectOpen"
                >
                  <pencil :size="16" />驳回并修改行程
                </button>
                <div v-if="rejectOpen" id="reject-box" class="reject-box is-open">
                  <label for="reject-feedback">请说明需要调整的地方（必填）</label>
                  <n-input
                    id="reject-feedback"
                    v-model:value="rejectFeedback"
                    type="textarea"
                    :autosize="{ minRows: 3, maxRows: 5 }"
                    placeholder="例如：酒店预算占比偏高，请换成更经济的酒店，并减少一个付费景点。"
                  />
                  <n-button
                    block
                    ghost
                    type="error"
                    :loading="rejecting"
                    @click="reject"
                  >
                    提交驳回意见
                  </n-button>
                </div>
                <button
                  class="btn btn-quiet"
                  type="button"
                  :disabled="cancelling"
                  @click="cancelTrip"
                >
                  <loader-circle v-if="cancelling" class="spin" :size="14" />
                  取消本次规划
                </button>
              </div>
            </template>

            <template v-else-if="approved">
              <div class="approval-actions">
                <router-link class="btn btn-primary btn-lg btn-block" :to="`/trips/${trip.trip_id}/package`">
                  <arrow-right :size="16" />查看行程交付包
                </router-link>
                <router-link class="btn btn-soft btn-block" :to="`/trips/${trip.trip_id}/agents`">
                  <sparkles :size="16" />查看 Agent 执行状态
                </router-link>
              </div>
            </template>

            <template v-else>
              <p v-if="canRetry" class="panel-sub" style="margin-bottom: 12px">
                校验未通过且已达到自动修复上限。可以再修复一次：系统会重新规划并最多再自动修复一轮。
              </p>
              <div class="approval-actions">
                <button
                  v-if="canRetry"
                  class="btn btn-primary btn-lg btn-block"
                  type="button"
                  :disabled="replanning"
                  @click="retryRepair"
                >
                  <loader-circle v-if="replanning" class="spin" :size="16" />
                  <rotate-ccw v-else :size="16" />再修复一次
                </button>
                <router-link class="btn btn-soft btn-block" :to="`/trips/${trip.trip_id}/agents`">
                  <clock :size="16" />查看 Agent 执行状态
                </router-link>
                <router-link class="btn btn-soft btn-block" :to="`/trips/${trip.trip_id}`">
                  <arrow-left :size="16" />返回行程详情
                </router-link>
              </div>
            </template>
          </div>
          <div class="approval-foot">审批会记录到本机审计日志 · 支持幂等保存与重放</div>
        </aside>
      </div>
    </template>
  </div>
</template>
