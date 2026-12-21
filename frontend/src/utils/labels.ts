import type {
  BookingStatus,
  Budget,
  BudgetLine,
  InformationStatus,
  TripSummary,
  WorkflowStatus,
} from '@/api/types';

const WORKFLOW_LABELS: Record<string, string> = {
  clarifying: '需求澄清',
  planning: '生成计划',
  researching: '并行查证',
  scheduling: '排程与预算',
  validating: '独立校验',
  repairing: '修复行程',
  awaiting_approval: '等待审批',
  saving: '保存交付包',
  completed: '已完成',
  blocked: '已阻塞',
  cancelled: '已取消',
  failed: '失败',
};

const APPROVAL_LABELS: Record<string, string> = {
  pending: '待审批',
  approved: '已批准',
  rejected: '已驳回',
  cancelled: '已取消',
};

const INFO_LABELS: Record<string, string> = {
  live_verified: '实时核验',
  cached_fresh: '缓存有效',
  estimated: '估算',
  user_provided: '用户提供',
  stale: '可能过期',
  unavailable: '不可用',
  conflicting: '信息冲突',
};

const BOOKING_LABELS: Record<string, string> = {
  not_booked: '未预订',
  requires_external_booking: '需自行预订',
  unavailable: '暂不可订',
};

const KIND_LABELS: Record<string, string> = {
  transport: '交通',
  attraction: '景点',
  hotel: '住宿',
  ticket: '票务',
  meal: '餐饮',
  free_time: '自由活动',
  other: '其他',
};

const KIND_TONES: Record<string, string> = {
  transport: 'pill-blue',
  attraction: 'pill-coral',
  hotel: 'pill-iris',
  ticket: 'pill-yellow',
  meal: 'pill-orange',
  free_time: 'pill-green',
  other: 'pill-neutral',
};

const BUDGET_LABELS: Record<string, string> = {
  transportation: '城际交通',
  accommodation: '住宿',
  tickets: '门票',
  local_transport: '市内交通',
  food: '餐饮',
  other: '其他',
};

export function workflowStatusLabel(status: WorkflowStatus): string {
  return WORKFLOW_LABELS[status] ?? status;
}

export function workflowTone(status: WorkflowStatus): string {
  switch (status) {
    case 'awaiting_approval':
      return 'pill-coral';
    case 'completed':
      return 'pill-green';
    case 'blocked':
    case 'failed':
      return 'pill-rose';
    case 'cancelled':
      return 'pill-neutral';
    default:
      return 'pill-orange';
  }
}

export function approvalStatusLabel(status?: string | null): string {
  if (!status) return '未提交';
  return APPROVAL_LABELS[status] ?? status;
}

export function infoStatusLabel(status: InformationStatus): string {
  return INFO_LABELS[status] ?? status;
}

export function infoStatusTone(status: InformationStatus): string {
  switch (status) {
    case 'live_verified':
      return 'pill-teal';
    case 'cached_fresh':
      return 'pill-blue';
    case 'estimated':
      return 'pill-orange';
    case 'user_provided':
      return 'pill-iris';
    case 'conflicting':
      return 'pill-rose';
    case 'stale':
      return 'pill-yellow';
    default:
      return 'pill-neutral';
  }
}

export function bookingStatusLabel(status?: BookingStatus | null): string {
  if (!status) return '';
  return BOOKING_LABELS[status] ?? status;
}

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

export function kindTone(kind: string): string {
  return KIND_TONES[kind] ?? 'pill-neutral';
}

export function budgetCategoryLabel(category: string): string {
  return BUDGET_LABELS[category] ?? category;
}

export function budgetVerdict(
  budget: { within_budget?: boolean | null } | null | undefined,
): boolean | null {
  if (!budget) return null;
  return typeof budget.within_budget === 'boolean' ? budget.within_budget : null;
}

export interface BudgetDisplay {
  total: number | null;
  perPerson: number | null;
  totalLabel: string;
  perPersonLabel: string;
}

