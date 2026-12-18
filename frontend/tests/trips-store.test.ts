import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TripSummary, TripView } from '@/api/types';
import { useTripsStore } from '@/stores/trips';

const mocks = vi.hoisted(() => ({ deleteTrip: vi.fn() }));

vi.mock('@/api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: { deleteTrip: mocks.deleteTrip },
}));

function summary(tripId: string): TripSummary {
  return { trip_id: tripId } as unknown as TripSummary;
}

describe('trips store deletion', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mocks.deleteTrip.mockReset();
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
