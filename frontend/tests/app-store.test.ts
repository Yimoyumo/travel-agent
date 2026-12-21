import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolsStatus } from '@/api/types';
import { useAppStore } from '@/stores/app';

const mocks = vi.hoisted(() => ({ getToolsStatus: vi.fn() }));

vi.mock('@/api/client', () => ({
  api: { getToolsStatus: mocks.getToolsStatus },
}));

function status(servers?: ToolsStatus['servers']): ToolsStatus {
  return {
    registered: ['search-pois'],
    availability: { poi: { available: true, servers: ['amap'] } },
    ...(servers ? { servers } : {}),
  };
}

describe('app store tools status', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    mocks.getToolsStatus.mockReset();
  });

  it('uses the cached fetch by default and forwards force refresh', async () => {
    const store = useAppStore();
    mocks.getToolsStatus.mockResolvedValue(status());

    await store.fetchToolsStatus();
    expect(mocks.getToolsStatus).toHaveBeenLastCalledWith(false);
    expect(store.toolsStatus?.registered).toEqual(['search-pois']);
    expect(store.toolsLoading).toBe(false);
    expect(store.toolsError).toBeNull();

    await store.fetchToolsStatus(true);
    expect(mocks.getToolsStatus).toHaveBeenLastCalledWith(true);
  });

  it('clears the previous error after a successful refresh', async () => {
    const store = useAppStore();
    mocks.getToolsStatus.mockRejectedValueOnce(new Error('无法连接后端'));
    await store.fetchToolsStatus();

    expect(store.toolsError).toBe('无法连接后端');
    expect(store.toolsLoading).toBe(false);

    mocks.getToolsStatus.mockResolvedValueOnce(status());
    await store.fetchToolsStatus(true);

    expect(store.toolsError).toBeNull();
    expect(store.toolsStatus?.registered).toEqual(['search-pois']);
  });

  it('ignores concurrent fetches while one is already loading', async () => {
    const store = useAppStore();
    let resolveStatus: (value: ToolsStatus) => void = () => undefined;
    mocks.getToolsStatus.mockImplementation(
      () =>
        new Promise<ToolsStatus>((resolve) => {
          resolveStatus = resolve;
        }),
    );

    const first = store.fetchToolsStatus(true);
    const second = store.fetchToolsStatus(false);
    expect(mocks.getToolsStatus).toHaveBeenCalledTimes(1);
    expect(store.toolsLoading).toBe(true);

    resolveStatus(status());
    await Promise.all([first, second]);
    expect(store.toolsLoading).toBe(false);
    expect(store.toolsStatus?.registered).toEqual(['search-pois']);
  });
});
