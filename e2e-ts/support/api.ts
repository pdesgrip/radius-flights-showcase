import type { APIRequestContext, APIResponse } from '@playwright/test';

/** The search request body as the page sends it (the fields these tests use). */
export interface SearchBody {
  lat: number;
  lon: number;
  destination: string;
  departure_date: string;
  return_date?: string;
  radius_minutes?: number;
  adults?: number;
}

/** Amsterdam, as the demo's "Try Amsterdam" button picks it. */
export const AMSTERDAM = { lat: 52.3676, lon: 4.9041 } as const;

/** A thin wrapper over the app's API for Playwright's request context. */
export class DemoApi {
  constructor(private readonly request: APIRequestContext) {}

  health(): Promise<APIResponse> {
    return this.request.get('/healthz');
  }

  openapi(): Promise<APIResponse> {
    return this.request.get('/openapi.json');
  }

  search(body: SearchBody): Promise<APIResponse> {
    return this.request.post('/api/search', { data: body });
  }
}
