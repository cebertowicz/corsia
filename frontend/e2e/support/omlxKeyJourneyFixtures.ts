import type { Page } from '@playwright/test';

// Fixtures for the oMLX key journey (Settings > Providers): servers on other computers, served as route mocks of
// `GET /api/settings/network-servers` shaped as the backend returns them, so no oMLX is contacted and nothing is stored.
// Shared by the contact-sheet scenario and the recording, so a frame and a recording show the same servers.
export const REFUSAL = 'Couldn’t sign in with that API key. Check the key and try again.';
export const REFUSED_KEY = 'not-the-key-1234';
export const LONG_NAME = 'Northwind regional supply cooperative research Mac Studio, second floor east wing';
export const LONG_HOST = 'northwind-research-studio-02.east-wing.engineering.cooperative.example';

const providers = [
  { name: 'omlx', label: 'oMLX', type: 'network', has_key: false, masked_key: null, api_base: null, docs_url: null, models: [], enabled: true },
];

const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

const server = (id: string, name: string, host: string, over: Record<string, unknown> = {}) => ({
  id, provider: 'omlx', instance_id: `${host}:5200`, instance_name: name, kind: 'managed', port: 5200,
  status: 'offline', source: 'manual', latency_ms: null, memory_total_mb: null, memory_used_mb: null, gpu_info: null,
  endpoints: [{ id: `${id}-e`, server_id: id, host, kind: 'lan', last_ok_at: null, last_latency_ms: null }],
  active_host: null, api_base: null, mgmt_base: null, has_key: false, masked_key: '', key_problem: null, corsia_omlx: false,
  last_seen_at: ago(2), ...over,
});

/** Every state lists these servers. A server that answered (online, needs a key, refused) was seen minutes ago; only the unreachable one is old. */
export const freshServers = (): Record<string, unknown>[] => [
  server('ns-needs', LONG_NAME, LONG_HOST, { key_problem: 'needed', last_seen_at: ago(1) }),
  server('ns-needs-short', 'Studio Mac', '192.168.1.27', { key_problem: 'needed', last_seen_at: ago(1) }),
  server('ns-refused', 'Design team Mac mini', '192.168.1.31', { key_problem: 'refused', has_key: true, masked_key: '••••0001', last_seen_at: ago(4) }),
  server('ns-offline', 'Garage Mac', '192.168.1.44', { last_seen_at: ago(3 * 24 * 60) }),
  server('ns-online', 'Office Mac Studio', '192.168.1.20', { status: 'online', has_key: true, masked_key: '••••0002', active_host: '192.168.1.20', last_seen_at: ago(1) }),
  server('ns-own', 'This computer', '127.0.0.1', {
    status: 'online', has_key: true, port: 8210, instance_id: '127.0.0.1:8210', corsia_omlx: true, on_this_mac: true, active_host: '127.0.0.1', last_seen_at: ago(0),
    endpoints: [{ id: 'ns-own-e', server_id: 'ns-own', host: '127.0.0.1', kind: 'local', last_ok_at: null, last_latency_ms: 2 }],
  }),
];

export interface MockOptions {
  /** How long a key change takes to answer. `Infinity`: it never answers (the pending state stays on screen). */
  putDelayMs?: number;
}

/** Serves the Providers page's servers. A key change answers as the backend does: a refused key is a 400 with the add form's line and changes nothing. */
export async function mockServers(page: Page, options: MockOptions = {}) {
  let servers = freshServers();
  const change = (id: string, to: Record<string, unknown>) => { servers = servers.map((s) => (s.id === id ? { ...s, ...to } : s)); };
  // A fixture machine, so no real computer name or memory figure reaches a frame.
  await page.route('**/api/system/host-resources**', (route) => route.fulfill({ json: { device_name: 'Office Mac', total_gb: 32, free_gb: 16, models_used_gb: 8, other_used_gb: 8, safe_free_gb: 12, safe_reserve_gb: 4, by_provider: {} } }));
  await page.route('**/api/settings/providers**', (route) => route.fulfill({ json: { providers } }));
  await page.route('**/api/settings/network-servers**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/settings/network-servers' && request.method() === 'GET') return route.fulfill({ json: { servers } });
    if (request.method() === 'PUT') {
      const id = path.split('/').pop() ?? '';
      const body = request.postDataJSON() as Record<string, unknown>;
      const delay = options.putDelayMs ?? 0;
      if (delay === Infinity) return new Promise<void>(() => {});
      if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
      if (body.clear_key) {
        change(id, { key_problem: 'needed', has_key: false, masked_key: '', status: 'offline' });
        return route.fulfill({ json: { ok: true, status: 'offline' } });
      }
      if (body['api_key'] === REFUSED_KEY) return route.fulfill({ status: 400, json: { detail: REFUSAL } });
      change(id, { key_problem: null, has_key: true, masked_key: '••••1234', status: 'online', active_host: '192.168.1.20', last_seen_at: ago(0) });
      return route.fulfill({ json: { ok: true, status: 'online' } });
    }
    // What oMLX reports for itself: a server that answers lists its flags; one that refuses or sleeps is unreachable.
    if (path.endsWith('/settings') && request.method() === 'GET') {
      const online = servers.find((s) => path.includes(`/${String(s.id)}/`))?.status === 'online';
      return online
        ? route.fulfill({ json: { settings: { host: '0.0.0.0', port: 5200, log_level: 'info', max_concurrent_requests: 8 } } })
        : route.fulfill({ status: 503, json: { detail: 'unreachable' } });
    }
    return route.fulfill({ json: { ok: true } });
  });
}
