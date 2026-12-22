/**
 * Build frames for Activity's Today / Later split: the real app on the disposable mock E2E instance. Real threads and one
 * real review document come from the API; Activity's own read (`/api/attention/queue?view=activity`) is supplied with the
 * frames' asks in the server's shape (`place`, `place_reason`, `overdue_days`, the counts, `server_now`, `time_zone`)
 * and the server's order, because a lead's placement (and so its rows) can't be made on a slice-1 backend.
 * `flows/activity-later-pile.spec.ts` covers the real read and writes.
 * Run through `scripts/e2e-local` in mock mode. Frames and measured boxes go to LATER_OUT; without it nothing is written.
 */
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { createSession, openAppByUrl, openAppPastLanding, loadPastFirstRunLanding, TEST_TOKEN } from '../support/corsia';
import { raiseAsk } from '../support/reviewAsk';
import { injectMessage } from '../support/mock';
import { setDebugVersionOverlay } from '../support/heldComments';

process.env.TZ = 'America/Los_Angeles';

const OUT = process.env.LATER_OUT;
const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const tok = () => encodeURIComponent(TEST_TOKEN);

test.use({ timezoneId: 'America/Los_Angeles', locale: 'en-US', seedPerTest: true });
test.beforeEach(({}, info) => test.skip(info.project.name === 'chromium-mobile', 'each frame sets its own viewport'));

type Kind = 'review' | 'decision' | 'task' | 'message' | 'approval' | 'draft';
const RENDERER: Record<Kind, string> = { review: 'review', decision: 'decision', task: 'task', message: 'held-reply', approval: 'approval', draft: 'draft' };

const AGENT_LONG = 'Quality Gate, Release & Verification Run'.padEnd(40, '.').slice(0, 40);
if (AGENT_LONG.length !== 40) throw new Error('the long agent name must be 40 characters');
const AGENTS = ['Governance & Scopes', 'CORSIA Conductor', 'Agent Substrate', AGENT_LONG];
const PROJECTS: Array<{ id: string | null; label: string | null }> = [{ id: null, label: null }, { id: 'proj-corsia', label: 'CORSIA' }, { id: 'proj-fpsi', label: 'FPSI' }];
const TITLE_160 = 'Approve or change the wording every agent loads on each turn about when to ask you, when to decide and tell you afterwards, and when to leave it to the conductor.'.padEnd(160, ' x').slice(0, 160);
const REASON_300 = 'Stopped workers leave their files on the shared Mac, and the disk is filling. Three owners are paused until Monday and have not said which files they need, so it waits until they wake. Thirty days is the safe default and seven saves space. Please pick one, then tell them which one you chose and why.';
const TITLE_LATER_160 = 'Check that the short description in every app store listing still matches what the app does today, and fix the wording wherever it no longer does before anyone sees it.'.padEnd(160, ' x').slice(0, 160);
if (TITLE_160.length !== 160 || REASON_300.length !== 300) throw new Error('fixture lengths');

interface World { now: number; rankedAt: string; threads: Record<string, string>; doc: string; ranker: string }

async function seedWorld(request: APIRequestContext): Promise<World> {
	const threads: Record<string, string> = {};
	for (const label of AGENTS) threads[label] = await createSession(request, label);
	const tree = await request.get(`/api/files/tree?token=${tok()}`);
	const root = ((await tree.json()).roots as Array<{ kind: string; path: string }>).find((r) => r.kind === 'workspace')!.path;
	const created = await request.put(`/api/files/content?token=${tok()}`, {
		data: { path: path.join(root, `credentials-${Date.now().toString(36)}.md`), thread_id: threads['Governance & Scopes'], create: true,
			text: '# Agents sign in with your saved passwords\n\n**Approve the design?** An agent asks before it uses a saved password.\n' },
	});
	expect(created.ok(), await created.text()).toBeTruthy();
	const doc = (await created.json()).artifact.id as string;
	raiseAsk(threads['Governance & Scopes'], doc, 'Ready for review');
	const now = Date.now();
	const ranked = new Date(now); ranked.setHours(20, 10, 0, 0);
	if (ranked.getTime() > now) ranked.setDate(ranked.getDate() - 1);
	return { now, rankedAt: ranked.toISOString(), threads, doc, ranker: threads['CORSIA Conductor'] };
}

let seq = 0;
function ask(w: World, kind: Kind, title: string, label: string, hours: number, place: unknown, position: number | null, reason = 'Ranked after the release items.') {
	seq += 1;
	const project = PROJECTS[seq % 3];
	const source = { thread_id: w.threads[label], thread_label: label, project_id: project.id, project_label: project.label, parent_reviewed: true };
	const key = `${kind}:${seq}`;
	const base = {
		key, external_id: key, renderer: RENDERER[kind], kind, title, raised_at: new Date(w.now - hours * HOUR).toISOString(), source,
		open: null as unknown, rank: position === null ? null : { position, reason, ranked_by: w.ranker, ranked_at: w.rankedAt },
		...(place ? placed(place as Placement) : {}),
	};
	switch (kind) {
		case 'review': return { ...base, open: { artifact_id: w.doc }, detail: { artifact_id: w.doc } };
		case 'draft': return { ...base, detail: { artifact_id: null } };
		case 'approval': return { ...base, detail: {} };
		case 'task': return { ...base, detail: { plan_id: 'plan-frames', node_id: key, revision: 1,
			description: '1. Open the page the agent shows you.\n2. Enter the code it asks for.\n3. Press Done.' } };
		case 'message': { const m = MESSAGES.find((x) => x.title === title)!; return { ...base, external_id: `held-${key}`, detail: { id: `held-${key}`, thread_id: source.thread_id, title,
			text: m.text, recipient: m.recipient, provider: 'GitHub',
			error: null, raised_at: base.raised_at, source } }; }
		case 'decision': { const d = DECISIONS.find((x) => x.title === title)!; return { ...base, detail: { id: `d-${key}`, plan_id: 'plan-frames', node_id: key, source_node_id: key, thread_id: source.thread_id, title,
			context: d.context, tradeoff: '', recommendation: 'first', rationale: '',
			other_enabled: false, order_key: 0, revision: 1, raised_at: base.raised_at, source,
			options: [{ id: 'first', label: d.options[0], detail: d.options[1] }, { id: 'second', label: d.options[2], detail: d.options[3] }] } }; }
	}
}

/** The frames' placements, in the words they were drawn with. */
interface Placement {
	section: 'today' | 'later'; due?: string; until?: string; overdue_days?: number;
	why?: { kind: 'person' | 'asked' | 'lead' | 'agent'; name?: string; reason?: string };
}
const ZONE = 'America/Los_Angeles';
const dayIn = (iso: string) => new Date(iso).toLocaleDateString('en-CA', { timeZone: ZONE });

