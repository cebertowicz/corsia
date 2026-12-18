/**
 * Frame evidence for the Host-access drawer-heads repair: the fixtures and openers for the six
 * frame sets the before/after proof is made of.
 *
 * Built the way script-approval-drawer.ts is built: the fixtures live here, GET
 * /api/host-access/leases is route-mocked to the shape the backend returns it in, nothing is
 * created server-side, and every screen is opened through the shared e2e support helpers.
 *
 * One deliberate difference: the frames themselves are captured by drawer-heads-frames.spec.ts
 * beside this file, not by the generic contact-sheet runner. scripts/contact-sheet pins the
 * viewport height at 900, shoots light and dark, and its captureWidths (breakpoints.mjs) has no
 * 320px boundary — it cannot produce the proof's 393x852 and 320x568 light-only sets. The
 * dedicated spec drives these same fixtures through scripts/e2e-local with the same
 * disposable-mock environment scripts/contact-sheet sets up, the way script-chat-fit.spec.ts
 * drives a contact-sheet module's seed.
 */
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { createSession, loginByUrl, openAppPastLanding } from '../support/corsia';

/** Fixed fixture clock, so created/updated stamps read the same in every run. */
const RAISED_AT = '2026-12-17T14:05:00.000Z';

/** A deadline some minutes out, so the active sets show a live countdown. */
const inMinutes = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

/**
 * A fill request exactly as the backend returns it. The field list mirrors the fillRequest
 * fixture the passing e2e lease-control spec mocks with; only the thread it belongs to varies.
 */
function fillRequest(
	threadId: string,
	over: { id: string; agent: string; site: string; username: string; fill_kind: 'login' | 'item'; item_label?: string },
) {
	return {
		id: over.id,
		kind: 'fill',
		state: 'awaiting_user',
		thread_id: threadId,
		root_thread_id: threadId,
		agent: over.agent,
		root_agent: over.agent,
		site: over.site,
		domain: over.site.split('.').slice(-2).join('.'),
		fill_kind: over.fill_kind,
		username: over.username,
		item_label: over.item_label ?? null,
		choice_unset: true,
		revision: 1,
		application_hash: `hash-${over.id}`,
		decision_capability: `decision-${over.id}`,
		max_duration_seconds: 1800,
		requested_duration_seconds: null,
		duration_seconds: null,
		standing: false,
		expires_at: null,
		created_at: RAISED_AT,
		updated_at: RAISED_AT,
	};
}

/** An active host-access lease as the backend returns it once approved: the fields the active drawer and the chip read. */
function activeLease(threadId: string) {
	return {
		id: 'lease-f31d77',
		kind: 'lease',
		state: 'active',
		thread_id: threadId,
		root_thread_id: threadId,
		root_thread_title: 'Facilities assistant',
		agent: 'Facilities assistant',
		root_agent: 'Facilities assistant',
		purpose: 'Restart the print server after the paper jam',
		requested_duration_seconds: 1800,
		reviewer: { display_name: 'Mira Chen', model: null },
		application_review_result: { approval_mode: 'user' },
		expires_at: inMinutes(20),
		revision: 5,
		// A real active lease always carries both: without them casReady() fails and the drawer draws
		// Revoke disabled, which no approved lease does.
		application_hash: 'hash-lease-f31d77',
		decision_capability: 'decision-lease-f31d77',
		created_at: RAISED_AT,
		updated_at: RAISED_AT,
	};
}

/**
 * The six frame sets. Every agent name, site and username is distinct across the sets — the
 * frames are read side by side, and a repeated name would read as one fixture reused. None
 * carries an e2e, mock, test or placeholder marker, and no stamped digits reach a screen.
 */
