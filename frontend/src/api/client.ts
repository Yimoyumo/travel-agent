import type {
  CreateTripPayload,
  PackageView,
  ReplanPayload,
  ResumePayload,
  ToolsStatus,
  TripRun,
  TripSummary,
  TripView,
} from './types';

const API_BASE = ((import.meta.env.VITE_API_BASE as string | undefined) ?? '').replace(/\/$/, '');

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

async function parseError(response: Response): Promise<ApiError> {
  let message = `请求失败 (${response.status})`;
  let code: string | undefined;
  try {
    const body = (await response.json()) as {
      detail?: unknown;
      error?: unknown;
    };
    if (typeof body.detail === 'string' && body.detail.trim()) {
      message = body.detail;
    } else if (Array.isArray(body.detail)) {
      const parts = body.detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            return String((item as { msg: unknown }).msg);
          }
          return '';
        })
        .filter(Boolean);
      if (parts.length) message = parts.join('；');
    }
    if (typeof body.error === 'string') code = body.error;
  } catch {
    // Keep the generic status message when the response is not JSON.
  }
  return new ApiError(response.status, message, code);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    throw new ApiError(0, `无法连接后端服务，请确认 FastAPI 已启动（${detail}）`);
  }
  if (!response.ok) {
    throw await parseError(response);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export const api = {
  health(): Promise<{ status: string }> {
    return request('/health');
  },

  listTrips(): Promise<TripSummary[]> {
    return request('/trips');
  },

  createTrip(payload: CreateTripPayload, background = true): Promise<TripView> {
    const query = background ? '?background=true' : '';
    return request(`/trips${query}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  getTrip(tripId: string): Promise<TripView> {
    return request(`/trips/${encodeURIComponent(tripId)}`);
  },

  deleteTrip(tripId: string): Promise<void> {
    return request(`/trips/${encodeURIComponent(tripId)}`, { method: 'DELETE' });
  },

  resumeTrip(tripId: string, payload: ResumePayload, background = true): Promise<TripView> {
    const query = background ? '?background=true' : '';
    return request(`/trips/${encodeURIComponent(tripId)}/resume${query}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  replanTrip(tripId: string, payload: ReplanPayload, background = true): Promise<TripView> {
    const query = background ? '?background=true' : '';
    return request(`/trips/${encodeURIComponent(tripId)}/replan${query}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  listTripRuns(tripId: string): Promise<TripRun[]> {
    return request(`/trips/${encodeURIComponent(tripId)}/runs`);
  },

  getLatestTripRun(tripId: string): Promise<TripRun> {
    return request(`/trips/${encodeURIComponent(tripId)}/runs/latest`);
  },

  tripEventsUrl(tripId: string, afterSeq = 0): string {
    const base = `${API_BASE}/trips/${encodeURIComponent(tripId)}/events`;
    return afterSeq > 0 ? `${base}?after_seq=${afterSeq}` : base;
  },

  getPackage(tripId: string): Promise<PackageView> {
    return request(`/trips/${encodeURIComponent(tripId)}/package`);
  },

  getToolsStatus(refresh = false): Promise<ToolsStatus> {
    const query = refresh ? '?refresh=true' : '';
    return request(`/tools/status${query}`);
  },

  packageFileUrl(tripId: string, filename: string, download = false): string {
    const base = `${API_BASE}/trips/${encodeURIComponent(tripId)}/package/files/${encodeURIComponent(filename)}`;
    return download ? `${base}?download=1` : base;
  },
};