/** A placement as the server's read carries it (plans/ask_place_read.py). */
function placed(p: Placement) {
	if (p.section === 'today') {
		if (p.due === undefined) return { place: 'today', place_reason: null, overdue_days: null };
		const days = p.overdue_days ?? 0;
		return { place: 'today', place_reason: { by: 'asker', reason: days > 0 ? 'overdue' : 'due', date: dayIn(p.due) }, overdue_days: days };
	}
	const why = p.why!;
	const reason = why.kind === 'person' ? (p.until ? { by: 'person', reason: 'until', date: dayIn(p.until) } : { by: 'person', reason: 'set_aside' })
		: why.kind === 'asked' ? { by: 'asker', reason: 'due', date: dayIn(p.due!) }
			: why.kind === 'lead' ? { by: 'lead', reason: 'set_aside', note: why.reason }
				: { by: 'agent', reason: 'agent_later', note: why.name };
	return { place: 'later', place_reason: reason, overdue_days: null };
}

/** The server's order: Today as listed, then Later's dated rows by date, then the rest (`_section_order`). */
function serverOrder<T>(items: T[]): T[] {
	const key = (item: T) => {
		const row = item as { place?: string; place_reason?: { date?: string } | null };
		return row.place === 'later' ? `1 ${row.place_reason?.date ?? '9999-99-99'}` : '0';
	};
	return items.map((item, i) => ({ item, i })).sort((a, b) => key(a.item).localeCompare(key(b.item)) || a.i - b.i).map((x) => x.item);
}

interface DecisionBody { title: string; context: string; options: [string, string, string, string]; }
const DECISIONS: DecisionBody[] = [
	{ title: 'Decide whether a failed sign-in retries once or asks you.', context: 'When a saved login fails, the agent can try once more or stop and ask you. Two sites locked an account after repeated tries last month.', options: ['Retry once, then ask', 'Fewer questions; one extra try can lock a strict site.', 'Ask me straight away', 'Safer for locked accounts; costs you a question each time.'] },
	{ title: 'Decide which of two update messages a stranger sees.', context: 'The 0.5.0 update notice has two drafts: a short one, and one that lists what changed. Someone updating for the first time sees the one you pick.', options: ['Show the short one', 'Quick to read; the changes are a link away.', 'Show the full list', 'Nothing is hidden; the notice runs to a screen.'] },
	{ title: 'Decide how long a stopped worker’s files are kept.', context: 'Stopped workers leave their working files behind, and the shared Mac is filling up. Three owners are paused and have not said what they need.', options: ['Keep them 30 days', 'Safe for the paused owners; uses the most space.', 'Keep them 7 days', 'Frees space sooner; a late reply may find nothing.'] },
	{ title: 'Decide whether Measurement shows cost per piece of work.', context: 'Measurement now shows monthly totals. A per-piece figure needs every task to be counted as finished, and some are not yet.', options: ['Show cost per piece', 'Answers “what did this cost”; early numbers will be rough.', 'Keep monthly totals only', 'Steady numbers; no link to the work.'] },
	{ title: 'Decide whether the free plan keeps the local model only.', context: 'The free plan could use only the model on the person’s own Mac. Adding a hosted model makes it work on weaker machines but has a running cost.', options: ['Local model only', 'No cost to you; weak machines struggle.', 'Add one hosted model', 'Works anywhere; you pay for every free user.'] },
	{ title: 'Decide who gets the early build first.', context: 'Twelve people asked for the 0.5.0 early build. The first batch can be five people, so you can watch what breaks before the rest.', options: ['People who use Linux', 'Tests the newest install path; the group is small.', 'People who asked first', 'Fair; they are mostly Mac users.'] },
	{ title: 'Decide whether old chats are archived after 90 days.', context: 'Chats nobody has opened in 90 days still load with the list and slow it down. Archiving hides them but keeps every message.', options: ['Archive after 90 days', 'A shorter list; people must search to find old chats.', 'Leave them all in the list', 'Nothing moves; the list keeps growing.'] },
	{ title: 'Decide what the app says when the local model is busy.', context: 'When the local model is working on something else, a new ask waits in line. The app can say so, or quietly use a hosted model if one is connected.', options: ['Say it is waiting', 'Honest; the person may close the app.', 'Use the hosted model', 'No wait; it can spend money the person did not expect.'] },
	{ title: 'Decide whether a draft email can be sent without a second look.', context: 'Drafts to people you have written to before could go out on their own after a review step. Drafts to a new address would still wait for you.', options: ['Send known addresses', 'Saves you a tap each time; a wrong draft goes out.', 'Always wait for me', 'Nothing leaves unseen; more taps.'] },
	{ title: 'Decide if the weekly summary goes out on Friday or Monday.', context: 'The summary of what finished this week is ready on Friday afternoon. Monday morning is when people tend to read it.', options: ['Friday afternoon', 'Fresh while the week is in mind; read on the weekend.', 'Monday morning', 'Read at the start of the week; a weekend old.'] },
	{ title: 'Decide whether projects share one saved-login list.', context: 'Saved logins now belong to a project. One shared list saves typing them again, but every project’s agents could then ask for any of them.', options: ['Keep them per project', 'Each project sees only its own logins; more setup.', 'Share one list', 'Set up once; every project can ask for every login.'] },
	{ title: 'Decide how the app names a chat with no title.', context: 'A new chat has no name until the agent writes one. The list shows blank rows for a short while, or can show the first words of the ask.', options: ['Use the first words', 'Never blank; some read awkwardly.', 'Wait for the agent’s name', 'Cleaner names; blank for a few seconds.'] },
];
interface MessageBody { title: string; text: string; recipient: string; }
const MESSAGES: MessageBody[] = [
	{ title: 'Send Ecosystem’s reply on the public issue about an Intel Mac?', text: 'Thanks for asking. We haven’t tried it on an Intel Mac yet; we’ll post here once we have.', recipient: 'the public issue' },
	{ title: 'Send the reply asking the reporter for their log?', text: 'Thanks for the report. Could you attach the log from Settings, Help, Export log? It will show where it stopped.', recipient: 'the public issue' },
	{ title: 'Send the thanks on the pull request from outside?', text: 'Thank you for the fix. We’ve read it and will merge it after the next build.', recipient: 'the pull request' },
	{ title: 'Send the answer to the question about offline use?', text: 'Yes, the local model runs without a connection. Agents that need the web will wait until you are online.', recipient: 'the public issue' },
	{ title: 'Send the note that the fix is in the next build?', text: 'The fix is merged and will be in the next build. We’ll comment here when it is out.', recipient: 'the public issue' },
	{ title: 'Send the reply about the licence on the public issue?', text: 'The code is under the licence in the repository; the app’s own terms are on the download page.', recipient: 'the public issue' },
	{ title: 'Send the follow-up to the person who found the crash?', text: 'We could reproduce the crash and have a fix in review. Thank you for the steps.', recipient: 'the public issue' },
	{ title: 'Send the welcome on the first outside contribution?', text: 'Welcome, and thank you for the first contribution. A maintainer will review it this week.', recipient: 'the pull request' },
];
const TITLES: Record<Kind, string[]> = {
	review: ['Approve the README: download first, the licence, and what it costs to run.', 'Read the final instruction files before they ship.', 'Approve the empty state for a project with no agents.', 'Approve the text that explains what agents can reach.', 'Approve the wording of the first-run welcome.', 'Check the changelog entry for 0.5.0 reads right.', 'Approve the screenshots on the download page.', 'Read the privacy note before it goes on the site.', 'Approve the install steps for a second computer.', 'Check the pricing sentence on the home page.', 'Approve the short description for the app store listing.', 'Read the release notes for the Linux build.'],
	decision: DECISIONS.map((d) => d.title),
	task: ['Sign the 0.5.0 build: enter the code Apple sends you when asked.', 'Check the Linux install line in the README on a clean machine.', 'Connect the CORSIA mailbox so agents can email you.', 'Choose the Mac that runs the local model.', 'Renew the domain before it lapses on the 30th.', 'Add the second payment method to the developer account.', 'Pick a date for the call with the first outside tester.', 'Plug in the spare drive so the backup can finish.', 'Tell the agents which folder holds the invoices.', 'Turn on two-step sign-in for the release account.', 'Pick the photo for the download page.', 'Confirm the phone number for build alerts.', 'Move the old invoices into the archive folder.', 'Name the folder where agents save screenshots.'],
	message: MESSAGES.map((m) => m.title),
	approval: ['Let an agent sign in to github.com with your saved login for an hour.', 'Let an agent fill your saved card on the checkout page.', 'Let an agent sign in to the app store with your saved login.', 'Let an agent read your calendar for the next week.', 'Let an agent open the shared drive folder for invoices.', 'Let an agent sign in to the hosting account for ten minutes.', 'Let an agent sign in to the domain registrar with your saved login.', 'Let an agent post to the project’s public channel today.', 'Let an agent move files out of your Downloads folder.', 'Let an agent use the work phone number to verify a code.', 'Let an agent copy the backup to the spare drive.', 'Let an agent clear the old test accounts from the mailbox.'],
	draft: ['Send the email to the beta testers about 0.5.0.', 'Send the reply to the press question.', 'Send the note to the contributors.', 'Send the invoice reminder to the first customer.', 'Send the thank-you to the people who tested the Linux build.', 'Send the apology for the late update to the mailing list.'],
};
let used: Record<Kind, number> = { review: 0, decision: 0, task: 0, message: 0, approval: 0, draft: 0 };
const resetTitles = () => { used = { review: 0, decision: 0, task: 0, message: 0, approval: 0, draft: 0 }; };
const KINDS: Kind[] = ['task', 'review', 'decision', 'approval', 'draft', 'message', 'review', 'task', 'decision', 'approval'];
const LEADS = ['It waits on the 0.5.0 build.', 'Nothing is blocked by it this week.', 'Three owners are paused until Monday.', 'Lower than the release items.'];
/** The next title of a kind: every ask has its own, and the lists are long enough that none repeats. */
const pick = (kind: Kind, _i = 0) => { const n = used[kind]++; const title = TITLES[kind][n]; if (!title) throw new Error(`no title left for ${kind} ${n}`); return title; };

