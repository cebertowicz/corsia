import { expect, type APIRequestContext, type Page, type TestInfo } from '@playwright/test';

function requireTestToken(): string {
	const value = process.env.CORSIA_E2E_TOKEN;
	if (!value) {
		throw new Error(
			'CORSIA_E2E_TOKEN is not set. Seed a disposable test account and export its API token before running e2e.',
		);
	}
	return value;
}

function requireTestSessionToken(): string {
	const value = process.env.CORSIA_E2E_SESSION_TOKEN;
	if (!value) {
		throw new Error(
			'CORSIA_E2E_SESSION_TOKEN is not set. Seed a disposable signed-in session before running e2e.',
		);
	}
	return value;
}

export const TEST_TOKEN = requireTestToken();

export const TEST_SESSION_TOKEN = requireTestSessionToken();

export async function openAppByUrl(page: Page, { timeout = 20_000 }: { timeout?: number } = {}) {
	await page.goto(`/?token=${TEST_SESSION_TOKEN}`);
	await expect(page.getByRole('button', { name: 'Toggle sidebar' })).toBeVisible({ timeout });
}

export async function loginByUrl(
	page: Page,
	{ waitForComposer = true }: { waitForComposer?: boolean } = {},
) {
	await openAppPastLanding(page);
	if (waitForComposer) {
		if ((page.viewportSize()?.width ?? 0) <= 768) {
			await page.getByRole('button', { name: 'Toggle sidebar' }).click();
		}
		await page.getByRole('button', { name: 'New chat' }).first().click();
		await expect(page.getByRole('textbox', { name: 'Message CORSIA' })).toBeVisible();
	}
}

/**
 * Runs one page load and waits out the first-run landing it can trigger. A fresh
 * workspace answers /api/corsia-agent with first_run_pending, and on every load the
 * app then opens the conductor thread, which closes the phone sidebar. Opening the
 * rail before that lands races it: the sidebar closes under the click and the
 * shell header covers the rail. The page's own /api/corsia-agent response is not read,
 * because a response from the page being left can match and its body is gone once
 * the navigation replaces it. Off the root the landing's composer is its proof. At
 * the root the composer is up before the landing, so a caller whose load lands
 * there passes `lands` and waits for the conductor's messages instead.
 */
export async function loadPastFirstRunLanding(page: Page, load: () => Promise<unknown>, { lands = false } = {}) {
	const conductor = await page.request.get(`/api/corsia-agent?token=${TEST_TOKEN}`);
	expect(conductor.ok(), 'the conductor state is readable').toBeTruthy();
	const state = await conductor.json();
	const firstRunPending = state.first_run_pending === true;
	const conductorId: unknown = state.target?.thread_id;
	if (firstRunPending && lands) expect(conductorId, 'the first-run conductor is named').toBeTruthy();
	const landed = firstRunPending && lands
		? page.waitForResponse((response) => new URL(response.url()).pathname === `/api/threads/${conductorId}/messages`)
		: null;
	await load();
	if (landed) await landed;
	else if (firstRunPending) await expect(page.getByRole('textbox', { name: 'Message CORSIA' })).toBeVisible();
}

/**
 * Opens the signed-in shell for a spec that then picks its own thread. The
 * conductor landing, and with it a composer at the root, exists only while the
 * workspace's first run is pending. Every spec file starts with it pending (see
 * `support/test.ts`), and a test of the file that hands the first run off ends it
 * for the tests after it, so a spec must not read the composer as its ready
 * signal: it waits for the landing when the product says one is coming, and the
 * shell is its proof otherwise.
 */
export async function openAppPastLanding(page: Page) {
	await loadPastFirstRunLanding(page, () => openAppByUrl(page));
}

/**
 * The sidebar's row for a thread. The Activity landing lists the same title in the main column, so a bare
 * getByText(title) matches both; a spec that means to open the thread scopes to the rail it opens it from.
 */
export function sidebarThread(page: Page, title: string) {
	return page.locator('aside.sidebar').getByText(title, { exact: true });
}

/**
 * Opens the phone drawer before a press on the sidebar. The phone shell keeps the sidebar under the chat
 * until the person taps the menu (HomeShell slides `.main` aside only when the drawer is open), so a spec
 * that presses a rail control as its first move must open the drawer the way `openSettings` does.
 */
export async function openSidebar(page: Page) {
	if ((page.viewportSize()?.width ?? 0) <= 768) {
		await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	}
}

