import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '@/api/client';

function jsonResponse(payload: unknown): Response {
  return {
    ok: true,
    status: 200,
    json: async () => payload,
  } as Response;
}

describe('tools status API client', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('requests the cached status by default and refresh=true only when forced', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) =>
      jsonResponse({ registered: [], availability: {} }),
    );
    vi.stubGlobal('fetch', fetchMock);

    await api.getToolsStatus();
    await api.getToolsStatus(false);
    await api.getToolsStatus(true);

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(String(fetchMock.mock.calls[0][0])).toBe('/tools/status');
    expect(String(fetchMock.mock.calls[1][0])).toBe('/tools/status');
    expect(String(fetchMock.mock.calls[2][0])).toBe('/tools/status?refresh=true');
  });
});
