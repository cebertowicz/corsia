import { expect, type Page, type APIRequestContext } from '@playwright/test';
import { openAppPastLanding } from '../support/corsia';

// An Activity item's band with its close options: a person's task (Comment, Won't do, Done) and a decision (Comment beside
// Answer), in each state the band changes with. The queue is a route mock of `GET /api/attention/queue?view=activity`, shaped
// as the backend returns it; Send goes through the disposable instance's own chat socket.
const source = { thread_id: 'child', thread_label: 'Trail volunteers', project_id: null, project_label: null, parent_reviewed: true };
const raised = '2026-12-16T10:00:00Z';

function task(key: string, title: string, description: string) {
	return {
		key: `task:${key}`, external_id: `node-${key}`, renderer: 'task', kind: 'task', title, raised_at: raised, source, open: null, rank: null,
		detail: { plan_id: 'plan-1', node_id: `node-${key}`, revision: 3, description },
	};
}

const permit = task('permit', 'Renew the parking permit', '1. Find the renewal form on the city site.\n2. Pay the fee and save the receipt.');
const longTask = task(
	'insurance',
	'Sign and return the event liability insurance certificate for the Saturday north trailhead work day before Friday noon',
	[
		'1. Open the certificate the insurer emailed on Tuesday; it is the PDF named for the north trailhead event.',
		'2. Check that the named insured is the trail association, not the county parks office.',
		'3. Sign on page two, beside the coordinator line.',
		'4. Send it back to the broker from your own mail so the reply lands in the same conversation.',
		'5. Forward the signed copy to the county parks office so the gate is unlocked at 7:30.',
	].join('\n'),
);
const others = Array.from({ length: 11 }, (_, i) => task(`other-${i}`, [
	'Confirm the tool count with the shed lead', 'Book the porta-potty for Saturday', 'Reply to the county about the gate',
	'Approve the volunteer waiver wording', 'Pick up water from the store', 'Print the sign-in sheets',
	'Check the trail map is current', 'Order replacement loppers', 'Send the parking note to volunteers',
	'Ask the church about overflow parking', 'Thank last month’s crew',
][i], '1. One step.'));

const decisionDetail = {
	id: 'decision-1', plan_id: 'plan-1', node_id: 'node-decision', source_node_id: 'node-source', thread_id: 'child',
	title: 'Which lot should volunteers park in on Saturday?', context: 'The north lot holds 20 cars; the church lot holds 60 but is a 10-minute walk.',
	tradeoff: 'The church lot needs a shuttle sign at the corner.', pick: 'one', recommendation: 'B', rationale: 'Twelve people are coming; the north lot fits them.',
	options: [{ id: 'A', label: 'Church lot', detail: 'Room for everyone, longer walk.' }, { id: 'B', label: 'North trailhead lot', detail: 'Closest; fits the twelve signed up.' }],
	other_enabled: true, order_key: 0, revision: 3, raised_at: raised, source,
};
const decision = { key: 'decision:lot', external_id: 'decision-1', renderer: 'decision', kind: 'decision', title: decisionDetail.title, raised_at: raised, source, open: null, rank: null, detail: decisionDetail };

type State = { items: unknown[]; title: string; act?: (page: Page) => Promise<void> };
const LONG_COMMENT = 'The permit office moved online last month, so the paper form on the counter is gone; renew it on the city site and keep the emailed receipt for the board.';

async function openComment(page: Page, text?: string) {
	await page.getByRole('button', { name: 'Comment' }).first().click();
	const field = page.locator('.cmt-field');
	await expect(field).toBeFocused();
	if (text) await field.fill(text);
}

const STATES: Record<string, State> = {
	'task': { items: [permit], title: permit.title },
	'task-long-many': { items: [longTask, ...others], title: longTask.title },
	'task-comment-open': { items: [permit], title: permit.title, act: (page) => openComment(page, LONG_COMMENT) },
	'task-comment-sent': {
		items: [permit], title: permit.title,
		act: async (page) => {
			await openComment(page, 'Renew it online; the counter form is gone.');
			await page.getByRole('button', { name: 'Send' }).click();
			await expect(page.getByText('Comment sent')).toBeVisible();
			await expect(page.locator('.cmt')).toHaveCount(0);
		},
	},
	// A long agent name in the band's status line, beside the sent line, which is its longest.
	'task-long-agent-sent': {
		items: [{ ...permit, source: { ...source, thread_label: 'North Trailhead Volunteer Coordination and Scheduling Assistant' } }], title: permit.title,
		act: async (page) => {
			await openComment(page, 'Renew it online.');
			await page.getByRole('button', { name: 'Send' }).click();
			await expect(page.getByText('Comment sent')).toBeVisible();
			await expect(page.locator('.cmt')).toHaveCount(0);
		},
	},
	'decision': { items: [decision], title: decisionDetail.title },
	'decision-comment-open': { items: [decision], title: decisionDetail.title, act: (page) => openComment(page) },
};

export const states = Object.keys(STATES);
// The item's own heading, inside the pane's scroller (the band sits outside it).
export const scrollAnchor = 'h1.dh';

export async function seed(page: Page, _request: APIRequestContext) {
	async function open(target: Page, state: string = states[0]) {
		const { items, title, act } = STATES[state];
		await target.route('**/api/attention/queue**', async (route) => {
			if (!route.request().url().includes('view=activity')) return route.fallback();
			await route.fulfill({ json: { count: items.length, items, ranker: null, notifications: { count: 0, items: [] } } });
		});
		await openAppPastLanding(target);
		const narrow = (target.viewportSize()?.width ?? 0) <= 768;
		if (narrow) await target.getByRole('button', { name: 'Toggle sidebar' }).click();
		await target.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
		if (narrow) await target.locator('[data-activity-row]').filter({ hasText: title }).click();
		await expect(target.getByRole('heading', { name: title })).toBeVisible();
		if (act) await act(target);
	}
	await open(page);
	return open;
}