function today(w: World, extra = 0) {
	const t = (kind: Kind, i: number, label: string, hours: number, place: unknown, title = pick(kind, i)) => ({ kind, title, label, hours, place });
	const rows = [
		t('review', 0, AGENTS[0], 24 * 5, { section: 'today' }, 'Approve or change how agents sign in to sites with your saved passwords.'),
		t('decision', 1, AGENTS[1], 24 * 11, { section: 'today', due: new Date(w.now - 9 * DAY).toISOString(), overdue_days: 9 }),
		t('task', 0, AGENTS[2], 30, { section: 'today', due: new Date(w.now - DAY).toISOString(), overdue_days: 1 }),
		t('message', 0, AGENTS[3], 4, { section: 'today', due: new Date(w.now).toISOString(), overdue_days: 0 }),
		t('approval', 0, AGENTS[0], 3, { section: 'today' }),
		t('draft', 0, AGENTS[1], 2, { section: 'today' }),
		t('review', 1, AGENTS[2], 6, { section: 'today' }, TITLE_160),
		t('task', 1, AGENTS[3], 8, { section: 'today' }),
	];
	for (let i = 0; i < extra; i++) rows.push(t('task', i + 2, AGENTS[i % 4], 9 + i, { section: 'today' }, pick('task')));
	return rows.map((r, i) => ask(w, r.kind, r.title, r.label, r.hours, r.place, i + 1, i === 1 ? 'It decides whether 0.5.0 can publish on your date.' : 'Ranked among the release items.'));
}

function later(w: World, count: number) {
	const day = (n: number) => new Date(w.now + n * DAY).toISOString();
	return Array.from({ length: count }, (_, i) => {
		const kind = KINDS[i % KINDS.length];
		const label = AGENTS[i % 4];
		const why = i % 5;
		const place = why === 0 ? { section: 'later', why: { kind: 'person' } }
			: why === 1 ? { section: 'later', why: { kind: 'person' }, until: day(1 + (i % 9)) }
				: why === 2 ? { section: 'later', why: { kind: 'asked' }, due: day(2 + (i % 5) + (i === 12 ? 15 : 0)) }
					: why === 3 ? { section: 'later', why: { kind: 'lead', name: 'CORSIA Conductor', reason: i === 8 ? REASON_300 : LEADS[i % LEADS.length] } }
						: { section: 'later', why: { kind: 'agent', name: label } };
		return ask(w, kind, i === 7 ? TITLE_LATER_160 : pick(kind, i + 1), label, 12 + i * 5, place, null);
	});
}

type Name = 'main' | 'long' | 'todayEmpty' | 'noLater' | 'before';
function build(w: World, name: Name) {
	resetTitles();
	seq = 0;
	const body = (listed: unknown[], extra: Record<string, unknown> = {}) => {
		const items = serverOrder(listed);
		const laterCount = items.filter((item) => (item as { place?: string }).place === 'later').length;
		return {
			count: items.length, today_count: items.length - laterCount, later_count: laterCount, next_change_at: null,
			server_now: new Date().toISOString(), time_zone: ZONE, items, ranker: { thread_id: w.ranker, label: 'CORSIA Conductor' }, ...extra,
		};
	};
	switch (name) {
		case 'main': { const t = today(w); return body([...t, ...later(w, 23)]); }
		case 'long': { const t = today(w, 2); return body([...t, ...later(w, 50)]); }
		case 'todayEmpty': return body(later(w, 12));
		case 'noLater': return body(today(w));
		case 'before': {
			const flat = [...today(w), ...later(w, 23)].map((item, i) => {
				const { place: _p, place_reason: _r, overdue_days: _o, ...rest } = item as Record<string, unknown>;
				return { ...rest, rank: { position: i + 1, reason: 'Ranked among the release items.', ranked_by: w.ranker, ranked_at: w.rankedAt } };
			});
			return body(flat);
		}
	}
}

const rows = (page: Page) => page.locator('[data-activity-row]');
const box = async (l: Locator) => { const b = await l.first().boundingBox(); return b ? { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height) } : null; };
const boxes: Record<string, unknown> = {};