export const SETS = {
	fillLogin: {
		threadTitle: 'Billing questions',
		heading: 'Review a request to sign in with a saved login',
		kindLabel: 'Sign in with a saved login',
		build: (threadId: string) =>
			fillRequest(threadId, {
				id: 'fill-a41c92',
				agent: 'Billing follow-up',
				site: 'billing.northwind.com',
				username: 'sam.ortiz@northwind.com',
				fill_kind: 'login',
			}),
	},
	fillItem: {
		threadTitle: 'Weekly reporting',
		heading: 'Review a request to use a saved item',
		kindLabel: 'Use a saved item',
		build: (threadId: string) =>
			fillRequest(threadId, {
				id: 'fill-b73e28',
				agent: 'Weekly planner',
				site: 'hooks.northwind.com',
				username: '',
				fill_kind: 'item',
				item_label: 'Webhook signing secret',
			}),
	},
	activeLogin: {
		threadTitle: 'Monthly forecast',
		chipLabel: 'Saved login',
		dialogName: /Saved login/,
		heading: 'Sign in with a saved login',
		build: (threadId: string) => ({
			...fillRequest(threadId, {
				id: 'fill-c95d41',
				agent: 'Forecast reviewer',
				site: 'reports.northwind.com',
				username: 'dana.whitfield@northwind.com',
				fill_kind: 'login',
			}),
			state: 'active',
			duration_seconds: 900,
			expires_at: inMinutes(15),
			revision: 2,
		}),
	},
	activeLease: {
		threadTitle: 'Facilities requests',
		chipLabel: 'Host access',
		dialogName: /Host access/,
		heading: 'Temporary host access',
		build: activeLease,
	},
	fillLongName: {
		threadTitle: 'Supplier reconciliation',
		heading: 'Review a request to sign in with a saved login',
		kindLabel: 'Sign in with a saved login',
		longOwner: 'Quarterly supplier reconciliation and accounts payable follow-up for the regional cooperative',
		build: (threadId: string) =>
			fillRequest(threadId, {
				id: 'fill-d26a53',
				agent: 'Quarterly supplier reconciliation and accounts payable follow-up for the regional cooperative',
				site: 'accounts.northwind.com',
				username: 'accounts-payable@northwind.com',
				fill_kind: 'login',
			}),
	},
	activityFill: {
		threadTitle: 'Payroll check',
		queueTitle: 'On pay.northwind.com, sign in as priya.raman@northwind.com',
		site: 'pay.northwind.com',
		username: 'priya.raman@northwind.com',
		build: (threadId: string) =>
			fillRequest(threadId, {
				id: 'fill-e87b64',
				agent: 'Payroll follow-up',
				site: 'pay.northwind.com',
				username: 'priya.raman@northwind.com',
				fill_kind: 'login',
			}),
	},
} as const;

/** Which side of the repair a run captures: the repaired code, or the base it is compared against. */
export type Phase = 'after' | 'before';

/** What the chat openers need from a fixture set: any set carrying these fields fits. */
export interface ChatSet {
	threadTitle: string;
	/** The dialog's accessible name — the pending label, the same text on both sides of the repair. */
	heading: string;
	/** The kind label the drawer's head carries on both sides. */
	kindLabel: string;
	build(threadId: string): { id: string } & Record<string, unknown>;
}

/** What the active-drawer opener needs: the chip's and the dialog's accessible names beside the common fields. */
export interface ActiveSet {
	threadTitle: string;
	chipLabel: string;
	dialogName: RegExp;
	/** The drawer's heading — the kind label its head carries on both sides. */
	heading: string;
	build(threadId: string): { id: string } & Record<string, unknown>;
}

/** What the Activity opener needs: the queue row's title and the wording the pane must show. */
export interface ActivitySet {
	threadTitle: string;
	queueTitle: string;
	site: string;
	username: string;
	build(threadId: string): { id: string } & Record<string, unknown>;
}

/**
 * The leases route mock: GET /api/host-access/leases answered per root_thread_id, shaped as the
 * backend returns it. Nothing is created server-side. Same shape the passing e2e fill test mocks
 * with (host-access-lease-control.spec.ts).
 */
