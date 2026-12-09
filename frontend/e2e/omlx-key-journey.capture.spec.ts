/**
 * Frames for the oMLX key journey: every state of the journey map, at 1440 and 393, light and dark.
 * The real app on a disposable mock instance; the server list is served as fixture responses (no oMLX is contacted).
 * Capture only: CORSIA_CAPTURE_OMLX_KEY=1 CORSIA_CAPTURE_DIR=<dir> CORSIA_CAPTURE_TAG=before|after.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, type Page } from '@playwright/test';
import { test } from './support/test';
import { loginByUrl, openSettings } from './support/corsia';

const out = process.env.CORSIA_CAPTURE_DIR ?? 'test-results/omlx-key-journey';
const tag = process.env.CORSIA_CAPTURE_TAG ?? 'after';

const providers = [
	{ name: 'omlx', label: 'oMLX', type: 'network', has_key: false, masked_key: null, api_base: null, docs_url: null, models: [], enabled: true },
];
const remote = (over: Record<string, unknown> = {}) => ({
	id: 'ns-studio', provider: 'omlx', instance_id: '192.168.1.20:5200', instance_name: 'Studio', kind: 'managed', port: 5200,
	status: 'offline', source: 'manual', latency_ms: null, memory_total_mb: null, memory_used_mb: null, gpu_info: null,
	endpoints: [{ id: 'e1', server_id: 'ns-studio', host: '192.168.1.20', kind: 'lan', last_ok_at: null, last_latency_ms: null }],
	active_host: null, api_base: null, mgmt_base: null, has_key: false, masked_key: '', key_problem: null, corsia_omlx: false, ...over,
});
const own = () => remote({
	id: 'ns-own', instance_id: '127.0.0.1:8210', instance_name: 'This computer', port: 8210, status: 'online', has_key: true,
	endpoints: [{ id: 'e2', server_id: 'ns-own', host: '127.0.0.1', kind: 'local', last_ok_at: null, last_latency_ms: 2 }],
	active_host: '127.0.0.1', corsia_omlx: true, on_this_mac: true,
});

interface State { name: string; server: Record<string, unknown>; gear?: 'closed' | 'advanced'; typed?: string; error?: string; own?: boolean }
const states: State[] = [
	{ name: '01-row-needs-key', server: remote({ key_problem: 'needed' }) },
	{ name: '02-row-key-refused', server: remote({ key_problem: 'refused', has_key: true, masked_key: '••••0001' }) },
	{ name: '03-row-unreachable', server: remote() },
	{ name: '04-row-online', server: remote({ status: 'online', has_key: true, masked_key: '••••0001', active_host: '192.168.1.20' }) },
	{ name: '05-gear-no-key', server: remote({ key_problem: 'needed' }), gear: 'advanced' },
	{ name: '06-gear-key-saved', server: remote({ key_problem: 'refused', has_key: true, masked_key: '••••0001' }), gear: 'advanced' },
	{ name: '07-gear-key-typed', server: remote({ key_problem: 'needed' }), gear: 'advanced', typed: 'omlx-key-example-1234' },
	{ name: '08-gear-key-refused', server: remote({ key_problem: 'needed' }), gear: 'advanced', typed: 'not-the-key-1234', error: 'Couldn’t sign in with that API key. Check the key and try again.' },
	{ name: '09-gear-own-omlx', server: own(), gear: 'advanced', own: true },
];

async function shot(page: Page, name: string, width: string, theme: string) {
	await page.waitForTimeout(500);
	mkdirSync(out, { recursive: true });
	await page.screenshot({ path: join(out, `${tag}-${name}-${width}-${theme}.png`), animations: 'disabled' });
}

test.describe('oMLX key journey capture', () => {
	test.skip(process.env.CORSIA_CAPTURE_OMLX_KEY !== '1', 'Capture-only; enable explicitly when producing the frames.');
	test.setTimeout(240_000);

	for (const theme of ['light', 'dark'] as const) {
		for (const width of [1440, 393] as const) {
			test(`frames at ${width} ${theme}`, async ({ page }, info) => {
				test.skip(info.project.name === 'chromium-mobile', 'the frames set their own viewports on the desktop project');
				let servers: Record<string, unknown>[] = [];
				let refuse = '';
				// A fixture machine, so no real computer name or memory figure reaches a frame.
				await page.route('**/api/system/host-resources**', (route) => route.fulfill({ json: { device_name: 'Office Mac', total_gb: 32, free_gb: 16, models_used_gb: 8, other_used_gb: 8, safe_free_gb: 12, safe_reserve_gb: 4, by_provider: {} } }));
				await page.route('**/api/settings/providers**', (route) => route.fulfill({ json: { providers } }));
				await page.route('**/api/settings/network-servers**', async (route) => {
					const request = route.request();
					const path = new URL(request.url()).pathname;
					if (request.method() === 'PUT' && refuse) return route.fulfill({ status: 400, json: { detail: refuse } });
					if (path === '/api/settings/network-servers' && request.method() === 'GET') return route.fulfill({ json: { servers } });
					// What oMLX reports for itself: a server that answers lists its flags; one that refuses or sleeps is unreachable.
					if (path.endsWith('/settings') && request.method() === 'GET') {
						return (servers[0]?.status === 'online')
							? route.fulfill({ json: { settings: { host: '0.0.0.0', port: servers[0].port, log_level: 'info', max_concurrent_requests: 8 } } })
							: route.fulfill({ status: 503, json: { detail: 'unreachable' } });
					}
					return route.fulfill({ json: { ok: true } });
				});
				await page.emulateMedia({ colorScheme: theme });
				await loginByUrl(page, { waitForComposer: false });
				await page.addStyleTag({ content: '.version-overlay { display: none !important; }' });
				await page.setViewportSize({ width, height: width === 1440 ? 1000 : 852 });
				for (const state of states) {
					servers = [state.server];
					refuse = state.error ?? '';
					await page.reload();
					await page.addStyleTag({ content: '.version-overlay { display: none !important; }' });
					await openSettings(page);
					await page.getByRole('button', { name: 'Providers' }).click();
					const card = page.locator(`[data-server-card="${state.server.id}"]`);
					await expect(card).toBeVisible();
					await card.scrollIntoViewIfNeeded();
					if (state.gear) {
						await card.getByRole('button', { name: 'Settings' }).click();
						await page.getByRole('tab', { name: 'Advanced' }).or(page.getByRole('button', { name: 'Advanced' })).first().click();
						// The shipped app before this change has no key field to type into: its frame shows the tab as it is.
						const field = page.locator('#omlx-server-key');
						if (state.typed && await field.count()) {
							await field.fill(state.typed);
							if (state.error) {
								await page.getByRole('button', { name: 'Save', exact: true }).click();
								await expect(page.getByText(state.error)).toBeVisible();
							}
						}
					}
					await shot(page, state.name, String(width), theme);
				}
			});
		}
	}
});
