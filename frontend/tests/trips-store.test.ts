import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TripSummary, TripView } from '@/api/types';
import { useTripsStore } from '@/stores/trips';

const mocks = vi.hoisted(() => ({ deleteTrip: vi.fn(), getTrip: vi.fn() }));

vi.mock('@/api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: { deleteTrip: mocks.deleteTrip, getTrip: mocks.getTrip },
}));

function summary(tripId: string): TripSummary {
  return { trip_id: tripId } as unknown as TripSummary;
}

function view(tripId: string): TripView {
  return { trip_id: tripId } as unknown as TripView;
}

describe('trips store deletion', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mocks.deleteTrip.mockReset();
    mocks.getTrip.mockReset();
  });

  it('removes the trip and its cached views after deletion', async () => {
    const store = useTripsStore();
    store.trips = [summary('trip-1'), summary('trip-2')];
    store.currentTrip = { trip_id: 'trip-1' } as unknown as TripView;
    store.packages = { 'trip-1': null };

    await store.deleteTrip('trip-1');

    expect(mocks.deleteTrip).toHaveBeenCalledWith('trip-1');
    expect(store.trips.map((trip) => trip.trip_id)).toEqual(['trip-2']);
    expect(store.currentTrip).toBeNull();
    expect('trip-1' in store.packages).toBe(false);
  });

  it('keeps state and rethrows when the API rejects the deletion', async () => {
    const store = useTripsStore();
    store.trips = [summary('trip-1')];
    mocks.deleteTrip.mockRejectedValueOnce(new Error('无法删除'));

    await expect(store.deleteTrip('trip-1')).rejects.toThrow('无法删除');

    expect(store.trips).toHaveLength(1);
    expect(store.actionError).toBe('无法删除');
  });
});

describe('trips store current trip routing', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mocks.deleteTrip.mockReset();
    mocks.getTrip.mockReset();
  });

  it('does not overwrite the viewed trip with a silent refresh of another trip', async () => {
    const store = useTripsStore();
    store.currentTrip = view('trip-current');
    mocks.getTrip.mockResolvedValueOnce(view('trip-latest'));

    await store.fetchTrip('trip-latest', { silent: true });

    expect(store.currentTrip?.trip_id).toBe('trip-current');
  });

  it('ignores a stale explicit fetch after navigating to another trip', async () => {
    const store = useTripsStore();
    let resolveOld: (trip: TripView) => void = () => undefined;
    let resolveLatest: (trip: TripView) => void = () => undefined;
    mocks.getTrip.mockImplementation((tripId: string) => {
      if (tripId === 'trip-old') {
        return new Promise<TripView>((resolve) => {
          resolveOld = resolve;
        });
      }
      return new Promise<TripView>((resolve) => {
        resolveLatest = resolve;
      });
    });

    const oldRequest = store.fetchTrip('trip-old');
    const latestRequest = store.fetchTrip('trip-latest');
    resolveLatest(view('trip-latest'));
    await latestRequest;
    expect(store.currentTrip?.trip_id).toBe('trip-latest');

    resolveOld(view('trip-old'));
    await oldRequest;
    expect(store.currentTrip?.trip_id).toBe('trip-latest');
  });
});
