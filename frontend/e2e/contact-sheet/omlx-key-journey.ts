import { expect, type Page, type APIRequestContext } from '@playwright/test';
import { loginByUrl, openSettings } from '../support/corsia';
import { setDebugVersionOverlay } from '../support/heldComments';

// Settings > Providers with oMLX servers on other computers, and the gear's Advanced tab where their API key is changed.
// Every state shows the same five servers at once (one needing a key, one refused, one unreachable, one online, CORSIA's
// own oMLX); a state picks which row is in view or which gear is open. The server list is a route mock of
// `GET /api/settings/network-servers`, shaped as the backend returns it, so no oMLX is contacted and nothing is stored.
const REFUSAL = 'Couldn’t sign in with that API key. Check the key and try again.';
const LONG_NAME = 'Northwind regional supply cooperative research Mac Studio, second floor east wing';
const LONG_HOST = 'northwind-research-studio-02.east-wing.engineering.cooperative.example';

const providers = [
  { name: 'omlx', label: 'oMLX', type: 'network', has_key: false, masked_key: null, api_base: null, docs_url: null, models: [], enabled: true },
];
const server = (id: string, name: string, host: string, over: Record<string, unknown> = {}) => ({
  id, provider: 'omlx', instance_id: `${host}:5200`, instance_name: name, kind: 'managed', port: 5200,
  status: 'offline', source: 'manual', latency_ms: null, memory_total_mb: null, memory_used_mb: null, gpu_info: null,
  endpoints: [{ id: `${id}-e`, server_id: id, host, kind: 'lan', last_ok_at: null, last_latency_ms: null }],
  active_host: null, api_base: null, mgmt_base: null, has_key: false, masked_key: '', key_problem: null, corsia_omlx: false, ...over,
});
const fresh = (): Record<string, unknown>[] => [
  server('ns-needs', LONG_NAME, LONG_HOST, { key_problem: 'needed' }),
  server('ns-refused', 'Design team Mac mini', '192.168.1.31', { key_problem: 'refused', has_key: true, masked_key: '••••0001' }),
  server('ns-offline', 'Garage Mac', '192.168.1.44'),
  server('ns-online', 'Office Mac Studio', '192.168.1.20', { status: 'online', has_key: true, masked_key: '••••0002', active_host: '192.168.1.20' }),
  server('ns-own', 'This computer', '127.0.0.1', {
    status: 'online', has_key: true, port: 8210, instance_id: '127.0.0.1:8210', corsia_omlx: true, on_this_mac: true, active_host: '127.0.0.1',
    endpoints: [{ id: 'ns-own-e', server_id: 'ns-own', host: '127.0.0.1', kind: 'local', last_ok_at: null, last_latency_ms: 2 }],
  }),
];

interface State { target: string; gear?: boolean; typed?: string; save?: 'pending' | 'refused' | 'ok'; remove?: boolean }
const STATES: Record<string, State> = {
  'row-needs-key': { target: 'ns-needs' },
  'row-key-refused': { target: 'ns-refused' },
  'row-unreachable': { target: 'ns-offline' },
  'row-online': { target: 'ns-online' },
  'gear-no-key': { target: 'ns-needs', gear: true },
  'gear-key-saved': { target: 'ns-refused', gear: true },
  'gear-key-typed': { target: 'ns-needs', gear: true, typed: 'omlx-key-example-1234' },
  // Save pressed and its answer not yet back: the check against the server never finishes.
  'gear-saving': { target: 'ns-needs', gear: true, typed: 'omlx-key-example-1234', save: 'pending' },
  'gear-key-refused': { target: 'ns-needs', gear: true, typed: 'not-the-key-1234', save: 'refused' },
  'gear-saved': { target: 'ns-needs', gear: true, typed: 'omlx-key-example-1234', save: 'ok' },
  'gear-removed': { target: 'ns-refused', gear: true, remove: true },
  'gear-own-omlx': { target: 'ns-own', gear: true },
};

export const states = Object.keys(STATES);
// The first match in document order: the page's server rows, or (once a gear is open and the rows are unmarked) its body.
export const scrollAnchor = '[data-server-card], .modal-layer .body';

export async function seed(page: Page, api: APIRequestContext) {
  await setDebugVersionOverlay(api, false);
  async function open(target: Page, state: string = states[0]) {
    const { target: id, gear, typed, save, remove } = STATES[state];
    let servers = fresh();
    const change = (to: Record<string, unknown>) => { servers = servers.map((s) => (s.id === id ? { ...s, ...to } : s)); };
    // A fixture machine, so no real computer name or memory figure reaches a frame.
    await target.route('**/api/system/host-resources**', (route) => route.fulfill({ json: { device_name: 'Office Mac', total_gb: 32, free_gb: 16, models_used_gb: 8, other_used_gb: 8, safe_free_gb: 12, safe_reserve_gb: 4, by_provider: {} } }));
    await target.route('**/api/settings/providers**', (route) => route.fulfill({ json: { providers } }));
    await target.route('**/api/settings/network-servers**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === '/api/settings/network-servers' && request.method() === 'GET') return route.fulfill({ json: { servers } });
      if (request.method() === 'PUT') {
        if (save === 'pending') return new Promise<void>(() => {});
        if (save === 'refused') return route.fulfill({ status: 400, json: { detail: REFUSAL } });
        if (save === 'ok') change({ key_problem: null, has_key: true, masked_key: '••••1234', status: 'online', active_host: LONG_HOST });
        if (remove) change({ key_problem: 'needed', has_key: false, masked_key: '' });
        return route.fulfill({ json: { ok: true } });
      }
      // What oMLX reports for itself: a server that answers lists its flags; one that refuses or sleeps is unreachable.
      if (path.endsWith('/settings') && request.method() === 'GET') {
        const online = servers.find((s) => path.includes(String(s.id)))?.status === 'online';
        return online
          ? route.fulfill({ json: { settings: { host: '0.0.0.0', port: 5200, log_level: 'info', max_concurrent_requests: 8 } } })
          : route.fulfill({ status: 503, json: { detail: 'unreachable' } });
      }
      return route.fulfill({ json: { ok: true } });
    });
    await loginByUrl(target, { waitForComposer: false });
    await openSettings(target);
    await target.getByRole('button', { name: 'Providers' }).click();
    const card = target.locator(`[data-server-card="${id}"]`);
    await expect(card).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    if (!gear) return;
    await card.getByRole('button', { name: 'Settings' }).click();
    await target.getByRole('tab', { name: 'Advanced' }).or(target.getByRole('button', { name: 'Advanced' })).first().click();
    const field = target.locator('#omlx-server-key');
    if (typed) await field.fill(typed);
    if (save) await target.getByRole('button', { name: 'Save', exact: true }).click();
    if (remove) await target.getByRole('button', { name: 'Remove key' }).click();
    if (save === 'refused') await expect(target.getByText(REFUSAL)).toBeVisible();
    if (save === 'ok') await expect(target.getByText('API key saved.')).toBeVisible();
    if (remove) await expect(target.getByText('API key removed.')).toBeVisible();
    // With the gear open the screen is its body; unmark the rows behind it so the scroll anchor finds the gear.
    await target.evaluate(() => document.querySelectorAll('[data-server-card]').forEach((el) => el.removeAttribute('data-server-card')));
  }
  await open(page);
  return open;
}
