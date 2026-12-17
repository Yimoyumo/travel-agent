import { defineStore } from 'pinia';
import { ref } from 'vue';
import { ApiError, api } from '@/api/client';
import type {
  CreateTripPayload,
  PackageView,
  ReplanPayload,
  ResumePayload,
  TripSummary,
  TripView,
} from '@/api/types';

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export const useTripsStore = defineStore('trips', () => {
  const trips = ref<TripSummary[]>([]);
  const tripsLoading = ref(false);
  const tripsError = ref<string | null>(null);

  const currentTrip = ref<TripView | null>(null);
  const currentLoading = ref(false);
  const currentError = ref<string | null>(null);

  const packages = ref<Record<string, PackageView | null>>({});
  const packageLoading = ref<Record<string, boolean>>({});
  const packageError = ref<Record<string, string | null>>({});

  const actionLoading = ref(false);
  const actionError = ref<string | null>(null);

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

  async function fetchTrip(tripId: string, options: { silent?: boolean } = {}): Promise<TripView | null> {
    if (!options.silent) {
      currentLoading.value = true;
      currentError.value = null;
    }
    try {
      const trip = await api.getTrip(tripId);
      if (currentTrip.value && currentTrip.value.trip_id !== tripId) {
        currentTrip.value = null;
      }
      currentTrip.value = trip;
      return trip;
    } catch (error) {
      currentError.value = errorMessage(error);
      if (!options.silent) currentTrip.value = null;
      return null;
    } finally {
      if (!options.silent) currentLoading.value = false;
    }
  }

  async function createTrip(payload: CreateTripPayload): Promise<TripView> {
    actionLoading.value = true;
    actionError.value = null;
    try {
      const trip = await api.createTrip(payload);
      currentTrip.value = trip;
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
      const trip = await api.resumeTrip(tripId, payload);
      currentTrip.value = trip;
      void fetchTrips();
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
      const trip = await api.replanTrip(tripId, payload);
      currentTrip.value = trip;
      void fetchTrips();
      return trip;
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
    fetchTrips,
    fetchTrip,
    createTrip,
    resumeTrip,
    replanTrip,
    fetchPackage,
  };
});
