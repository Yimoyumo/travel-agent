import { defineStore } from 'pinia';
import { ref } from 'vue';
import { ApiError, api } from '@/api/client';
import type {
  CreateTripPayload,
  PackageView,
  ReplanPayload,
  ResumePayload,
  RunEventMessage,
  TripSummary,
  TripView,
} from '@/api/types';

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export interface LiveTripState {
  connected: boolean;
  active: boolean;
  settled: boolean;
  run_id: string | null;
  run_status: string | null;
  current_node: string | null;
  progress: number;
  status: string | null;
  error: string | null;
  last_seq: number;
  events: RunEventMessage[];
}

export interface SettleResult {
  ok: boolean;
  status: string;
  error?: string;
}

function defaultLiveState(): LiveTripState {
  return {
    connected: false,
    active: false,
    settled: false,
    run_id: null,
    run_status: null,
    current_node: null,
    progress: 0,
    status: null,
    error: null,
    last_seq: 0,
    events: [],
  };
}

function payloadString(payload: Record<string, unknown>, key: string): string | null {
  const value = payload[key];
  return typeof value === 'string' && value ? value : null;
}

function settleResultFromState(state: LiveTripState): SettleResult {
  if (state.run_status === 'failed' || state.error) {
    return {
      ok: false,
      status: state.run_status ?? 'failed',
      error: state.error ?? '后台任务执行失败',
    };
  }
  return {
    ok: true,
    status: state.run_status ?? 'settled',
  };
}