async function toActivity(page: Page) {
	if ((page.viewportSize()?.width ?? 0) <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
}

function kit(page: Page, request: APIRequestContext, w: World) {
	let current: unknown = build(w, 'main');
	let scheme: 'light' | 'dark' = 'light';
	let width = 1440;
	void page.route(/\/api\/attention\/queue\?(.*&)?view=activity/, (route) => route.fulfill({
		status: 200, contentType: 'application/json', body: JSON.stringify(current),
	}));
	// The supplied read's keys aren't the backend's, so a move and its Undo change the supplied read as the server's
	// rules would (plans/ask_place_rules.py): Later, a person's day ahead, a day already come (Today), Back to Today.
	const before = new Map<string, unknown>();
	type Read = { items: Array<Record<string, unknown>> } & Record<string, unknown>;
	const rewrite = (key: string, next: (row: Record<string, unknown>) => Record<string, unknown>) => {
		const read = current as Read;
		const items = serverOrder(read.items.map((row) => (row.key === key ? next(row) : row)));
		const laterCount = items.filter((row) => row.place === 'later').length;
		current = { ...read, items, today_count: items.length - laterCount, later_count: laterCount };
	};
	void page.route('**/api/attention/places', (route) => {
		const { key, place, until } = route.request().postDataJSON() as { key: string; place: string; until?: string };
		const row = (current as Read).items.find((item) => item.key === key)!;
		before.set(key, row);
		const todayHere = dayIn(new Date().toISOString());
		const reason = place === 'today' ? { by: 'person', reason: 'back_today' }
			: !until ? { by: 'person', reason: 'set_aside' }
				: until <= todayHere ? null : { by: 'person', reason: 'until', date: until };
		rewrite(key, (r) => ({ ...r, place: place === 'today' || !reason ? 'today' : 'later', place_reason: reason, overdue_days: null }));
		return route.fulfill({ json: { key, replaced: { person_place: null, person_until: null, person_set_at: null } } });
	});
	void page.route('**/api/attention/places/restore', (route) => {
		const { key } = route.request().postDataJSON() as { key: string };
		const was = before.get(key) as Record<string, unknown> | undefined;
		if (was) rewrite(key, () => was);
		return route.fulfill({ json: { key } });
	});
	return {
		async fresh(name: Name, expectRows: number) {
			current = build(w, name);
			await setDebugVersionOverlay(request, false);
			await page.emulateMedia({ colorScheme: scheme });
			await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
			await loadPastFirstRunLanding(page, () => openAppByUrl(page));
			await toActivity(page);
			await expect(rows(page)).toHaveCount(expectRows);
			await page.mouse.move(width / 2, 880);
			await page.waitForTimeout(300);
		},
		set(next: { scheme?: 'light' | 'dark'; width?: number }) { scheme = next.scheme ?? scheme; width = next.width ?? width; },
		async shot(name: string, record?: Record<string, Locator | null>) {
			await expect(page.locator('.version-overlay')).toHaveCount(0);
			await page.evaluate(() => document.fonts.ready);
			await page.waitForTimeout(450);
			const file = `${name}-${width}-${scheme}`;
			if (record) {
				const measured: Record<string, unknown> = {};
				for (const [k, l] of Object.entries(record)) measured[k] = l ? await box(l) : null;
				if ('paneButton' in record) {
					measured.headTools = await page.locator('[data-document-bar-tools] > *, .end-controls > *').evaluateAll((els) => els.map((el) => {
						const r = el.getBoundingClientRect();
						return { what: (el.getAttribute('aria-label') ?? el.getAttribute('class') ?? el.tagName).slice(0, 40), x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
					}));
				}
				boxes[file] = measured;
			}
			if (OUT) await page.screenshot({ path: path.join(OUT, `${file}.png`), animations: 'disabled' });
		},
	};
}

/** Scrolls Activity's list so the Later group row sits just under the tab row. */
async function groupToTop(page: Page) {
	await page.locator('.later-group').evaluate((el) => {
		const scroller = el.closest('.list-scroll') as HTMLElement;
		const tabs = scroller.querySelector('.tabs') as HTMLElement;
		scroller.scrollTop += el.getBoundingClientRect().top - scroller.getBoundingClientRect().top - tabs.getBoundingClientRect().height;
	});
}

test('Activity Today / Later: frames', async ({ page, request }) => {
	test.setTimeout(540_000);
	if (OUT) fs.mkdirSync(OUT, { recursive: true });
	const w = await seedWorld(request);
	await openAppPastLanding(page);
	const k = kit(page, request, w);
	const phone = () => (page.viewportSize()?.width ?? 0) <= 768;
	const laterToggle = () => page.getByRole('button', { name: /^Show \d+ later items$|^Show \d+ of \d+ later items$|^Collapse later items$/ });

	for (const width of [1440, 393]) {
		for (const scheme of ['light', 'dark'] as const) {
			k.set({ width, scheme });
			// Folded, then Later open (the group row and the first six Later rows in view).
			await k.fresh('main', 8);
			await expect(page.getByRole('tab', { name: /Your tasks, 8/ })).toBeVisible();
			await k.shot('main-folded', { group: page.locator('.later-group') });
			await laterToggle().click();
			await expect(rows(page)).toHaveCount(31);
			await page.mouse.move(width / 2, 880);
			await page.waitForTimeout(900);
			await groupToTop(page);
			const visibleLater = await page.locator('.later-group ~ li.row').evaluateAll((els) => {
				const scroller = els[0]?.closest('.list-scroll') as HTMLElement;
				const edge = scroller.getBoundingClientRect().bottom;
				return els.filter((el) => el.getBoundingClientRect().bottom <= edge).length;
			});
			boxes[`later-rows-fully-visible-${width}-${scheme}`] = visibleLater;
			await k.shot('main-later-open', { group: page.locator('.later-group'), laterRow: page.locator('.later-group ~ li.row').first() });

			// The menu from the pane head, on an item with the plain pane (a decision).
			await k.fresh('main', 8);
			await rows(page).nth(1).click();
			await expect(page.getByRole('button', { name: /^Set aside / }).last()).toBeVisible();
			await page.locator('.h-aside button, .strip-aside button').click();
			await expect(page.getByRole('menu')).toBeVisible();
			await k.shot('pane-head-menu', { group: page.locator('.later-group'), menu: page.getByRole('menu'), paneButton: page.locator('.h-aside button, .strip-aside button') });

			// The menu on a row; Pick a day.
			await k.fresh('main', 8);
			const target = rows(page).nth(phone() ? 0 : 2);
			if (!phone()) await target.hover();
			const rowButton = target.locator('xpath=following-sibling::button[contains(@class,"set-aside")]');
			await rowButton.click();
			await expect(page.getByRole('menu')).toBeVisible();
			await k.shot('row-menu', { group: page.locator('.later-group'), laterRow: target, menu: page.getByRole('menu'), rowButton });
			await page.getByRole('menuitem', { name: 'Pick a day…' }).click();
			await expect(page.getByLabel('Set aside until')).toBeVisible();
			await page.mouse.move(width / 2, 880);
			await k.shot('pick-a-day', { popover: page.locator('[data-popover]') });
		}
	}

	// Light only from here.
	for (const width of [1440, 393]) {
		k.set({ width, scheme: 'light' });
		// The pane head on a document item (the room check).
		await k.fresh('main', 8);
		if (phone()) await rows(page).first().click();
		await expect(page.locator('.pane-col').getByRole('button', { name: 'Approve', exact: true })).toBeVisible({ timeout: 20_000 });
		await page.locator('.h-aside button, .strip-aside button').click();
		await expect(page.getByRole('menu')).toBeVisible();
		const answer = page.locator('.pane-col').getByRole('button', { name: 'Approve', exact: true });
		boxes[`pane-head-doc-${width}`] = { paneButton: await box(page.locator('.h-aside button, .strip-aside button')), approve: await box(answer), menu: await box(page.getByRole('menu')) };
		await k.shot('pane-head-doc-menu', { paneButton: page.locator('.h-aside button, .strip-aside button'), menu: page.getByRole('menu') });
		await page.keyboard.press('Escape');

		// An open Later row shows its whole reason; the menu from the pane head offers Back to Today first.
		await k.fresh('main', 8);
		await laterToggle().click();
		await expect(rows(page)).toHaveCount(31);
		await page.waitForTimeout(900);
		const longReason = rows(page).filter({ hasText: REASON_300.slice(0, 40) });
		await longReason.scrollIntoViewIfNeeded();
		await longReason.click();
		if (phone()) {
			await expect(page.getByRole('button', { name: /^Set aside / }).last()).toBeVisible();
			await page.locator('.h-aside button, .strip-aside button').click();
			await expect(page.getByRole('menu')).toBeVisible();
			await k.shot('later-item-pane-head-menu', { paneButton: page.locator('.h-aside button, .strip-aside button'), menu: page.getByRole('menu') });
			await page.keyboard.press('Escape');
			await page.getByRole('button', { name: /Your tasks/ }).first().click();
			await expect(rows(page).filter({ hasText: REASON_300.slice(0, 40) })).toHaveAttribute('aria-current', 'true');
		} else {
			await expect(page.locator('.h-aside button, .strip-aside button')).toBeVisible();
			await page.locator('.h-aside button, .strip-aside button').click();
			await expect(page.getByRole('menu')).toBeVisible();
			await k.shot('later-row-open-pane-head-menu', { paneButton: page.locator('.h-aside button, .strip-aside button'), menu: page.getByRole('menu'), openRow: longReason });
			await page.keyboard.press('Escape');
		}
		await page.mouse.move(width / 2, 880);
		await longReason.scrollIntoViewIfNeeded();
		await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
		await k.shot('later-row-open', { openRow: rows(page).filter({ hasText: REASON_300.slice(0, 40) }) });

		// The menu from a Later row's own button: Back to Today comes first.
		const laterOpenRow = rows(page).filter({ hasText: REASON_300.slice(0, 40) });
		if (!phone()) await laterOpenRow.hover();
		await laterOpenRow.locator('xpath=following-sibling::button[contains(@class,"set-aside")]').click();
		await expect(page.getByRole('menu')).toBeVisible();
		await k.shot('later-row-menu', { openRow: laterOpenRow, menu: page.getByRole('menu') });
		await page.keyboard.press('Escape');

		// Choosing: the row leaves Today and the Later count follows.
		if (!phone()) {
			await k.fresh('main', 8);
			await rows(page).nth(4).hover();
			await rows(page).nth(4).locator('xpath=following-sibling::button[contains(@class,"set-aside")]').click();
			await page.getByRole('menuitem', { name: 'Tomorrow' }).click();
			await expect(rows(page)).toHaveCount(7);
			await expect(page.getByRole('tab', { name: /Your tasks, 7/ })).toBeVisible();
			await expect(page.getByRole('button', { name: 'Show 24 later items' })).toBeVisible();
			await page.mouse.move(700, 880);
			await k.shot('after-choose', { group: page.locator('.later-group') });
		}

		// The long scenario, Later open, scrolled to the bottom.
		await k.fresh('long', 10);
		await laterToggle().click();
		await expect(rows(page)).toHaveCount(60);
		await page.mouse.move(width / 2, 880);
		await page.waitForTimeout(1200);
		await page.locator('.list-scroll').evaluate((el) => { el.scrollTop = el.scrollHeight; });
		await k.shot('long-later-open-bottom', { lastRow: rows(page).last() });

		await k.fresh('todayEmpty', 0);
		await expect(page.getByText('Nothing needs you today.').first()).toBeVisible();
		await k.shot('today-empty', { group: page.locator('.later-group'), line: page.locator('.empty-line') });

		await k.fresh('noLater', 8);
		await expect(page.locator('.later-group')).toHaveCount(0);
		await k.shot('no-later');


	}
	if (OUT) fs.writeFileSync(path.join(OUT, 'boxes.json'), JSON.stringify(boxes, null, 1));
});

// Before: the real origin/dev build (run with the prototype patch taken off), the same 31 asks flat.
test('Activity before: origin/dev', async ({ page, request }) => {
	test.setTimeout(240_000);
	if (OUT) fs.mkdirSync(OUT, { recursive: true });
	const world = await seedWorld(request);
	await openAppPastLanding(page);
	const k = kit(page, request, world);
	for (const width of [1440, 393]) {
		k.set({ width, scheme: 'light' });
		await k.fresh('before', 31);
		await k.shot('before');
	}
	k.set({ width: 393, scheme: 'dark' });
	await k.fresh('before', 31);
	await k.shot('before');
	if (OUT) fs.writeFileSync(path.join(OUT, 'boxes-before.json'), JSON.stringify(boxes, null, 1));
});

// The neighbour: a plan view with its Later group open.
const PLAN_TASKS = ['Read the 0.5.0 changelog', 'Write the download page text', 'Check the install steps on a clean Mac', 'Build the signed 0.5.0 app', 'Test the update from 0.4.9', 'Fix the sign-in wording', 'Review the privacy note', 'Prepare the screenshots', 'Draft the release email', 'Check the Linux build', 'Update the README', 'Ask the beta testers for feedback', 'Plan the 0.5.1 fixes', 'Archive the old build notes'];
const seedPlan = String.raw`
import sys, json
from plans import service
owner = sys.argv[1]
titles = json.loads(sys.argv[2])
from infra.database import get_db
db = get_db(); p = service.ensure_plan('thread', owner, db=db); db.commit()
for title in titles:
    service.add_node(p.id, kind='task', title=title, acceptance_criteria='done', db=db)
db.commit()
`;

test('Plan view neighbour: Later group open', async ({ page, request }) => {
	test.setTimeout(240_000);
	if (OUT) fs.mkdirSync(OUT, { recursive: true });
	const title = 'Release plan';
	const owner = await createSession(request, title);
	const options = { cwd: path.resolve('..', 'backend'), env: { ...process.env, PYTHONPATH: path.resolve('..', 'backend'), CORSIA_TEST_MODE: '1', CORSIA_WORKSPACE: process.env.CORSIA_E2E_WORKSPACE!, CORSIA_STATE_DIR: process.env.CORSIA_E2E_STATE_DIR! }, encoding: 'utf8' as const };
	execFileSync(process.env.CORSIA_E2E_BACKEND_PYTHON!, ['-c', seedPlan, owner, JSON.stringify(PLAN_TASKS)], options);
	for (const width of [1440, 393]) {
		// The seeded plan has no task below the cut, so mark the last three as Later in the operator read.
		await page.unroute('**/api/plans/operator/threads/**').catch(() => {});
		await page.route('**/api/plans/operator/threads/**', async (route) => {
			const res = await route.fetch();
			const body = await res.text();
			let json: unknown;
			try { json = JSON.parse(body); } catch { return route.fulfill({ response: res, body }); }
			const mark = (v: unknown): void => {
				if (Array.isArray(v)) v.forEach(mark);
				else if (v && typeof v === 'object') {
					const o = v as Record<string, unknown>;
					if (typeof o.title === 'string' && PLAN_TASKS.slice(-3).includes(o.title)) o.later = true;
					Object.values(o).forEach(mark);
				}
			};
			mark(json);
			await route.fulfill({ response: res, json });
		});
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light' });
		await setDebugVersionOverlay(request, false);
		await injectMessage(request, owner, { role: 'user', content: 'Please work on this plan.' }, TEST_TOKEN);
		await loadPastFirstRunLanding(page, () => openAppByUrl(page), { lands: true });
		if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
		await page.locator('.thread-item').filter({ hasText: title }).first().click();
		if (width === 393) await page.getByRole('button', { name: /Open plan/ }).click();
		await page.locator('.plan-tree').waitFor();
		await page.waitForTimeout(1500);
		await expect(async () => {
			const t = page.getByRole('button', { name: /later tasks/ }).first();
			await t.click({ timeout: 3000 });
			await expect(page.getByRole('button', { name: /later tasks/ }).first()).toHaveAttribute('aria-expanded', 'true', { timeout: 1500 });
		}).toPass({ timeout: 40000 });
		await page.getByText(PLAN_TASKS[PLAN_TASKS.length - 1], { exact: true }).scrollIntoViewIfNeeded();
		await page.mouse.move(0, 0);
		await page.waitForTimeout(600);
		const file = `neighbour-plan-later-open-${width}-light`;
		boxes[file] = { group: await box(page.locator('.scheduled-row')), laterRow: await box(page.locator('.scheduled-row ~ .tree-row').first()) };
		if (OUT) {
			// Cropped to the Plan panel (1440) or the drawer (393).
			const clip = width === 1440 ? { x: 1128, y: 0, width: 312, height: 900 } : { x: 8, y: 153, width: 377, height: 699 };
			await page.screenshot({ path: path.join(OUT, `${file}.png`), animations: 'disabled', clip });
			fs.writeFileSync(path.join(OUT, 'boxes-neighbour.json'), JSON.stringify(boxes, null, 1));
		}
	}
});

// ── UI review round 2: each finding of round 1 shown or measured. Results go to LATER_OUT/r2.json. ──
const QUEUE = /\/api\/attention\/queue\?(.*&)?view=activity/;
const R2: Record<string, unknown> = {};
const saveR2 = () => {
	if (!OUT) return;
	const file = path.join(OUT, 'r2.json');
	const had = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
	fs.writeFileSync(file, JSON.stringify({ ...had, ...R2 }, null, 1));
};
const focusNow = (page: Page) => page.evaluate(() => {
	const a = document.activeElement as HTMLElement | null;
	return a ? { tag: a.tagName, label: (a.getAttribute('aria-label') ?? a.textContent ?? '').trim().slice(0, 50), row: a.hasAttribute('data-activity-row') } : null;
});
const rect = (l: Locator) => l.first().evaluate((e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right) }; });
const asideOf = (page: Page, n: number) => rows(page).nth(n).locator('xpath=following-sibling::button[contains(@class,"set-aside")]');
/** A file change in the workspace: the app's artifacts_changed event, after which Activity re-reads its list. */
async function nudge(request: APIRequestContext, w: World) {
	const tree = await request.get(`/api/files/tree?token=${tok()}`);
	const root = ((await tree.json()).roots as Array<{ kind: string; path: string }>).find((r) => r.kind === 'workspace')!.path;
	const res = await request.put(`/api/files/content?token=${tok()}`, { data: { path: path.join(root, `arrive-${Date.now().toString(36)}.md`), thread_id: w.threads['Agent Substrate'], create: true, text: '# New\n' } });
	return res.status();
}

