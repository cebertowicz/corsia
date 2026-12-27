import fs from 'node:fs';
import path from 'node:path';

import { expect, type APIRequestContext, type Page, type WebSocketRoute } from '@playwright/test';

import { createThread, openAppPastLanding, TEST_TOKEN } from '../support/corsia';

/**
 * A lane whose plan widget raises a decision, through every state that screen takes: the row and the count, a count
 * that belongs to the lane's own child, the decision open as a tab beside the chat, that tab crowded by documents the
 * lane already had open, the answer in flight, the receipt after it, the press when the decision is gone by the time it
 * is read, and the tab that comes back after its decision closed behind it.
 *
 * The plan read and the attention queue are route mocks of the shape the pane reads, because a disposable mock
 * instance holds no raised decision; the leaf opens on the row the pane's press read. Every press is a real click on the control a person presses.
 */
const LANE = 'Meetup lane';
/** Another chat the person goes to and comes back from. */
const OTHER_LANE = 'Catering lane';
const TITLE = 'Which venue for the spring meetup?';
const LONG_TITLE =
	'Which venue should the spring meetup use when the community room is double-booked the same weekend as the volunteer work day?';
const EXTERNAL_ID = 'decision-venue';
const RAISED = '2026-12-17T18:00:00Z';

type Decision = {
	id: string;
	title: string;
	source: { thread_id: string; thread_label: string; project_id: null; project_label: null; parent_reviewed: boolean };
	options: Array<{ id: string; label: string; detail: string }>;
};

/** The decision the lane is waiting on, in the shape both the pane's row and the leaf's detail read. */
function decision(threadId: string, over: Partial<Decision> = {}) {
	const base: Decision = {
		id: EXTERNAL_ID,
		title: TITLE,
		options: [
			{ id: 'A', label: 'Community library', detail: 'Free, seats thirty, closes at eight.' },
			{ id: 'B', label: 'Riverside hall', detail: 'Cheap, seats sixty, open until ten.' },
			{ id: 'C', label: 'Cafe on Fifth', detail: 'Walkable, seats twenty, no projector.' },
		],
	};
	const chosen = { ...base, ...over };
	const source = {
		thread_id: threadId,
		thread_label: LANE,
		project_id: null,
		project_label: null,
		parent_reviewed: false,
	};
	return {
		id: chosen.id,
		plan_id: `plan-${threadId}`,
		node_id: 'node-venue',
		source_node_id: 'node-source',
		thread_id: threadId,
		title: chosen.title,
		context: 'The spring meetup needs a room before the invitations go out.',
		tradeoff: '',
		pick: 'one',
		recommendation: 'B',
		rationale: 'It is the only room open the week we want.',
		other_enabled: true,
		options: chosen.options,
		order_key: 0,
		revision: 3,
		raised_at: RAISED,
		source,
	};
}

/** A decision this lane's own child raised: counted by this plan, held by another lane. */
function childDecision(threadId: string) {
	const raised = decision(threadId);
	return {
		...raised,
		thread_id: 'child-worker',
		source: { ...raised.source, thread_id: 'child-worker', thread_label: 'Room finder' },
	};
}

/** The pane's view of the queue: what this lane is waiting on, and nothing once it is answered. */
function paneQueue(item: Decision, gone: () => boolean) {
	const items = gone()
		? []
		: [{ external_id: item.id, renderer: 'decision', detail: item }];
	return { current: items[0] ?? null, count: items.length, items };
}

/** The conductor's real plan envelope, re-pointed at this lane, holding one open task. */
async function planFor(request: APIRequestContext, threadId: string, childThreadId: string | null) {
	const conductor = await (await request.get(`/api/corsia-agent?token=${TEST_TOKEN}`)).json();
	const res = await request.get(`/api/plans/operator/threads/${conductor.target.thread_id}`, {
		headers: { Authorization: `Bearer ${TEST_TOKEN}` },
	});
	expect(res.ok(), 'the conductor’s own plan is the template').toBeTruthy();
	const envelope = await res.json();
	const entry = envelope.plans[0];
	entry.plan = { ...entry.plan, id: `plan-${threadId}`, owner_id: threadId };
	entry.owner = { label: LANE, project_id: null, thread_id: threadId };
	entry.nodes = [
		{
			...entry.nodes[0],
			id: 'node-source',
			title: 'Book the room',
			child: childThreadId
				? {
						available: true,
						plan_id: `plan-${childThreadId}`,
						thread_id: childThreadId,
						progress: { ...entry.progress, done: 0, total: 1, open: 1, open_above: 1 },
					}
				: null,
		},
	];
	entry.current_node_ids = ['node-source'];
	entry.next_node_ids = [];
	entry.root_count = 1;
	entry.progress = { ...entry.progress, done: 0, total: 1, open: 1, open_above: 1 };
	entry.attention = { awaiting_count: 1 };
	envelope.target = { kind: 'thread', id: threadId, label: LANE };
	return envelope;
}

