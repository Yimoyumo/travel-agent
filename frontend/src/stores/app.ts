import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { api } from '@/api/client';
import type { ToolsStatus } from '@/api/types';

export const useAppStore = defineStore('app', () => {
  const toolsStatus = ref<ToolsStatus | null>(null);
  const toolsLoading = ref(false);
  const toolsError = ref<string | null>(null);

  const availabilityList = computed(() =>
    Object.entries(toolsStatus.value?.availability ?? {}).map(([capability, info]) => ({
      capability,
      ...info,
    })),
  );

  const availableCount = computed(
    () => availabilityList.value.filter((item) => item.available).length,
  );
  const totalCount = computed(() => availabilityList.value.length);

  async function fetchToolsStatus(force = false): Promise<void> {
    if (toolsLoading.value) return;
    toolsLoading.value = true;
    toolsError.value = null;
    try {
      toolsStatus.value = await api.getToolsStatus(force);
      toolsError.value = null;
    } catch (error) {
      toolsError.value = error instanceof Error ? error.message : String(error);
    } finally {
      toolsLoading.value = false;
    }
  }

  return {
    toolsStatus,
    toolsLoading,
    toolsError,
    availabilityList,
    availableCount,
    totalCount,
    fetchToolsStatus,
  };
});