test('Activity Today / Later: r2 desktop', async ({ page, request }) => {
	test.setTimeout(400_000);
	if (OUT) fs.mkdirSync(OUT, { recursive: true });
	const w = await seedWorld(request);
	await openAppPastLanding(page);
	const k = kit(page, request, w);
	k.set({ width: 1440, scheme: 'light' });

	// F1: the row control never covers the title or the age.
	await k.fresh('main', 8);
	const f1: unknown[] = [];
	for (const n of [1, 2, 3, 6, 7]) {
		await rows(page).nth(n).hover();
		f1.push({ row: n, title: await rect(rows(page).nth(n).locator('strong')), tail: await rect(rows(page).nth(n).locator('.tail')).catch(() => null), button: await rect(asideOf(page, n)) });
	}
	R2.f1 = f1;
	await rows(page).nth(6).hover();
	await k.shot('r2-hover-row');

	// F8: the pane-head control is the header's 36 px icon button, 14 px from its neighbours.
	R2.f8 = await page.locator('.end-controls button, [data-document-bar-tools] button').evaluateAll((els) => els.map((e) => {
		const r = e.getBoundingClientRect(); return { what: (e.getAttribute('aria-label') ?? '').slice(0, 30), x: Math.round(r.x), w: Math.round(r.width), h: Math.round(r.height) };
	}));

	// F12: dated choices show their day.
	await rows(page).nth(2).hover();
	await asideOf(page, 2).click();
	await expect(page.getByRole('menu')).toBeVisible();
	await page.waitForTimeout(400);
	R2.f12 = await page.getByRole('menuitem').allInnerTexts();
	await k.shot('r2-row-menu-dates', { menu: page.getByRole('menu') });
	await page.keyboard.press('Escape');

	// F3: by keyboard, a choice leaves focus on the row that takes the chosen row's place.
	await k.fresh('main', 8);
	await rows(page).nth(2).focus();
	await page.keyboard.press('Tab');
	R2.f3_onButton = await focusNow(page);
	await page.keyboard.press('Enter');
	await expect(page.getByRole('menu')).toBeVisible();
	await page.keyboard.press('ArrowDown');
	await page.keyboard.press('Enter');
	await page.waitForTimeout(900);
	R2.f3_after = await focusNow(page);
	R2.f3_rows = await rows(page).count();
	await k.shot('r2-after-keyboard-choice');

	// Shift+F10 on a row opens the same menu (the app's row-menu keys); Escape gives focus back to the row.
	await rows(page).nth(1).focus();
	await page.keyboard.press('Shift+F10');
	R2.shiftF10 = { menu: await page.getByRole('menu').count() };
	await page.keyboard.press('Escape');
	R2.shiftF10_escape = await focusNow(page);

	// F2 / F11 on a computer: setting aside the open item moves on to the next, with one line and Undo.
	await k.fresh('main', 8);
	const firstTitle = (await rows(page).nth(0).locator('strong').innerText()).trim();
	await page.locator('.h-aside button, .strip-aside button').first().click();
	await page.getByRole('menuitem', { name: /^Tomorrow/ }).click();
	await page.waitForTimeout(900);
	R2.f2_desktop = {
		was: firstTitle,
		openNow: (await page.locator('[data-activity-row][aria-current="true"] strong').innerText().catch(() => '')).trim(),
		toast: await page.getByText(/^Set aside until /).first().innerText().catch(() => null),
		focus: await focusNow(page),
		rows: await rows(page).count(),
	};
	await k.shot('r2-after-pane-choice');
	await page.getByRole('button', { name: 'Undo' }).click();
	await page.waitForTimeout(900);
	R2.f11_undo = { rows: await rows(page).count(), tab: (await page.getByRole('tab', { name: /Your tasks/ }).innerText()).trim() };
	await k.shot('r2-after-undo');

	// F5: a menu open on a row stays with its row when a new ask arrives above it.
	await k.fresh('main', 8);
	await rows(page).nth(5).hover();
	await asideOf(page, 5).click();
	await expect(page.getByRole('menu')).toBeVisible();
	await page.waitForTimeout(400);
	const before = { menu: await rect(page.getByRole('menu')), button: await rect(asideOf(page, 5)) };
	const extra = build(w, 'main') as { items: unknown[]; count: number };
	const newAsk = ask(w, 'task', 'Send the signed lease to the landlord today.', 'Agent Substrate', 0.2, { section: 'today' }, 1, 'Holds up the move.');
	const arrival = (route: import('@playwright/test').Route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...extra, count: extra.count + 1, items: [newAsk, ...extra.items] }) });
	await page.route(QUEUE, arrival);
	const put = await nudge(request, w);
	await expect(rows(page)).toHaveCount(9, { timeout: 10_000 }).catch(() => {});
	await page.waitForTimeout(600);
	R2.f5 = { put, rows: await rows(page).count(), before, after: { menu: await rect(page.getByRole('menu')).catch(() => null), button: await rect(asideOf(page, 6)).catch(() => null) } };
	await k.shot('r2-arrival-menu-open', { menu: page.getByRole('menu') });
	await page.keyboard.press('Escape');
	await page.unroute(QUEUE, arrival);

	// F14: a Later row's reason wraps to two lines at most.
	await k.fresh('main', 8);
	await page.getByRole('button', { name: /^Show \d+ later items$/ }).click();
	await page.waitForTimeout(900);
	const long = rows(page).filter({ hasText: REASON_300.slice(0, 40) });
	await long.scrollIntoViewIfNeeded();
	R2.f14 = await long.locator('.why').evaluate((e) => ({ h: Math.round(e.getBoundingClientRect().height), lh: parseFloat(getComputedStyle(e).lineHeight) })).catch(() => null);
	await page.mouse.move(700, 880);
	await k.shot('r2-later-reason-wrap', { row: long });

	// F17: Today empty: the pane says so.
	await k.fresh('todayEmpty', 0);
	R2.f17 = await page.locator('.nothing').innerText().catch(() => null);
	await k.shot('r2-today-empty-pane');
	saveR2();
});