/**
 * The app's live socket, passed through, and a way to send what the server sends once a plan has changed. A mock instance
 * holds no decision, so nothing on it ever sends that. This replaces the sheet's own route for the page, so it gives the
 * greeting the same name that one does.
 */
async function planChanges(target: Page, threadId: string): Promise<() => void> {
	let socket: WebSocketRoute | null = null;
	await target.routeWebSocket('**/ws', (client) => {
		socket = client;
		const server = client.connectToServer();
		server.onMessage((message) => {
			if (typeof message !== 'string') return client.send(message);
			const payload = JSON.parse(message);
			if (payload.type === 'auth_ok' && payload.user) payload.user.name = 'Jordan';
			client.send(JSON.stringify(payload));
		});
	});
	return () => {
		if (!socket) throw new Error('The app’s socket was not captured');
		socket.send(
			JSON.stringify({
				type: 'plans_changed',
				contract_version: 2,
				plans: [
					{
						plan_id: `plan-${threadId}`,
						revision: 2,
						owner: { kind: 'thread', id: threadId },
						scope: { workspace_id: null, project_id: null },
					},
				],
			}),
		);
	};
}

type DocumentTab = { instanceId: string; artifactId: string; path: string; title: string };

/** Two documents already open in the lane, so the tab strip is crowded before the decision joins it. */
let documents: DocumentTab[] = [];

async function seedDocuments(request: APIRequestContext, threadId: string) {
	if (documents.length) return documents;
	const roots = (await (await request.get('/api/files/tree', { params: { token: TEST_TOKEN } })).json())
		.roots as Array<{ kind: string; path: string }>;
	const workspace = roots.find((root) => root.kind === 'workspace')?.path;
	if (!workspace) throw new Error('Disposable workspace was not returned by the mock backend');
	const directory = path.join(workspace, `contact-sheet-${threadId}`);
	fs.mkdirSync(directory, { recursive: true });
	documents = [
		['agenda', '# Agenda\n\nRoom, catering, and who brings the sign-in sheets.\n'],
		['budget', '# Budget\n\nRoom hire, printing, and a deposit for the hall.\n'],
	].map(([name, body]) => {
		const file = path.join(directory, `${name}.md`);
		fs.writeFileSync(file, body);
		return { name, file };
	});
	const tabs: DocumentTab[] = [];
	for (const { name, file } of documents) {
		const registered = await request.post('/api/files/register', {
			params: { token: TEST_TOKEN },
			data: { path: file, thread_id: threadId },
			// A file API that never answers would hold the whole sheet, so this call carries its own limit.
			timeout: 20_000,
		});
		expect(registered.ok(), await registered.text()).toBeTruthy();
		tabs.push({
			instanceId: `doc-${name}`,
			artifactId: (await registered.json()).artifact.id as string,
			path: file,
			title: `${name}.md`,
		});
	}
	documents = tabs;
	return tabs;
}

// Shot in this order because the harness stops at the first failure: the crowded strip, which seeds documents of its
// own, comes last so the others land even if it does not.
export const states = ['lane-row', 'count-only-child', 'tab-open', 'pending', 'answered', 'unavailable', 'closed-behind-tab', 'tab-open-long'];
// The lane's own surface: the chat the decision opens beside, in every state.
// The lane's own transcript: the one scroller every state has, whether the plan pane, the decision's tab or the
// phone's plan sheet is what the screen shows.
export const scrollAnchor = '.messages';

let threadId: string | null = null;
// The chat the closed-behind-tab state visits and leaves, made once like the lane so the sidebar lists it once.
let otherLaneId: string | null = null;

