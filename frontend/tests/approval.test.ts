import { describe, expect, it } from 'vitest';
import {
  canRequestReplan,
  canRetryRepair,
  defaultReplanFeedback,
} from '@/utils/approval';

describe('approval utilities', () => {
  it('allows replanning from reviewable and terminal statuses below the round cap', () => {
    expect(canRequestReplan('blocked', 1, 2)).toBe(true);
    expect(canRequestReplan('awaiting_approval', 0, 2)).toBe(true);
    expect(canRequestReplan('completed', 1, 2)).toBe(true);
    expect(canRequestReplan('blocked', 2, 2)).toBe(false);
    expect(canRequestReplan('planning', 0, 2)).toBe(false);
    expect(canRequestReplan(null, 0, 2)).toBe(false);
  });

  it('offers a retry-repair action only for blocked or failed trips', () => {
    expect(canRetryRepair('blocked', 1, 2)).toBe(true);
    expect(canRetryRepair('failed', 0, 2)).toBe(true);
    expect(canRetryRepair('blocked', 2, 2)).toBe(false);
    expect(canRetryRepair('awaiting_approval', 0, 2)).toBe(false);
  });

  it('provides a repair-oriented default feedback for blocked trips', () => {
    expect(defaultReplanFeedback('blocked')).toContain('继续修复');
    expect(defaultReplanFeedback('failed')).toContain('继续修复');
    expect(defaultReplanFeedback('awaiting_approval')).toBe('请重新规划当前行程。');
  });
});