test.describe('phone', () => {
	test.use({ hasTouch: true });
	test('Activity Today / Later: r2 phone', async ({ page, request }) => {
		test.setTimeout(400_000);
		if (OUT) fs.mkdirSync(OUT, { recursive: true });
		const w = await seedWorld(request);
		await openAppPastLanding(page);
		const k = kit(page, request, w);
		k.set({ width: 393, scheme: 'light' });
		const cdp = await page.context().newCDPSession(page);
		async function longPress(l: Locator) {
			const b = (await l.boundingBox())!;
			const x = Math.round(b.x + b.width / 2), y = Math.round(b.y + b.height / 2);
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
			await page.waitForTimeout(700);
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
		}

		// F7: a long-press on a list row opens its set-aside menu; F6: items keep 44 px once the menu has settled.
		await k.fresh('main', 8);
		await longPress(rows(page).nth(2));
		await expect(page.getByRole('menu')).toBeVisible();
		await page.waitForTimeout(500);
		R2.f7 = { menu: await page.getByRole('menu').count(), stillList: await rows(page).count(), pane: await page.locator('.pane-col').isVisible().catch(() => false) };
		R2.f6 = await page.getByRole('menuitem').evaluateAll((els) => els.map((e) => ({ t: (e.textContent ?? '').trim().slice(0, 30), h: Math.round(e.getBoundingClientRect().height * 10) / 10 })));
		await k.shot('r2-long-press-menu', { menu: page.getByRole('menu') });
		await page.getByRole('menuitem', { name: /^Tomorrow/ }).click();
		await page.waitForTimeout(900);
		R2.f7_after = { rows: await rows(page).count(), toast: await page.getByText(/^Set aside until /).first().innerText().catch(() => null) };
		await k.shot('r2-long-press-after');

		// F2 on a phone: setting aside the open item moves on to the next item, with one line and Undo.
		await k.fresh('main', 8);
		await rows(page).nth(2).click();
		await expect(page.locator('.h-aside button, .strip-aside button').first()).toBeVisible({ timeout: 20_000 });
		const head = () => page.locator('.pane-col h1, .pane-col h2').first().innerText().catch(() => '');
		const was = (await head()).trim();
		await page.locator('.h-aside button, .strip-aside button').first().click();
		await page.getByRole('menuitem', { name: /^Tomorrow/ }).click();
		await page.waitForTimeout(1200);
		R2.f2_phone = { was, now: (await head()).trim(), toast: await page.getByText(/^Set aside until /).first().innerText().catch(() => null), paneHead: await rect(page.locator('.h-aside button, .strip-aside button')).catch(() => null) };
		await k.shot('r2-phone-after-pane-choice');

		// F9: a Later row opened on a phone.
		await k.fresh('main', 8);
		await page.getByRole('button', { name: /^Show \d+ later items$/ }).click();
		await page.waitForTimeout(900);
		const laterRow = rows(page).nth(9);
		await laterRow.scrollIntoViewIfNeeded();
		await laterRow.click();
		await page.waitForTimeout(900);
		R2.f9_laterTap = { pane: await page.locator('.pane-col').isVisible().catch(() => false), headButton: await page.locator('.h-aside button, .strip-aside button').count() };
		await k.shot('r2-phone-later-item-open');

		// F9: Pick a day with the keyboard up (the visual viewport a 336 px keyboard leaves on an 852 px phone).
		await page.locator('.h-aside button, .strip-aside button').first().click();
		await page.getByRole('menuitem', { name: /^Pick a day/ }).click();
		await expect(page.locator('[data-popover] input[type="date"]')).toBeVisible();
		await k.shot('r2-phone-pick-a-day');
		await page.setViewportSize({ width: 393, height: 516 });
		await page.waitForTimeout(600);
		R2.f9_keyboard = { popover: await rect(page.locator('[data-popover]')), input: await rect(page.locator('[data-popover] input[type="date"]')), button: await rect(page.getByRole('button', { name: 'Set aside', exact: true })), viewportH: 516 };
		if (OUT) await page.screenshot({ path: path.join(OUT, 'r2-pick-a-day-keyboard-393-light.png'), animations: 'disabled' });
		saveR2();
	});
});