export async function openSettings(page: Page) {
	const settingsButton = page.locator('button[title="Settings"]').first();
	if ((page.viewportSize()?.width ?? 0) <= 768) {
		await page.getByRole('button', { name: 'Toggle sidebar' }).click();
		await expect(settingsButton).toBeVisible();
	}
	await settingsButton.click();
	const providers = (page.viewportSize()?.width ?? 0) <= 768
		? page.locator('.settings-view .mobile-root [data-settings-section="providers"] button.face')
		: page.locator('.settings-view .desktop-nav [data-settings-section="providers"]');
	await expect(providers).toBeVisible();
}

/** Opens a Settings section through the navigation that is visible at this width. */
export async function openSettingsSection(page: Page, section: string) {
	if ((page.viewportSize()?.width ?? 0) <= 768) {
		const root = page.locator('.settings-view .mobile-root');
		if (!(await root.isVisible())) {
			await page.locator('.shell-header .h-back').click();
			await expect(root).toBeVisible();
		}
		await root.locator(`[data-settings-section]`).getByRole('button', { name: section, exact: true }).click();
		return;
	}
	await page.locator('.settings-view .desktop-nav').getByRole('button', { name: section, exact: true }).click();
}

export async function saveEvidenceScreenshot(
	page: Page,
	testInfo: TestInfo,
	name: string,
	options: { fullPage?: boolean } = {},
) {
	await page.screenshot({
		path: testInfo.outputPath(`${name}.png`),
		fullPage: options.fullPage ?? true,
		animations: 'disabled',
	});
}

// Every E2E-created thread declares its own model; the backend has no global
// default model to borrow.
export function e2eModel(): string {
	const model =
		process.env.CORSIA_E2E_MODEL ?? (process.env.CORSIA_E2E_MOCK === '1' ? 'mock/test-model' : undefined);
	if (!model) {
		throw new Error(
			'CORSIA_E2E_MODEL must be set: the test harness passes an explicit model on each created thread.',
		);
	}
	return model;
}

export async function createThread(request: APIRequestContext, title: string) {
	const response = await request.post(`/api/threads?token=${encodeURIComponent(TEST_TOKEN)}`, {
		data: { title, model: e2eModel() },
	});
	expect(response.ok()).toBeTruthy();
	const body = await response.json();
	expect(body.thread_id).toEqual(expect.any(String));
	return body.thread_id as string;
}

// The fixture thread the previous call in this worker kept, so the next call can retire exactly that one.
let previousFixtureThread: string | undefined;

/**
 * Keeps `keepId` as the only fixture thread this worker holds: it deletes the thread the previous call kept and
 * remembers this one. Nothing else is touched, so another worker's active thread survives. A remembered thread that
 * is already gone needs no delete — one worker runs the spec files in sequence and the next file resets the backend.
 */
export async function replacePreviousFixtureThread(request: APIRequestContext, keepId: string): Promise<void> {
	const previous = previousFixtureThread;
	previousFixtureThread = keepId;
	if (!previous) return;
	const listed = await (await request.get(`/api/threads?token=${encodeURIComponent(TEST_TOKEN)}`)).json();
	for (const thread of (listed.threads ?? []) as Array<{ id: string }>) {
		if (thread.id === previous) await expect.poll(async () => {
			// The backend refuses a delete with 409 while a turn still runs on the thread; retry until that turn ends.
			const response = await request.delete(`/api/threads/${thread.id}?token=${encodeURIComponent(TEST_TOKEN)}`);
			if (response.status() !== 409) expect(response.ok(), await response.text()).toBeTruthy();
			return response.status();
		}, { message: `delete prior fixture thread ${previous}`, timeout: 20_000 }).not.toBe(409);
	}
}


export function chatComposer(page: Page) {
	return page.getByRole('textbox', { name: 'Message CORSIA' });
}

export function sendButton(page: Page) {
	return page.locator('button.send-btn');
}

export async function sendChatMessage(page: Page, text: string) {
	const composer = chatComposer(page);
	await expect(composer).toBeVisible();
	await composer.click();
	await composer.fill(text);
	const isTouch = (page.viewportSize()?.width ?? 0) <= 768;
	if (isTouch) {
		await sendButton(page).click();
	} else {
		await page.keyboard.press('Enter');
	}
}

export async function waitForWsConnected(page: Page) {
	const isMockMode = !!process.env.CORSIA_E2E_MOCK;

	await expect(page.locator('.model-chip-name').first()).toBeVisible({ timeout: 20_000 });
	await waitForModelListLoaded(page);
}