export const useTripsStore = defineStore('trips', () => {
  const trips = ref<TripSummary[]>([]);
  const tripsLoading = ref(false);
  const tripsError = ref<string | null>(null);

  const currentTrip = ref<TripView | null>(null);
  const currentLoading = ref(false);
  const currentError = ref<string | null>(null);
  const trackedTripId = ref<string | null>(null);

  const packages = ref<Record<string, PackageView | null>>({});
  const packageLoading = ref<Record<string, boolean>>({});
  const packageError = ref<Record<string, string | null>>({});

  const actionLoading = ref(false);
  const actionError = ref<string | null>(null);

  const liveTrips = ref<Record<string, LiveTripState>>({});

  const eventSources = new Map<string, EventSource>();
  const settleWaiters = new Map<string, Array<(result: SettleResult) => void>>();

  function ensureLiveState(tripId: string): LiveTripState {
    if (!liveTrips.value[tripId]) {
      liveTrips.value[tripId] = defaultLiveState();
    }
    return liveTrips.value[tripId];
  }

  function resolveWaiters(tripId: string, result: SettleResult): void {
    const waiters = settleWaiters.get(tripId);
    if (!waiters?.length) return;
    settleWaiters.delete(tripId);
    for (const resolve of waiters) resolve(result);
  }

  function closeTripEvents(tripId: string): void {
    const source = eventSources.get(tripId);
    if (source) {
      source.onopen = null;
      source.onmessage = null;
      source.onerror = null;
      source.close();
      eventSources.delete(tripId);
    }
    const state = liveTrips.value[tripId];
    if (state) state.connected = false;
  }

  function settleTrip(tripId: string, result: SettleResult, state: LiveTripState): void {
    closeTripEvents(tripId);
    state.active = false;
    state.settled = true;
    state.connected = false;
    state.run_status = result.status;
    state.error = result.error ?? null;
    if (result.status === 'waiting_approval') state.status = 'awaiting_approval';
    else if (result.status === 'waiting_clarification') state.status = 'clarifying';
    else if (result.status === 'succeeded') state.status = 'completed';
    else if (result.status === 'cancelled') state.status = 'cancelled';
    resolveWaiters(tripId, result);
    void fetchTrip(tripId, { silent: true });
    void fetchTrips();
  }

  function handleEventMessage(tripId: string, raw: string): void {
    let message: RunEventMessage;
    try {
      message = JSON.parse(raw) as RunEventMessage;
    } catch {
      return;
    }
    const state = ensureLiveState(tripId);
    if (message.seq <= state.last_seq) return;
    state.last_seq = message.seq;
    state.events = [...state.events.slice(-199), message];
    const payload = message.payload ?? {};
    switch (message.type) {
      case 'run_started':
      case 'run_resumed':
        state.run_id = message.run_id;
        state.run_status = payloadString(payload, 'status') ?? 'running';
        state.active = true;
        state.settled = false;
        state.error = null;
        break;
      case 'node_started':
        state.current_node = payloadString(payload, 'node') ?? state.current_node;
        break;
      case 'node_finished': {
        const node = payloadString(payload, 'node');
        if (node) state.current_node = node;
        if (typeof payload.progress === 'number') {
          state.progress = Math.max(0, Math.min(1, payload.progress));
        }
        const status = payloadString(payload, 'status');
        if (status) state.status = status;
        break;
      }
      case 'tool_call':
        break;
      case 'approval_required':
        if (typeof payload.progress === 'number') state.progress = payload.progress;
        settleTrip(tripId, { ok: true, status: 'waiting_approval' }, state);
        break;
      case 'clarification_required':
        if (typeof payload.progress === 'number') state.progress = payload.progress;
        settleTrip(tripId, { ok: true, status: 'waiting_clarification' }, state);
        break;
      case 'run_completed':
        state.progress = 1;
        settleTrip(tripId, { ok: true, status: 'succeeded' }, state);
        break;
      case 'run_cancelled':
        settleTrip(tripId, { ok: true, status: 'cancelled' }, state);
        break;
      case 'run_failed':
        settleTrip(
          tripId,
          {
            ok: false,
            status: 'failed',
            error: payloadString(payload, 'error') ?? '后台任务执行失败',
          },
          state,
        );
        break;
      default:
        break;
    }
  }

  function connectTripEvents(tripId: string, options: { reset?: boolean } = {}): void {
    if (typeof EventSource === 'undefined') return;
    closeTripEvents(tripId);
    const state = ensureLiveState(tripId);
    if (options.reset !== false) {
      state.events = [];
      state.last_seq = 0;
      state.error = null;
      state.current_node = null;
    }
    state.active = true;
    state.settled = false;
    state.connected = false;
    state.run_status = state.run_status ?? 'queued';
    const source = new EventSource(api.tripEventsUrl(tripId, state.last_seq));
    eventSources.set(tripId, source);
    source.onopen = () => {
      state.connected = true;
    };
    source.onmessage = (event) => {
      handleEventMessage(tripId, String(event.data));
    };
    source.onerror = () => {
      state.connected = false;
    };
  }

  async function syncTripLive(tripId: string): Promise<void> {
    const existing = liveTrips.value[tripId];
    if (existing?.active && eventSources.has(tripId)) return;
    try {
      const run = await api.getLatestTripRun(tripId);
      const state = ensureLiveState(tripId);
      state.run_id = run.run_id;
      state.run_status = run.status;
      state.current_node = run.current_node ?? state.current_node;
      state.progress = run.progress;
      if (run.status === 'queued' || run.status === 'running') {
        connectTripEvents(tripId, { reset: true });
        state.events = [];
        state.last_seq = 0;
        state.run_id = run.run_id;
        state.run_status = run.status;
        state.current_node = run.current_node ?? null;
        state.progress = run.progress;
        state.active = true;
        state.settled = false;
      } else if (!state.active) {
        state.active = false;
        state.settled = true;
        state.error = run.error ?? null;
      }
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        // Status polling failure should not break the page; SSE will reconnect.
      }
    }
  }

  function waitForTripSettled(tripId: string, timeoutMs = 120_000): Promise<SettleResult> {
    const state = liveTrips.value[tripId];
    if (state?.settled && !state.active) {
      return Promise.resolve(settleResultFromState(state));
    }
    return new Promise((resolve) => {
      const waiters = settleWaiters.get(tripId) ?? [];
      let done = false;
      const finish = (result: SettleResult) => {
        if (done) return;
        done = true;
        resolve(result);
      };
      waiters.push(finish);
      settleWaiters.set(tripId, waiters);
      window.setTimeout(() => {
        finish({ ok: false, status: 'timeout', error: '等待后台任务超时' });
      }, timeoutMs);
    });
  }

  async function fetchTrips(): Promise<void> {
    tripsLoading.value = true;
    tripsError.value = null;
    try {
      trips.value = await api.listTrips();
    } catch (error) {
      tripsError.value = errorMessage(error);
    } finally {
      tripsLoading.value = false;
    }
  }

  async function fetchTrip(
    tripId: string,
    options: { silent?: boolean } = {},
  ): Promise<TripView | null> {
    const silent = options.silent === true;
    if (!silent) {
      trackedTripId.value = tripId;
      currentLoading.value = true;
      currentError.value = null;
      if (currentTrip.value && currentTrip.value.trip_id !== tripId) {
        currentTrip.value = null;
      }
    }
    try {
      const trip = await api.getTrip(tripId);
      if (silent) {
        if (trackedTripId.value === tripId && currentTrip.value?.trip_id === tripId) {
          currentTrip.value = trip;
        }
        return trip;
      }
      if (trackedTripId.value !== tripId) return trip;
      currentTrip.value = trip;
      return trip;
    } catch (error) {
      if (silent) return null;
      if (trackedTripId.value !== tripId) return null;
      const liveActive =
        liveTrips.value[tripId]?.active === true &&
        currentTrip.value?.trip_id === tripId;
      if (error instanceof ApiError && error.status === 404 && liveActive) {
        currentError.value = null;
        return null;
      }
      currentError.value = errorMessage(error);
      currentTrip.value = null;
      return null;
    } finally {
      if (!silent && trackedTripId.value === tripId) currentLoading.value = false;
    }
  }

  async function createTrip(payload: CreateTripPayload): Promise<TripView> {
    actionLoading.value = true;
    actionError.value = null;
    try {
      const trip = await api.createTrip(payload, true);
      trackedTripId.value = trip.trip_id;
      currentTrip.value = trip;
      connectTripEvents(trip.trip_id, { reset: true });
      void fetchTrips();
      return trip;
    } catch (error) {
      actionError.value = errorMessage(error);
      throw error;
    } finally {
      actionLoading.value = false;
    }
  }

  async function resumeTrip(tripId: string, payload: ResumePayload): Promise<TripView> {
    actionLoading.value = true;
    actionError.value = null;
    try {
      const trip = await api.resumeTrip(tripId, payload, true);
      trackedTripId.value = tripId;
      currentTrip.value = trip;
      connectTripEvents(tripId, { reset: true });
      return trip;
    } catch (error) {
      actionError.value = errorMessage(error);
      throw error;
    } finally {
      actionLoading.value = false;
    }
  }

  async function replanTrip(tripId: string, payload: ReplanPayload): Promise<TripView> {
    actionLoading.value = true;
    actionError.value = null;
    try {
      const trip = await api.replanTrip(tripId, payload, true);
      trackedTripId.value = tripId;
      currentTrip.value = trip;
      connectTripEvents(tripId, { reset: true });
      return trip;
    } catch (error) {
      actionError.value = errorMessage(error);
      throw error;
    } finally {
      actionLoading.value = false;
    }
  }

  async function deleteTrip(tripId: string): Promise<void> {
    actionLoading.value = true;
    actionError.value = null;
    try {
      await api.deleteTrip(tripId);
      trips.value = trips.value.filter((trip) => trip.trip_id !== tripId);
      if (currentTrip.value?.trip_id === tripId) currentTrip.value = null;
      if (trackedTripId.value === tripId) trackedTripId.value = null;
      closeTripEvents(tripId);
      delete liveTrips.value[tripId];
      delete packages.value[tripId];
      delete packageLoading.value[tripId];
      delete packageError.value[tripId];
    } catch (error) {
      actionError.value = errorMessage(error);
      throw error;
    } finally {
      actionLoading.value = false;
    }
  }

  async function fetchPackage(tripId: string, force = false): Promise<PackageView | null> {
    if (!force && tripId in packages.value) {
      return packages.value[tripId] ?? null;
    }
    packageLoading.value = { ...packageLoading.value, [tripId]: true };
    packageError.value = { ...packageError.value, [tripId]: null };
    try {
      const result = await api.getPackage(tripId);
      packages.value = { ...packages.value, [tripId]: result };
      return result;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        packages.value = { ...packages.value, [tripId]: null };
        return null;
      }
      packageError.value = { ...packageError.value, [tripId]: errorMessage(error) };
      return null;
    } finally {
      packageLoading.value = { ...packageLoading.value, [tripId]: false };
    }
  }

  return {
    trips,
    tripsLoading,
    tripsError,
    currentTrip,
    currentLoading,
    currentError,
    packages,
    packageLoading,
    packageError,
    actionLoading,
    actionError,
    liveTrips,
    fetchTrips,
    fetchTrip,
    syncTripLive,
    waitForTripSettled,
    connectTripEvents,
    closeTripEvents,
    createTrip,
    resumeTrip,
    replanTrip,
    deleteTrip,
    fetchPackage,
  };
});