// F10: Later opening and closing, and a choice leaving Today, recorded at 1440 light.
test('Activity Today / Later: r2 motion', async ({ page: first, browser, request }) => {
	test.setTimeout(240_000);
	if (!OUT) return;
	await openAppPastLanding(first);
	const storageState = await first.context().storageState();
	const context = await browser.newContext({ storageState, baseURL: test.info().project.use.baseURL, viewport: { width: 1440, height: 900 }, recordVideo: { dir: path.join(OUT, 'video'), size: { width: 1440, height: 900 } }, timezoneId: 'America/Los_Angeles', locale: 'en-US' });
	const page = await context.newPage();
	const w = await seedWorld(request);
	const k = kit(page, request, w);
	await k.fresh('main', 8);
	await page.waitForTimeout(800);
	// In-page record of the first Later rows (height, opacity, running animations) on every frame of the open, so the
	// video's frames can be checked against what the page drew.
	await page.evaluate(() => {
		const out: unknown[] = [];
		(window as unknown as { __probe: unknown[] }).__probe = out;
		const t0 = performance.now();
		const f = () => {
			const later = [...document.querySelectorAll('li.row')].filter((r) => !r.classList.contains('later-group')).slice(8, 11) as HTMLElement[];
			out.push([Math.round(performance.now() - t0), document.querySelectorAll('li.row').length, later.map((r) => [Math.round(r.getBoundingClientRect().height), Number(getComputedStyle(r).opacity).toFixed(2), r.getAnimations().length])]);
			if (performance.now() - t0 < 2000) requestAnimationFrame(f);
		};
		requestAnimationFrame(f);
	});
	await page.getByRole('button', { name: /^Show \d+ later items$/ }).click();
	await page.waitForTimeout(1500);
	fs.writeFileSync(path.join(OUT, 'r3-motion-probe.json'), JSON.stringify(await page.evaluate(() => (window as unknown as { __probe: unknown[] }).__probe)));
	await page.getByRole('button', { name: 'Collapse later items' }).click();
	await page.waitForTimeout(1500);
	await rows(page).nth(3).hover();
	await asideOf(page, 3).click();
	await page.getByRole('menuitem', { name: /^Tomorrow/ }).click();
	await page.waitForTimeout(1500);
	const video = page.video();
	await context.close();
	if (video) await video.saveAs(path.join(OUT, 'r2-motion-1440-light.webm'));
});