export async function mockLeases(page: Page, threadId: string, lease: Record<string, unknown>) {
	await page.route('**/api/host-access/leases**', async (route) => {
		const root = new URL(route.request().url()).searchParams.get('root_thread_id');
		await route.fulfill({
			status: 200,
			contentType: 'application/json',
			body: JSON.stringify({ leases: root === threadId ? [lease] : [] }),
		});
	});
}

/**
 * Opens a thread from the sidebar at phone width. A port of the selectThread helper the passing
 * e2e lease-control spec uses (host-access-lease-control.spec.ts:160): toggle the sidebar, pick
 * the row, wait for the composer, and wait for the sidebar to be closed again.
 */
export async function openThreadOnPhone(page: Page, title: string) {
	const mobile = (page.viewportSize()?.width ?? 0) <= 768;
	const composer = page.getByRole('textbox', { name: 'Message CORSIA' });
	if (mobile) {
		const sidebarToggle = page.getByRole('button', { name: 'Toggle sidebar' });
		await expect(sidebarToggle).toBeVisible();
		await sidebarToggle.click();
	}
	const row = page.locator('.thread-item').filter({ hasText: title });
	await expect(row).toBeVisible();
	await row.click();
	await expect(composer).toBeVisible();
	if (mobile) {
		const main = page.locator('main.main');
		await expect(main).not.toHaveClass(/\bopen\b/);
		await expect
			.poll(async () => {
				const box = await main.boundingBox();
				return box === null ? null : Math.round(box.x);
			})
			.toBe(0);
	}
}

/** Opens the chat fill-approval drawer: thread, route mock, sign-in, trigger click, dialog. */
export async function openChatFill(page: Page, request: APIRequestContext, set: ChatSet, phase: Phase, reusedThreadId?: string): Promise<Locator> {
	const threadId = reusedThreadId ?? (await createSession(request, set.threadTitle));
	await mockLeases(page, threadId, set.build(threadId));
	await loginByUrl(page, { waitForComposer: false });
	await openThreadOnPhone(page, set.threadTitle);
	const trigger = page.locator('.pending-request-trigger').first();
	await expect(trigger).toBeVisible();
	await trigger.click();
	// The dialog's accessible name is the pending label — the same text on both sides of the repair.
	const dialog = page.getByRole('dialog', { name: set.heading });
	await expect(dialog).toBeVisible();
	// Phase-aware head check. After: AdaptiveDrawer's own head carries the kind label, and the
	// sheet's old head is gone from the drawer. Before: the sheet's old head (.decision-head)
	// carries the kind label in its label row — its h2 carries the agent's name, not the kind.
	if (phase === 'after') {
		await expect(dialog.locator('.drawer-head h2')).toHaveText(set.kindLabel);
		await expect(dialog.locator('.decision-head')).toHaveCount(0);
	} else {
		await expect(dialog.locator('.decision-head .head-label')).toHaveText(set.kindLabel);
	}
	return dialog;
}

/** Opens an active drawer from its chip: thread, route mock, sign-in, chip click, dialog. */
export async function openActiveFromChip(page: Page, request: APIRequestContext, set: ActiveSet, phase: Phase, reusedThreadId?: string): Promise<Locator> {
	const threadId = reusedThreadId ?? (await createSession(request, set.threadTitle));
	await mockLeases(page, threadId, set.build(threadId));
	await loginByUrl(page, { waitForComposer: false });
	await openThreadOnPhone(page, set.threadTitle);
	const chip = page.getByRole('button', { name: set.chipLabel, exact: true });
	await expect(chip).toBeVisible();
	await chip.click();
	const dialog = page.getByRole('dialog', { name: set.dialogName });
	await expect(dialog).toBeVisible();
	// Phase-aware head check, as in the chat opener: after, AdaptiveDrawer's own head carries the
	// kind; before, the sheet's old head does — base opens this drawer headless, so there is no
	// .drawer-head at all on that side, and the old head's h2 carries the agent's name, not the kind.
	if (phase === 'after') {
		await expect(dialog.locator('.drawer-head h2')).toHaveText(set.heading);
		await expect(dialog.locator('.decision-head')).toHaveCount(0);
	} else {
		await expect(dialog.locator('.decision-head .head-label')).toHaveText(set.heading);
	}
	return dialog;
}