export async function seed(page: Page, request: APIRequestContext) {
	async function open(target: Page, state: string = states[0]) {
		// The config sets no limit on a press, so one on something that never shows would hang until the whole test ends.
		target.setDefaultTimeout(30_000);
		threadId ??= await createThread(request, LANE);
		const lane = threadId;
		const long = state === 'tab-open-long';
		// The decision this state holds: the lane's own, a child's, or one that is gone by the time it is read.
		let gone = false;
		// The crowded strip's decision carries the long title, the one its row and heading are found by.
		const counted =
			state === 'count-only-child' ? childDecision(lane) : decision(lane, long ? { title: LONG_TITLE } : {});
		const awaiting = state === 'lane-row' ? 2 : 1;

		if (long) {
			const tabs = await seedDocuments(request, lane);
			await target.addInitScript(
				({ thread, open }) => {
					localStorage.setItem(
						'corsia:artifactWorkspace:v1',
						JSON.stringify({
							threads: {
								[thread]: { tabs: open, activeTabId: open[open.length - 1].instanceId, visible: true, activeSurface: 'artifact' },
							},
							splitWidth: null,
						}),
					);
				},
				{ thread: lane, open: tabs },
			);
		}

		const envelope = await planFor(request, lane, state === 'count-only-child' ? 'child-worker' : null);
		envelope.attention = { awaiting_count: awaiting };
		await target.route(new RegExp(`/api/plans/operator/threads/${lane}(\\?.*)?$`), (route) =>
			route.fulfill({ json: envelope }),
		);
		await target.route('**/api/attention/queue**', (route) => route.fulfill({ json: paneQueue(counted, () => gone) }));
		const sendPlanChange = await planChanges(target, lane);
		/** The decision is answered: the plan counts it no more, and the server says the plan changed. */
		function settleDecision() {
			gone = true;
			envelope.attention = { awaiting_count: 0 };
			sendPlanChange();
		}

		await openAppPastLanding(target);
		const narrow = (target.viewportSize()?.width ?? 0) <= 768;
		if (narrow) await target.getByRole('button', { name: 'Toggle sidebar' }).click();
		await target
			.locator('aside.sidebar')
			.getByText(LANE, { exact: true })
			.first()
			.click({ timeout: 10_000 });
		const composer = target.getByRole('textbox', { name: 'Message CORSIA' });
		// The lane is open: its chat, or below 1280 px one of its documents in the chat's place, one press from it.
		await expect(composer.or(target.getByRole('button', { name: 'Chat', exact: true })).first()).toBeVisible({ timeout: 20_000 });
		// The lane's restored document lands a moment after its chat, and on a phone it covers the plan button.
		if (long) await expect(target.getByText('Room hire, printing, and a deposit for the hall.')).toBeVisible({ timeout: 20_000 });

		const row = target.locator('.decision-row').filter({ hasText: long ? LONG_TITLE.slice(0, 24) : TITLE });
		const count = target.locator('.decision-indicator');
		const press = row;
		// How a person reaches what this state is about where they are: the lane's plan is a phone's sheet, a docked
		// pane on a wide screen, and the panel's own toggle between the two. Nothing else puts it on screen.
		async function reveal(subject: { isVisible(): Promise<boolean> }) {
			if (await subject.isVisible()) return;
			// A phone showing one of the lane's documents full screen goes back to the chat first, as a person does.
			const back = target.getByRole('button', { name: 'Chat', exact: true });
			if (long && (await back.isVisible())) await back.click();
			if (await subject.isVisible()) return;
			if (narrow) {
				// A phone's plan button appears once the plan has loaded, so this waits for it.
				await target.getByRole('button', { name: /^Open plan —/ }).click({ timeout: 20_000 });
				return;
			}
			// An open panel fills when the app's own reads land, so only a closed one needs its toggle: pressing it on an
			// open panel would close it over the row.
			if (await target.locator('aside.pane').isVisible()) return;
			const toggle = target.getByRole('button', { name: 'Toggle panel', exact: true });
			if (await toggle.isVisible()) await toggle.click();
		}

		if (state === 'count-only-child') {
			// Nothing of the lane's own is listed, so the count is what the person reaches for.
			await reveal(count);
			await expect(count).toBeVisible({ timeout: 20_000 });
			await expect(row).toHaveCount(0);
			return;
		}
		await reveal(row);
		if (state === 'lane-row') {
			await expect(row).toBeVisible({ timeout: 20_000 });
			await expect(count).toBeVisible();
			return;
		}

		if (state === 'unavailable') {
			// The row is listed, then the decision is gone by the time this press reads it: the pane says so, and
			// stays put. Asserting the row first is what makes the difference between the two halves.
			await expect(row).toBeVisible({ timeout: 20_000 });
			gone = true;
			// The server's plan stops counting it too, with no event here: the press is what finds out.
			envelope.attention = { awaiting_count: 0 };
			await row.click();
			await expect(target.getByText('That decision no longer needs you.')).toBeVisible({ timeout: 20_000 });
			return;
		}

		// The press a person makes: the row itself, or the count when the lane's own rows are all a child's.
		await press.click({ timeout: 20_000 });
		const heading = target.getByRole('heading', { name: long ? LONG_TITLE : TITLE });
		await expect(heading).toBeVisible({ timeout: 20_000 });
		if (state === 'tab-open-long') {
			// The decision's tab joined the lane's two documents, which is what crowds the strip. A phone shows one
			// file at a time and says how many are open in its header ("Open files, 3") instead of a strip.
			const files = target.getByRole('button', { name: /Open files, \d+$/ });
			await expect
				.poll(
					async () => {
						if (await files.isVisible()) return Number((await files.getAttribute('aria-label'))?.match(/(\d+)$/)?.[1] ?? 0);
						return await target.getByRole('tab').count();
					},
					{ timeout: 20_000 },
				)
				.toBeGreaterThanOrEqual(3);
		}
		if (state === 'pending') {
			// The answer is on its way and has not landed: the band holds it, busy, and nothing else moves.
			await target.route('**/api/plans/decisions/*/answer', () => new Promise<void>(() => {}));
			await target.getByRole('radio', { name: 'Riverside hall' }).check();
			await target.getByRole('button', { name: 'Answer', exact: true }).click();
			await expect(target.locator('[aria-label="Decision"][aria-busy="true"]')).toBeVisible({ timeout: 20_000 });
		}
		if (state === 'answered') {
			await target.route('**/api/plans/decisions/*/answer', (route) => {
				settleDecision();
				return route.fulfill({ json: {} });
			});
			await target.getByRole('radio', { name: 'Riverside hall' }).check();
			await target.getByRole('button', { name: 'Answer', exact: true }).click();
			await expect(target.getByRole('region', { name: 'Decision answered' })).toBeVisible({ timeout: 20_000 });
			await expect(target.getByText('Answered: Riverside hall.')).toBeVisible();
			await expect(row).toHaveCount(0);
			await expect(count).toHaveCount(0);
		}
		if (state === 'closed-behind-tab') {
			// Answered somewhere else while its tab stayed open: the person goes to another chat and comes back, the
			// tab reads the queue once, and says the decision no longer needs them rather than offering to answer it.
			settleDecision();
			const sidebar = target.locator('aside.sidebar');
			const toggle = target.getByRole('button', { name: 'Toggle sidebar' });
			async function choose(entry: ReturnType<Page['locator']>) {
				if (!(await entry.isVisible())) await toggle.click();
				await entry.click({ timeout: 10_000 });
			}
			if (narrow) {
				// A phone keeps the tab after Back but offers no way to reopen it, so the person comes back through the
				// plan. It reads the queue as it appears, so the settled decision is no longer listed there.
				await target.getByRole('button', { name: 'Chat', exact: true }).click();
				await target.getByRole('button', { name: /^Open plan —/ }).click();
				await expect(target.getByText('Book the room').first()).toBeVisible({ timeout: 20_000 });
				await expect(row).toHaveCount(0);
				await expect(count).toHaveCount(0);
				return;
			}
			otherLaneId ??= await createThread(request, OTHER_LANE);
			await choose(sidebar.getByText(OTHER_LANE, { exact: true }).first());
			await expect(target.locator('main.main').getByText(OTHER_LANE, { exact: true }).first()).toBeVisible({ timeout: 20_000 });
			await choose(sidebar.getByText(LANE, { exact: true }).first());
			const note = target.getByText('This decision no longer needs you.');
			await expect(note.or(composer).first()).toBeVisible({ timeout: 20_000 });
			if (!(await note.isVisible())) {
				const tab = target.getByRole('tab', { name: TITLE });
				const files = target.getByRole('button', { name: /Open files, \d+$/ });
				if (await tab.isVisible()) await tab.click();
				else if (await files.isVisible()) {
					await files.click();
					await target.getByRole('dialog').getByText(TITLE).first().click();
				} else {
					const toggle = target.getByRole('button', { name: 'Toggle panel', exact: true });
					if (await toggle.isVisible()) await toggle.click();
				}
			}
			await expect(note).toBeVisible({ timeout: 20_000 });
			await expect(count).toHaveCount(0);
		}
	}
	await open(page);
	return open;
}