// Opus check F12: Later opening and closing at phone width, and with reduced motion at both widths.
for (const v of [
	{ name: '393', width: 393, height: 852, reducedMotion: 'no-preference' as const },
	{ name: '1440-reduced', width: 1440, height: 900, reducedMotion: 'reduce' as const },
	{ name: '393-reduced', width: 393, height: 852, reducedMotion: 'reduce' as const },
]) {
	test(`Activity Today / Later: r4 motion ${v.name}`, async ({ page: first, browser, request }) => {
		test.setTimeout(240_000);
		if (!OUT) return;
		await openAppPastLanding(first);
		const storageState = await first.context().storageState();
		const context = await browser.newContext({ storageState, baseURL: test.info().project.use.baseURL, viewport: { width: v.width, height: v.height }, reducedMotion: v.reducedMotion, recordVideo: { dir: path.join(OUT, 'video'), size: { width: v.width, height: v.height } }, timezoneId: 'America/Los_Angeles', locale: 'en-US' });
		const page = await context.newPage();
		const w = await seedWorld(request);
		const k = kit(page, request, w);
		k.set({ width: v.width, scheme: 'light' });
		await k.fresh('main', 8);
		await page.waitForTimeout(800);
		const probe = async (label: string) => {
			await page.evaluate(() => {
				const out: unknown[] = [];
				(window as unknown as { __probe: unknown[] }).__probe = out;
				const t0 = performance.now();
				const f = () => {
					const later = [...document.querySelectorAll('li.row')].filter((r) => !r.classList.contains('later-group')).slice(8, 11) as HTMLElement[];
					out.push([Math.round(performance.now() - t0), document.querySelectorAll('li.row').length, later.map((r) => [Math.round(r.getBoundingClientRect().height), Number(getComputedStyle(r).opacity).toFixed(2), r.getAnimations().length])]);
					if (performance.now() - t0 < 1500) requestAnimationFrame(f);
				};
				requestAnimationFrame(f);
			});
			return label;
		};
		await probe('open');
		await page.getByRole('button', { name: /^Show \d+ later items$/ }).click();
		await page.waitForTimeout(1500);
		const opened = await page.evaluate(() => (window as unknown as { __probe: unknown[] }).__probe);
		await page.screenshot({ path: path.join(OUT, `r4-later-open-${v.name}-light.png`) });
		await probe('close');
		await page.getByRole('button', { name: 'Collapse later items' }).click();
		await page.waitForTimeout(1500);
		const closed = await page.evaluate(() => (window as unknown as { __probe: unknown[] }).__probe);
		fs.writeFileSync(path.join(OUT, `r4-motion-probe-${v.name}.json`), JSON.stringify({ opened, closed }));
		const video = page.video();
		await context.close();
		if (video) await video.saveAs(path.join(OUT, `r4-motion-${v.name}-light.webm`));
	});
}

// Probe: what the first Later rows do, frame by frame, as Later opens (1440, light).
test('Activity Today / Later: r3 open probe', async ({ page, request }) => {
	test.setTimeout(200_000);
	const w = await seedWorld(request);
	await openAppPastLanding(page);
	const k = kit(page, request, w);
	k.set({ width: 1440, scheme: 'light' });
	await k.fresh('main', 8);
	await page.evaluate(() => {
		const out: unknown[] = [];
		(window as unknown as { __probe: unknown[] }).__probe = out;
		const t0 = performance.now();
		const f = () => {
			const rows = [...document.querySelectorAll('li.row')].slice(9, 12) as HTMLElement[];
			out.push([Math.round(performance.now() - t0), document.querySelectorAll('[data-activity-row]').length,
				rows.map((r) => [Math.round(r.getBoundingClientRect().height), Number(getComputedStyle(r).opacity).toFixed(2), r.getAnimations().length])]);
			if (performance.now() - t0 < 2500) requestAnimationFrame(f);
		};
		requestAnimationFrame(f);
	});
	await page.waitForTimeout(300);
	await page.getByRole('button', { name: /^Show \d+ later items$/ }).click();
	await page.waitForTimeout(1500);
	const probe = await page.evaluate(() => (window as unknown as { __probe: unknown[] }).__probe);
	if (OUT) fs.writeFileSync(path.join(OUT, 'r3-open-probe.json'), JSON.stringify(probe));
});