export function budgetDisplay(budget: Budget | null | undefined): BudgetDisplay | null {
  if (!budget) return null;
  if ((budget.estimated_total ?? 0) > 0) {
    return {
      total: budget.reference_total ?? budget.total,
      perPerson: budget.reference_per_person ?? budget.per_person,
      totalLabel: '参考费用（含估算）',
      perPersonLabel: '人均参考（含估算）',
    };
  }
  if (budget.total === 0 && (budget.unconfirmed_count ?? 0) > 0) {
    return {
      total: null,
      perPerson: null,
      totalLabel: '已知费用',
      perPersonLabel: '人均',
    };
  }
  return {
    total: budget.total,
    perPerson: budget.per_person,
    totalLabel: '已知费用',
    perPersonLabel: '人均',
  };
}

export function budgetLineAmountText(line: BudgetLine, currency = 'CNY'): string {
  const subtotal = line.amount * (line.quantity ?? 1);
  if (line.cost_known === false) {
    return subtotal > 0 ? `估算 ${formatMoney(subtotal, currency)}` : '待确认';
  }
  return subtotal > 0 ? formatMoney(subtotal, currency) : '免费';
}

export function statusCategory(status: WorkflowStatus): 'planning' | 'reviewing' | 'completed' | 'closed' {
  if (status === 'awaiting_approval') return 'reviewing';
  if (status === 'completed') return 'completed';
  if (status === 'cancelled' || status === 'blocked' || status === 'failed') return 'closed';
  return 'planning';
}

export function filterCategory(trip: TripSummary): string {
  return statusCategory(trip.status);
}

export function formatMoney(value: number, currency = 'CNY'): string {
  try {
    return new Intl.NumberFormat('zh-CN', {
      style: 'currency',
      currency,
      minimumFractionDigits: Number.isInteger(value) ? 0 : 2,
      maximumFractionDigits: Number.isInteger(value) ? 0 : 2,
    }).format(value);
  } catch {
    return `${currency} ${value.toFixed(0)}`;
  }
}

export function formatDate(iso?: string | null): string {
  if (!iso) return '待确定';
  const date = new Date(iso.length <= 10 ? `${iso}T00:00:00` : iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
}

export function formatDateShort(iso?: string | null): string {
  if (!iso) return '';
  const date = new Date(iso.length <= 10 ? `${iso}T00:00:00` : iso);
  if (Number.isNaN(date.getTime())) return iso;
  const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  return `${date.getMonth() + 1}月${date.getDate()}日 ${weekdays[date.getDay()]}`;
}

export function formatDateTime(iso?: string | null): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatTime(iso?: string | null): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatElapsed(ms: number): string {
  if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

export function relativeTime(iso?: string | null): string {
  if (!iso) return '刚刚更新';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '刚刚更新';
  const diff = Date.now() - date.getTime();
  if (diff < 60_000) return '刚刚更新';
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前更新`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前更新`;
  return `${formatDate(iso)} 更新`;
}

export function isDateBeforeToday(timestamp: number, now: Date = new Date()): boolean {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  return timestamp < startOfToday;
}

export function formatDateRange(start?: string | null, end?: string | null): string {
  if (!start && !end) return '日期待确定';
  if (start && end) {
    if (start === end) return formatDate(start);
    return `${formatDate(start)} – ${formatDate(end)}`;
  }
  return formatDate(start ?? end);
}

export function formatShortRange(start?: string | null, end?: string | null): string {
  if (!start && !end) return '日期待确定';
  const startDate = start ? new Date(`${start}T00:00:00`) : null;
  const endDate = end ? new Date(`${end}T00:00:00`) : null;
  if (startDate && endDate && !Number.isNaN(startDate.getTime()) && !Number.isNaN(endDate.getTime())) {
    if (start === end) return formatDateShort(start);
    const sameYear = startDate.getFullYear() === endDate.getFullYear();
    const endText = sameYear
      ? `${endDate.getMonth() + 1}月${endDate.getDate()}日`
      : formatDateShort(end);
    return `${startDate.getFullYear()}年${startDate.getMonth() + 1}月${startDate.getDate()}日 – ${endText}`;
  }
  return formatDateShort(start ?? end);
}

export function tripDayCount(trip: Pick<TripSummary, 'trip_days' | 'start_date' | 'end_date'>): number | null {
  if (trip.trip_days) return trip.trip_days;
  if (trip.start_date && trip.end_date) {
    const start = new Date(`${trip.start_date}T00:00:00`).getTime();
    const end = new Date(`${trip.end_date}T00:00:00`).getTime();
    if (!Number.isNaN(start) && !Number.isNaN(end) && end >= start) {
      return Math.round((end - start) / 86_400_000) + 1;
    }
  }
  return null;
}