/**
 * Opens the Activity fill-approval pane: the attention queue is route-mocked with the one
 * approval item (shaped as the Contract returns it and as the ActivityApproval unit fixture
 * builds it), Activity is opened from the global navigation, and the row is clicked.
 */
export async function openActivityFill(page: Page, request: APIRequestContext, set: ActivitySet): Promise<Locator> {
	const threadId = await createSession(request, set.threadTitle);
	const detail = { ...set.build(threadId), revision: 4 };
	const raisedAt = new Date(Date.now() - 3_600_000).toISOString();
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({
			json: {
				items: [
					{
						key: `approval:fill:${detail.id}`,
						external_id: detail.id,
						renderer: 'approval',
						kind: 'approval',
						title: set.queueTitle,
						raised_at: raisedAt,
						source: {
							thread_id: threadId,
							thread_label: set.threadTitle,
							project_id: 'project-1',
							project_label: 'CORSIA',
							parent_reviewed: true,
						},
						// Mirrors activityFillApproval: a non-null `open` with no `path` reads as a document
						// target, which would take the pane down the document branch before the approval one.
						open: null,
						rank: null,
						detail,
					},
				],
				count: 1,
				notifications: { items: [], count: 0 },
			},
		});
	});
	await openAppPastLanding(page);
	if ((page.viewportSize()?.width ?? 0) <= 768) {
		await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	}
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const row = page.locator('[data-activity-row]').filter({ hasText: set.queueTitle });
	await expect(row).toBeVisible();
	await row.click();
	const pane = page.locator('.pane-col');
	await expect(pane).toBeVisible();
	await expect(pane).toContainText(set.site);
	await expect(pane).toContainText(set.username);
	return pane;
}

/**
 * The settle wait: fonts ready, then every finite animation or transition on the page finished
 * (the drawer's slide-in among them), then two frames. No fixed delay anywhere — it returns as
 * soon as the page stops moving. Same mechanism the contact-sheet runner settles with.
 */
export async function settlePage(page: Page) {
	await page.evaluate(() => document.fonts.ready);
	await page.evaluate(async () => {
		const running = () =>
			document
				.getAnimations()
				.filter((animation) => animation.playState === 'running' && animation.effect?.getComputedTiming().iterations !== Infinity);
		for (let left = running(); left.length; left = running()) {
			await Promise.all(left.map((animation) => animation.finished.catch(() => undefined)));
		}
		await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
	});
}

/**
 * The long agent's name wraps once the drawer is open, which changes the sheet's layout after
 * the slide-in finishes. Waits until the name's rendered height stops changing, so the shot is
 * taken of the wrapped, settled state rather than mid-reflow.
 */
export async function settleWrappedOwner(page: Page, selector: string) {
	let last = -1;
	for (let attempt = 0; attempt < 40; attempt++) {
		const height = await page.locator(selector).first().evaluate((element) => element.getBoundingClientRect().height);
		if (height > 0 && height === last) return;
		last = height;
		await new Promise<void>((resolve) => setTimeout(resolve, 100));
	}
	throw new Error('the owner name never settled');
}

/** Puts the sheet back at its top after the wrapped name has changed its height, so the head and the wrapped name are what the frame shows. */
export async function resplaceSheetTop(page: Page) {
	await page.evaluate(() => {
		const body = document.querySelector('.drawer-body');
		if (body instanceof HTMLElement) body.scrollTop = 0;
	});
}

/** No test residue on screen: the same check the contact-sheet runner makes before every shot. */
export async function expectNoResidue(page: Page) {
	await expect(page.locator('.version-overlay')).toHaveCount(0);
	await expect(page.getByText('Mock Test Model', { exact: true })).toHaveCount(0);
	await expect(page.locator('body')).not.toContainText(/\be2e\b|\d{13}/i);
}