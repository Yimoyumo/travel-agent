/** Shared approval/replan state helpers for trip views. */

const REPLANNABLE_STATUSES = [
  'completed',
  'awaiting_approval',
  'cancelled',
  'blocked',
  'failed',
];

/** Return whether a trip can start another feedback-driven revision. */
export function canRequestReplan(
  status: string | null | undefined,
  round: number | null | undefined,
  maxRounds: number | null | undefined,
): boolean {
  if (!status || !REPLANNABLE_STATUSES.includes(status)) return false;
  return (round ?? 0) < (maxRounds ?? 2);
}

/** Return whether a blocked/failed trip should show a retry-repair action. */
export function canRetryRepair(
  status: string | null | undefined,
  round: number | null | undefined,
  maxRounds: number | null | undefined,
): boolean {
  return (
    (status === 'blocked' || status === 'failed') &&
    canRequestReplan(status, round, maxRounds)
  );
}

/** Return the default feedback used when the user retries without typing. */
export function defaultReplanFeedback(status: string | null | undefined): string {
  if (status === 'blocked' || status === 'failed') {
    return '继续修复当前校验未通过的问题，并保留已有可用安排。';
  }
  return '请重新规划当前行程。';
}