/**
 * Waits for the composer's model chip to name a loaded model, i.e. the model list has loaded. Unlike
 * waitForWsConnected it does not require the chip to be visible: on a phone a restored document covers the chat.
 * This is not proof of a live session.
 */
export async function waitForModelListLoaded(page: Page) {
	await expect(page.locator('.model-chip-name').first()).toHaveText(/^(?!Select model$)\S.*$/, { timeout: 30_000 });
}

export interface ThreadSubscribeWatcher {
	waitForSubscribed(threadId: string, timeoutMs?: number): Promise<void>;
}

// The backend delivers a session's live events (e.g. injected test messages)
// only to sockets already registered in its per-session broadcast list, which
// happens when the server replies to the client's `subscribe_thread` frame
// with `thread_snapshot`. A test that injects a message right after clicking
// into a session races that handshake — the broadcast is best-effort with no
// replay, so a message sent before the reply lands is silently dropped.
//
// Must be called BEFORE page.goto(): the frame listener has to attach inside
// the 'websocket' event callback itself (synchronously, no await) because on
// a fast local/mock connection the whole connect→auth→subscribe→snapshot
// handshake can complete before a `page.waitForEvent('websocket')` promise
// round-trips back through CDP — by then the early frames are already gone.
export function watchThreadSubscriptions(page: Page): ThreadSubscribeWatcher {
	const subscribed = new Set<string>();
	const waiters: Array<{ threadId: string; resolve: () => void }> = [];

	page.on('websocket', (ws) => {
		ws.on('framereceived', (frame) => {
			let data: { type?: string; thread_id?: string };
			try {
				data = JSON.parse(String(frame.payload));
			} catch {
				return;
			}
			if (data.type !== 'thread_snapshot' || !data.thread_id) return;
			subscribed.add(data.thread_id);
			for (const waiter of waiters.filter((w) => w.threadId === data.thread_id)) {
				waiter.resolve();
			}
		});
	});

	return {
		waitForSubscribed(threadId: string, timeoutMs = 10_000): Promise<void> {
			if (subscribed.has(threadId)) return Promise.resolve();
			return new Promise<void>((resolve, reject) => {
				const entry = {
					threadId,
					resolve: () => {
						clearTimeout(timer);
						resolve();
					},
				};
				const timer = setTimeout(() => {
					waiters.splice(waiters.indexOf(entry), 1);
					reject(new Error(`Timed out waiting for thread_snapshot for thread ${threadId}`));
				}, timeoutMs);
				waiters.push(entry);
			});
		},
	};
}

export function captureFailedRequests(page: Page, predicate: (url: string) => boolean): string[] {
	const failed: string[] = [];
	page.on('requestfailed', (req) => {
		const url = req.url();
		// A GET the app cancels itself (supersedingRead cancels an in-flight message read when the thread
		// changes) is not a failure; an aborted mutation, or any other transport error, still is.
		const cancelledRead = req.method() === 'GET' && req.failure()?.errorText === 'net::ERR_ABORTED';
		if (predicate(url) && !cancelledRead) failed.push(url);
	});
	page.on('response', (resp) => {
		const url = resp.url();
		if (predicate(url) && resp.status() >= 400) {
			failed.push(`${url} [${resp.status()}]`);
		}
	});
	return failed;
}

export function lastUserMessage(page: Page) {
	return page.locator('.message.user').last();
}

export function lastAssistantMessage(page: Page) {
	return page.locator('.message.assistant').last();
}

export function userMessages(page: Page) {
	return page.locator('.message.user');
}

export function assistantMessages(page: Page) {
	return page.locator('.message.assistant');
}

export function captureConsoleErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on('console', (msg) => {
		if (msg.type() !== 'error') return;
		// The disposable test token is not a human user, so the lease list (`require_human_user` in
		// backend/api/host_access.py) answers 403 and HostAccessLeaseControl hides that failure; only the browser logs it.
		if (msg.text().includes('403 (Forbidden)') && msg.location().url.includes('/api/host-access/leases')) return;
		// A page reload cuts off the client-timing upload in flight, and the browser reports that as "Failed to fetch".
		// Only that whole message is set aside; it reads the same when the server can't be reached without a reload.
		if (/^\[client timing\] post_failed:network \(\w+\): Failed to fetch$/.test(msg.text())) return;
		errors.push(msg.text());
	});
	page.on('pageerror', (err) => {
		errors.push(`pageerror: ${err.message}`);
	});
	return errors;
}
