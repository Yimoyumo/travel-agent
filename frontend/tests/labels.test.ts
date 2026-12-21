import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { Budget, TripSummary } from '@/api/types';
import TripCard from '@/components/TripCard.vue';
import {
  budgetDisplay,
  budgetLineAmountText,
  budgetVerdict,
  filterCategory,
  formatDateRange,
  formatMoney,
  infoStatusTone,
  isDateBeforeToday,
  statusCategory,
  tripDayCount,
  workflowStatusLabel,
} from '@/utils/labels';

describe('labels utilities', () => {
  it('maps workflow statuses to Chinese labels and categories', () => {
    expect(workflowStatusLabel('awaiting_approval')).toBe('等待审批');
    expect(statusCategory('awaiting_approval')).toBe('reviewing');
    expect(statusCategory('researching')).toBe('planning');
    expect(statusCategory('completed')).toBe('completed');
    expect(statusCategory('cancelled')).toBe('closed');
  });

  it('formats money and date ranges for zh-CN', () => {
    expect(formatMoney(4344)).toContain('4,344');
    expect(formatDateRange('2026-12-26', '2026-12-28')).toContain('2026年12月26日');
    expect(formatDateRange(null, null)).toBe('日期待确定');
  });

  it('disables calendar dates before today while keeping today selectable', () => {
    const now = new Date(2026, 11, 21, 15, 30);
    const startOfToday = new Date(2026, 11, 21, 0, 0).getTime();
    const startOfYesterday = new Date(2026, 11, 20, 0, 0).getTime();
    const startOfTomorrow = new Date(2026, 11, 22, 0, 0).getTime();

    expect(isDateBeforeToday(startOfYesterday, now)).toBe(true);
    expect(isDateBeforeToday(startOfToday - 1, now)).toBe(true);
    expect(isDateBeforeToday(startOfToday, now)).toBe(false);
    expect(isDateBeforeToday(startOfTomorrow, now)).toBe(false);
  });

  it('calculates inclusive trip days and info tones', () => {
    expect(
      tripDayCount({ trip_days: null, start_date: '2026-12-26', end_date: '2026-12-28' }),
    ).toBe(3);
    expect(tripDayCount({ trip_days: 5, start_date: null, end_date: null })).toBe(5);
    expect(infoStatusTone('live_verified')).toBe('pill-teal');
    expect(infoStatusTone('estimated')).toBe('pill-orange');
  });

  it('keeps unknown budget verdict as pending instead of inferring from total', () => {
    expect(budgetVerdict({ within_budget: null })).toBeNull();
    expect(budgetVerdict({ within_budget: true })).toBe(true);
    expect(budgetVerdict({ within_budget: false })).toBe(false);
    expect(budgetVerdict(null)).toBeNull();
  });

  it('uses reference totals for budgets with estimated costs', () => {
    const budget: Budget = {
      currency: 'CNY',
      lines: [],
      total: 0,
      per_person: 0,
      estimated_total: 1600,
      estimated_per_person: 800,
      reference_total: 1600,
      reference_per_person: 800,
      unconfirmed_count: 2,
    };
    const display = budgetDisplay(budget);
    expect(display?.total).toBe(1600);
    expect(display?.perPerson).toBe(800);
    expect(display?.totalLabel).toContain('估算');
    expect(budgetDisplay({ ...budget, estimated_total: 0, unconfirmed_count: 2 })?.total).toBeNull();
    expect(budgetDisplay({ ...budget, total: 473, estimated_total: 0 })?.totalLabel).toBe('已知费用');
  });

  it('marks estimated budget lines distinctly from pending costs', () => {
    expect(
      budgetLineAmountText({
        category: 'tickets',
        label: 'museum',
        amount: 400,
        quantity: 2,
        cost_known: false,
      }),
    ).toContain('800');
    expect(
      budgetLineAmountText({
        category: 'tickets',
        label: 'museum',
        amount: 0,
        cost_known: false,
      }),
    ).toBe('待确认');
    expect(
      budgetLineAmountText({
        category: 'tickets',
        label: 'museum',
        amount: 0,
        cost_known: true,
      }),
    ).toBe('免费');
  });
});

describe('TripCard', () => {
  const baseTrip: TripSummary = {
    trip_id: 'trip-demo',
    thread_id: 'trip-demo',
    status: 'awaiting_approval',
    progress: 0.68,
    revision: 1,
    approval_status: 'pending',
    title: '三日京华 · 历史文化行',
    raw_input: '上海去北京玩3天',
    origin: '上海',
    destinations: ['北京'],
    start_date: '2026-12-26',
    end_date: '2026-12-28',
    travelers: 2,
    trip_days: 3,
    budget_limit: 6000,
    known_cost: 4344,
    currency: 'CNY',
    package_available: false,
    updated_at: '2026-12-17T10:00:00Z',
  };

  it('offers trip detail and approval entry for awaiting trips', () => {
    expect(filterCategory(baseTrip)).toBe('reviewing');
    const wrapper = mount(TripCard, {
      props: { trip: baseTrip },
      global: {
        stubs: {
          RouterLink: {
            props: ['to'],
            template: '<a :href="to"><slot /></a>',
          },
        },
      },
    });
    expect(wrapper.text()).toContain('三日京华 · 历史文化行');
    expect(wrapper.text()).toContain('上海 → 北京');
    const links = wrapper.findAll('a').map((link) => link.attributes('href'));
    expect(links).toContain('/trips/trip-demo');
    expect(links).toContain('/trips/trip-demo/approval');
  });

  it('shows package entry for completed trips with a package', () => {
    const wrapper = mount(TripCard, {
      props: {
        trip: {
          ...baseTrip,
          status: 'completed',
          approval_status: 'approved',
          package_available: true,
        },
      },
      global: {
        stubs: {
          RouterLink: {
            props: ['to'],
            template: '<a :href="to"><slot /></a>',
          },
        },
      },
    });
    const links = wrapper.findAll('a').map((link) => link.attributes('href'));
    expect(links).toContain('/trips/trip-demo/package');
  });
});
