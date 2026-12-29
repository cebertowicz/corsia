import type { Page } from '@playwright/test';

// Fixtures for the Add model window and the places that open it, served as route mocks shaped as the backend answers,
// so no oMLX is contacted and nothing is downloaded.
const SHOTS = process.env.ADD_LOCAL_MODEL_SHOTS_DIR;
export const server = {
	id: 'omlx-local', provider: 'omlx', instance_id: 'this-mac', machine_id: 'this-mac',
	instance_name: 'This Mac', kind: 'managed', port: 11434, status: 'online', source: 'manual',
	latency_ms: 1, memory_total_mb: 65536, memory_used_mb: 0, gpu_info: null,
	endpoints: [{ id: 'omlx-local-endpoint', server_id: 'omlx-local', host: '127.0.0.1', kind: 'local', last_ok_at: null, last_latency_ms: 1 }],
	active_host: '127.0.0.1', api_base: null, mgmt_base: null, corsia_omlx: true,
};
export const provider = {
	name: 'omlx', label: 'oMLX', type: 'network', has_key: false, masked_key: null,
	api_base: null, docs_url: null, models: [], enabled: true,
};
export const recommendations = {
	state: 'ready',
	memory_gb: 64,
	disk_free_gb: 20,
	recommended_repository: 'google/gemma-4-31b-it',
	models: [
		{ name: 'Gemma 4 31B IT', repository: 'google/gemma-4-31b-it', download_size_bytes: 20 * 1000 ** 3, download_size_gb: 20, context_window: 262144, quantization_bits: 4, relative_speed: 0.85, smarts_level: 4, tokens_per_second: 24, resident_bytes: 22 * 1024 ** 3, disk: { state: 'ready' } },
		{ name: 'Qwen3.8-Flash-Next', repository: 'qwen/qwen3.8-flash-next', download_size_bytes: 16 * 1000 ** 3, download_size_gb: 16, context_window: 262144, quantization_bits: 4, relative_speed: 1.0, smarts_level: 3, tokens_per_second: 60, resident_bytes: 18 * 1024 ** 3, disk: { state: 'ready' } },
		{ name: 'Qwen3.8-14B', repository: 'qwen/qwen3.8-14b', download_size_bytes: 18 * 1000 ** 3, download_size_gb: 18, context_window: 262144, quantization_bits: 4, relative_speed: 1.44, smarts_level: 2, tokens_per_second: 90, resident_bytes: 12 * 1024 ** 3, disk: { state: 'ready' } },
	],
};
export const studioPickerModel = {
	id: 'omlx@studio/studio-model', selector: 'omlx@studio/studio-model', litellm_model: 'omlx@studio/studio-model',
	name: 'Studio model', display_name: 'Studio model', connection: 'omlx', provider: 'omlx', backend: 'network',
	server_name: 'Studio', status: 'ready', available: true, desc: '', size: '', speed: '', capabilities: {},
};

export async function fixtureOwnershipState(
	page: Page,
	servers: typeof server[],
	source: Record<string, unknown>,
	catalog: Record<string, unknown>[],
	recommendationFailure = false,
	modelsByServer: Record<string, { loaded: object[]; available: object[] }> = {},
) {
	await page.route('**/api/settings/providers?**', async (route) => route.fulfill({ json: { providers: [provider] } }));
	await page.route('**/api/settings/network-servers?**', async (route) => route.fulfill({ json: { servers } }));
	await page.route('**/api/settings/network-servers/*/models?**', async (route) => {
		const serverForRequest = servers.find((candidate) => route.request().url().includes(`/network-servers/${candidate.id}/models`));
		await route.fulfill({ json: modelsByServer[serverForRequest?.id ?? ''] ?? { loaded: [], available: [] } });
	});
	await page.route('**/api/settings/network-servers/*/jobs/active?**', async (route) => route.fulfill({ json: { jobs: [] } }));
	await page.route('**/api/system/host-resources?**', async (route) => route.fulfill({ json: {
		device_name: 'This Mac', total_gb: 64, free_gb: 34, models_used_gb: 0, other_used_gb: 0, safe_free_gb: 8, safe_reserve_gb: 8, by_provider: {},
	} }));
	await page.route('**/api/providers/sources', async (route) => route.fulfill({ json: { sources: [source] } }));
	await page.route('**/api/providers/local/recommendations**', async (route) => route.fulfill(
		recommendationFailure
			? { status: 503, json: { detail: "Couldn’t check which models fit this computer." } }
			: { json: recommendations },
	));
	await page.route('**/api/providers/local/downloads**', async (route) => route.fulfill({ json: [] }));
	await page.route('**/api/models**', async (route) => route.request().method() === 'GET'
		? route.fulfill({ json: { models: catalog, active_local_threads: 0 } }) : route.continue());
	await page.route('**/api/vendor-accounts**', async (route) => route.fulfill({ json: { accounts: [] } }));
}

export async function capture(page: Page, name: string) {
	if (!SHOTS) return;
	await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true, animations: 'disabled', scale: 'css' });
}
