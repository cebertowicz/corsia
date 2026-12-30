import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { e2eModel, loginByUrl, TEST_TOKEN } from './corsia';
import { isolatedDb, setDebugVersionOverlay } from './heldComments';
import { seedMockResponses } from './mock';
import type { About, Counts, ListId, Page as Page_, Point, Source } from '../../src/lib/components/correctedPoints';
import { groupsOf, narrowed, overviewBody, overviewLists, trendBody, type Lists } from './corrected-overview-fixture';
import { PURCHASING, RESEARCH, sampleAgentId, SCHEDULING, STANDARD, type Item } from './corrected-overview-sample';
import { agentsBody, mockAveragePeriods, mockCostBody, mockPeriod, selectProjectScope, sizeCoverage } from './measurement-fixture';

// Review frames for the read-only "Mistakes you corrected" section. The section's read does not exist in the
// backend, so it is served here; the content is made up from ordinary work.

export const PROJECT = 'Website relaunch';
export const AGENT = 'Research agent';
export const WRITER = 'Correspondence agent';
type Doc = { artifact_id: string; path: string; title: string; comment_id?: string };
type Said = { id: string; seq: number };
type Target = { thread_id: string; node_id: string; step_id: string | null; step_title?: string | null };
export type Seeded = { project: { id: string; name: string }; threadId: string; writerThreadId: string; subagentThreadId: string; letter: Doc; quotes: Doc; said: Record<string, Said>; tasks: Record<string, Target>; standard: string; outside: string; sampleFiles: Record<string, string> };
/** What the person wrote to the agent: the correction a return from the chat shows. */
export const CORRECTING = 'She signs as Sam Ortega. Use the name a client signs with, not the one on the account.';
/** What the person wrote in the research chat. */
export const RESEARCH_CORRECTING = 'Put the date beside each source. I can’t tell which of these are current.';
/** Later work in the same chat, so the correction is well above its end and on an earlier page. */
const LATER: [string, string][] = [
	['Please draft the note to the print shop about the brochures.', 'The note is drafted. It asks for 200 copies on the heavier paper and gives Thursday as the pickup day.'],
	['Can you thank the caterer for the change of menu?', 'Done. The reply thanks them, confirms 40 lunches and asks for the ingredients list.'],
	['Write to the building manager about the side entrance.', 'The letter asks for the side entrance to be open from eight on delivery days and names who will sign.'],
	['The florist sent a new price. Please answer them.', 'I answered that the new price is fine and asked for the invoice with the order number on it.'],
	['Remind the courier that the storeroom moves next week.', 'The reminder gives the new room, the floor and the phone number to call on arrival.'],
];
/** What the person wrote on the letter. */
export const COMMENT = 'Open with Sam, the name she signs with. And this is the price from their first offer.';

const LETTER_TEXT = [
	'# Q3 supplier letter', '',
	'Dear Samantha Ortega,', '',
	'Thank you for the revised quote for the autumn order. We would like to go ahead with the delivery dates you proposed.', '',
	'Please confirm that the price includes delivery and tax, and tell us by Friday if any line has changed.', '',
	'We expect to place the order in two parts. The first covers the items we need before the end of the month, and the second follows once the storeroom has been cleared.', '',
	'For the first part, please send everything in one delivery to the side entrance on a weekday morning. Someone will be there from eight to sign for it and count the boxes.', '',
	'For the second part, we can be more flexible. Any day that suits your driver is fine, as long as you tell us two days ahead so that we can make room.', '',
	'If an item is out of stock, please say so before you send a substitute. We would rather wait a week than receive something we then have to return.', '',
	'Your invoice can follow the delivery. Please quote the order number on it and list each line as it appears in your quote, so that the two can be matched.', '',
	'With thanks,', 'The purchasing team', '',
].join('\n');

const STANDARD_TEXT = [
	'# Letters to clients and suppliers', '',
	'## Who the letter greets', '',
	'Use the name the person signs with. The name on the account is often a different one.', '',
	'## Prices', '',
	'Quote the newest offer, and give its date.', '',
].join('\n');

/** The finished work the points name, and where the server says each opens. */
function seedTasks(...threads: string[]): Record<string, Target> {
	const { CORSIA_E2E_BACKEND_PYTHON: python, CORSIA_E2E_WORKSPACE: workspace, CORSIA_E2E_STATE_DIR: state } = process.env;
	if (!python || !workspace || !state || process.env.CORSIA_E2E_MOCK !== '1') throw new Error('Disposable e2e-local state required');
	const said = execFileSync(python, ['frontend/e2e/support/corrected-mistakes-plans.py', ...threads], {
		cwd: path.resolve('..'), encoding: 'utf8',
		env: { ...process.env, PYTHONPATH: 'backend', CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1', CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state },
	});
	return JSON.parse(said.trim().split('\n').pop()!);
}

export async function seedScope(request: APIRequestContext): Promise<Seeded> {
	await setDebugVersionOverlay(request, false);
	const created = await request.post('/api/projects', {
		params: { token: TEST_TOKEN },
		data: { name: PROJECT, description: 'Rebuild of the public website', status: 'active', accent_color: '#4a78c2' },
	});
	expect(created.ok()).toBeTruthy();
	const listed = await (await request.get('/api/projects', { params: { token: TEST_TOKEN, status: 'active' } })).json();
	const project = listed.projects.find((item: { name: string }) => item.name === PROJECT);
	expect(project).toBeTruthy();
	const agent = async (title: string, responsibility: string) => {
		const thread = await request.post('/api/threads', { params: { token: TEST_TOKEN }, data: { title, project_id: project.id, model: e2eModel() } });
		expect(thread.ok()).toBeTruthy();
		const { thread_id: id } = await thread.json();
		const promoted = await request.patch(`/api/agents/${id}`, { params: { token: TEST_TOKEN }, data: { responsibility, active: true } });
		expect(promoted.ok()).toBeTruthy();
		return id as string;
	};
	const writerThreadId = await agent(WRITER, 'Letters to clients and suppliers');
	const threadId = await agent(AGENT, 'Price comparisons and research notes');

	// Inside the project's folder: a project's chat cannot open a file from elsewhere.
	const tree = await (await request.get('/api/files/tree', { params: { token: TEST_TOKEN, project_id: project.id } })).json();
	const roots: Array<{ kind: string; path: string }> = tree.roots ?? [];
	const root = roots[0].path;
	const document = async (file: string, title: string, text: string): Promise<Doc> => {
		const full = path.join(root, file);
		fs.mkdirSync(path.dirname(full), { recursive: true });
		fs.writeFileSync(full, text);
		const registered = await request.post('/api/files/register', { params: { token: TEST_TOKEN }, data: { path: full, thread_id: writerThreadId } });
		expect(registered.ok(), await registered.text()).toBeTruthy();
		return { artifact_id: (await registered.json()).artifact.id as string, path: full, title };
	};
	const letter = await document('letters/q3-supplier-letter.md', 'Q3 supplier letter', LETTER_TEXT);
	const quotes = await document('purchasing/quote-comparison.md', 'Quote comparison', '# Quote comparison\n\nThree quotes for the autumn order, with delivery and tax.\n');

	// The instruction file the agent wrote in, named as the server names it: from the workspace's own folder.
	const everywhere = await (await request.get('/api/files/tree', { params: { token: TEST_TOKEN } })).json();
	const workspace = (everywhere.roots as typeof roots).find((item) => item.kind === 'workspace')!.path;
	const write = (file: string, text: string) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, text); };
	const sampleFiles = Object.fromEntries(Object.entries({
		[STANDARD.path]: STANDARD_TEXT,
		[SCHEDULING.path]: '# Visit scheduling\n\nCheck for overlapping visits, current opening hours and holiday closures before setting a rota.\n',
		[PURCHASING.path]: '# Quote comparison\n\nInclude delivery and tax in every total. Count sample packs separately from the order.\n',
		[RESEARCH.path]: '# Research reports\n\nCheck the page count before filing and name the source for each figure.\n',
		[STOCK.path]: '# Stock reports\n\nInclude returns for each store in its stock report.\n',
		[WORKFLOW]: '# Venue booking workflow\n\nCheck the room list and the venue terms before confirming a room or inviting guests.\n',
		[LESSON]: '# Work review lessons\n\nCheck venue terms before committing a booking. When rounding a report, check the rules for totals.\n',
	}).map(([file, text]) => {
		const full = path.join(root, file);
		write(full, text);
		return [file, path.relative(workspace, full)];
	}));
	const standard = sampleFiles[STANDARD.path];
	// And one this project's chats may not show.
	const outside = 'standards/every-project.md';
	write(path.join(workspace, outside), '# Every project\n');

	// The person's comment on the letter, delivered to the agent as it would be.
	await seedMockResponses(request, [{ content: 'I will open the letter with Sam.' }]);
	const at = LETTER_TEXT.indexOf('Samantha Ortega');
	const commented = await request.post(`/api/artifacts/${letter.artifact_id}/comments`, {
		params: { token: TEST_TOKEN }, data: { body: COMMENT, anchor_text: 'Samantha Ortega', from_off: at, to_off: at + 'Samantha Ortega'.length, delivery_policy: 'immediate' },
	});
	expect(commented.ok(), await commented.text()).toBeTruthy();
	letter.comment_id = (await commented.json()).comment.id as string;
	await expect.poll(async () => JSON.stringify(await (await request.get(`/api/threads/${writerThreadId}/messages`, { params: { token: TEST_TOKEN } })).json()), { timeout: 30_000 })
		.toContain('I will open the letter with Sam.');
	// The disposable account's name is a test word; the comment and its task carry a made-up person's instead.
	isolatedDb([
		'assert connection.execute("UPDATE doc_comments SET author=? WHERE author=?", ("Alex", "e2e")).rowcount >= 1',
		'assert connection.execute("UPDATE plan_nodes SET title=replace(title, ?, ?) WHERE title LIKE ?", ("e2e left", "Alex left", "e2e left%")).rowcount >= 1',
	]);

	// The chats the corrections were made in, newest last.
	const say = async (thread: string, role: string, content: string) => {
		const sent = await request.post('/api/test/inject-message', { params: { token: TEST_TOKEN }, data: { thread_id: thread, message: { role, content } } });
		expect(sent.ok(), await sent.text()).toBeTruthy();
	};
	const said: Record<string, Said> = {};
	const correct = async (thread: string, before: string, text: string, after: string) => {
		await say(thread, 'assistant', before);
		await say(thread, 'user', text);
		await say(thread, 'assistant', after);
		const { messages } = await (await request.get(`/api/threads/${thread}/messages`, { params: { token: TEST_TOKEN } })).json();
		const { id, seq } = messages.find((item: { content: unknown }) => JSON.stringify(item.content).includes(text));
		expect(typeof seq).toBe('number');
		said[thread] = { id, seq };
	};
	await correct(writerThreadId, 'I drafted the letter to our supplier contact. It opens with “Dear Samantha Ortega”, the name on the account.', CORRECTING, 'Changed the greeting to “Dear Sam Ortega”. The letter is ready for you to check.');
	await correct(threadId, 'The research note is ready. It lists six sources on delivery times.', RESEARCH_CORRECTING, 'Each source now has its publication date beside it. Two of the six are from this year.');
	for (let round = 0; round < 7; round++) for (const [ask, answer] of LATER) {
		await say(writerThreadId, 'user', ask);
		await say(writerThreadId, 'assistant', answer);
	}
	const helper = await request.post('/api/threads', { params: { token: TEST_TOKEN }, data: { title: 'Source checks', project_id: project.id, model: e2eModel() } });
	expect(helper.ok()).toBeTruthy();
	const { thread_id: subagentThreadId } = await helper.json();
	const tasks = seedTasks(writerThreadId, threadId, subagentThreadId);
	return { project, threadId, writerThreadId, subagentThreadId, letter, quotes, said, tasks, standard, outside, sampleFiles };
}

/** Leaves the subagent in a project of its own, as it is once its parent's chat has been moved to another one. */
export async function leaveSubagentBehind(request: APIRequestContext, seeded: Seeded): Promise<void> {
	const created = await request.post('/api/projects', { params: { token: TEST_TOKEN }, data: { name: 'Supplier terms', description: 'Terms agreed with suppliers', status: 'active' } });
	expect(created.ok(), await created.text()).toBeTruthy();
	isolatedDb(['assert connection.execute("UPDATE threads SET project_id=? WHERE id=?", sys.argv[2:]).rowcount == 1'], (await created.json()).project.id, seeded.subagentThreadId);
}

// ---- the section's data ----

const day2 = (value: number) => `2026-12-${String(value).padStart(2, '0')}T17:20:00+00:00`;
const task = (title: string | null, step: string | null = null, extra: Partial<About> = {}): About => ({ task_id: `task-${title}`, title, step_id: step ? `step-${step}` : null, step_title: step, ...extra });

function made(id: string, date: number, agent: string, extra: Partial<Item> = {}): Item {
	return { subject_key: id, point: 1, made_at: day2(date), agent_id: sampleAgentId(agent), agent_name: agent, private: false, went_wrong: null, about: null, instruction_file: null, outcome: null, missed: !!extra.cause, ...extra };
}
const hidden = (id: string, date: number, agent: string, point: number | null = 1): Item => ({ subject_key: id, point, made_at: day2(date), agent_id: sampleAgentId(agent), agent_name: agent, private: true });
const STOCK = { path: 'standards/stock-reports.md', name: 'stock-reports.md' };
const WORKFLOW = 'workflows/venue-booking.md';
const LESSON = 'lessons/work-review.md';

const idealSorted = (): Item[] => [
	made('letters', 18, WRITER, { doc: 'letter', point: 1, points: 2, cause: 'not_followed', went_wrong: 'I opened with the name on the account and not the one the supplier signs with.', about: [task('Q3 supplier letter'), task('Q3 reminder letter')], instruction_file: STANDARD, outcome: 'instruction' }),
	made('letters', 18, WRITER, { doc: 'letter', point: 2, points: 2, cause: 'process_gap', went_wrong: 'I quoted the price from the first offer and not the revised one.', about: [task('Q3 reminder letter', 'Draft')], outcome: 'fixed' }),
	made('sources', 15, AGENT, { cause: 'rule_gap', went_wrong: 'I listed six sources without saying when each was published.', about: [task('Delivery times research')], outcome: null }),
	hidden('clinic', 12, AGENT),
	made('copy-me', 10, WRITER, { doc: 'quotes', about: [task('Quote comparison')], instruction_file: PURCHASING, outcome: 'instruction' }),
	made('early', 5, WRITER, { outcome: 'fixed' }),
];
const idealWaiting = (): Item[] => [
	made('w-greeting', 21, WRITER, { point: null }),
	made('w-quotes', 20, WRITER, { point: null, doc: 'quotes' }),
	made('w-dates', 19, AGENT, { point: null }),
];
const idealAside = (): Item[] => [made('blue', 16, WRITER)];

/** Every way a point can read: each ending, each place, each thing not known. */
const everyKind = (): Item[] => [
	...idealSorted(),
	made('k-lesson', 4, AGENT, { went_wrong: 'I gave prices without the delivery charge.', about: [task('Quote comparison', 'Compare')], outcome: 'lesson', instruction_file: { path: 'skills/price-comparison/SKILL.md', name: 'SKILL.md' } }),
	made('k-workflow', 4, WRITER, { source: { kind: 'decision_answer', external_id: 'none', title: 'Which venue for the spring event?' }, went_wrong: 'I booked before the deposit terms were checked.', about: [], outcome: 'workflow' }),
	made('k-watch', 3, AGENT, { source: { kind: 'chat_comment' }, went_wrong: 'I can’t tell which step dropped the second page.', about: [task('Meeting minutes')], outcome: 'watch' }),
	made('k-private', 3, WRITER, { went_wrong: 'I used the same opening line for every client.', about: [task('Welcome letters'), task(null, null, { private: true })], instruction_file: { path: null, name: null, private: true }, outcome: 'instruction' }),
	{ ...hidden('k-unnamed', 3, WRITER), agent_name: null },
	made('k-dropped', 3, AGENT, { went_wrong: 'I read the opening hours from an old page.', about: [task('Venue list', null, { plan_target: null })], outcome: 'dropped', outcome_reason: 'the page was right when I read it, and the venue changed its hours the next day.' }),
];
const LONG = 'When you asked for the change to the agreed schedule I wrote back with the new dates but did not say which other visits moved because of it or by how much, and I left out that two of them now fall on a public holiday, so the letter that went to you for checking could not have been sent as it stood without someone ringing every venue first.';
const longRows = (): Item[] => [
	made('long', 18, WRITER, { doc: 'letter', point: 12, points: 12, went_wrong: LONG, about: Array.from({ length: 9 }, (_, index) => task(`Community events venue booking and holiday closure checks, part ${index + 1}`, index % 2 ? 'Confirm with each venue' : null)), instruction_file: { path: 'standards/venues.md', name: 'Venue booking and holiday closure checks for community events standard' }, outcome: 'instruction' }),
	made('address', 17, 'Community events and neighborhood partnerships agent', { went_wrong: 'I took the hours from https://www.cityofexample.gov/departments/parks-and-recreation/facilities/community-centers/north-side/hours-and-holiday-closures-current-season without checking the date.', about: [task('Venue list')], instruction_file: { path: 'standards/departments/parks-and-recreation/facilities/community-centers/north-side/opening-hours.md', name: null }, outcome: 'instruction' }),
	made('decision', 16, WRITER, { source: { kind: 'decision_answer', external_id: 'none', title: 'Which of the four community centers should host the spring volunteer evening this year?' }, went_wrong: 'I booked before the deposit terms were checked.', about: [task('Venue list')], outcome: 'fixed' }),
];
const STORES = ['Northgate', 'Riverside', 'Hillcrest', 'Lakeview', 'Old Town', 'Westfield', 'Meadowbrook', 'Harbor', 'Cedar Park', 'Fairview'];
const manySorted = (count: number): Item[] => Array.from({ length: count }, (_, index) => {
	const store = STORES[index % STORES.length];
	if (index % 11 === 4) return hidden(`m-${index}`, 21 - Math.floor((index * 18) / count), AGENT);
	return made(`m-${index}`, 21 - Math.floor((index * 18) / count), index % 3 ? WRITER : AGENT, {
		doc: index % 4 === 1 ? 'letter' : undefined, went_wrong: `I left the returns out of the stock report for the ${store} store.`,
		about: index % 5 ? [task(`${store} stock report`)] : [], instruction_file: index % 2 ? STOCK : null, outcome: (['instruction', 'fixed', null] as const)[index % 3],
	});
});
const manyWaiting = (count: number): Item[] => Array.from({ length: count }, (_, index) => made(`mw-${index}`, 21 - Math.floor((index * 18) / count), index % 3 ? WRITER : AGENT, { point: null, doc: index % 4 === 1 ? 'quotes' : undefined }));

function listsFor(state: string): Lists {
	const overview = overviewLists(state);
	if (overview) return overview;
	const ideal: Lists = { waiting: idealWaiting(), sorted: idealSorted(), set_aside: idealAside() };
	if (state.startsWith('empty') || state === 'unasked') return { waiting: [], sorted: [], set_aside: [] };
	if (state === 'first') return { waiting: [made('w-greeting', 21, WRITER, { point: null })], sorted: [], set_aside: [] };
	if (state === 'one') return { waiting: idealWaiting().slice(0, 1), sorted: idealSorted().slice(2, 3), set_aside: idealAside() };
	if (state === 'kinds') return { ...ideal, sorted: everyKind() };
	if (state === 'long') return { ...ideal, sorted: longRows() };
	if (state === 'many') return { waiting: manyWaiting(240), sorted: manySorted(1000), set_aside: manyWaiting(12).map((item) => ({ ...item, point: 1 })) };
	if (state === 'agent') return { waiting: ideal.waiting.filter((item) => item.agent_name === AGENT), sorted: ideal.sorted.filter((item) => item.agent_name === AGENT), set_aside: [] };
	return ideal;
}

/** Each correction opens in the chat of the agent its row names, and on a document that exists. */
function placed(item: Item, seeded: Seeded): Point {
	const { doc, missed: _missed, cause: _cause, ...point } = item;
	const thread = item.agent_name === AGENT ? seeded.threadId : seeded.writerThreadId;
	const file = doc === 'letter' ? seeded.letter : doc === 'quotes' ? seeded.quotes : null;
	const source: Source = item.source ? { ...item.source, thread_id: thread }
		: file && item.private ? { kind: 'doc_comment', thread_id: thread, artifact_id: file.artifact_id, comment_id: file.comment_id }
		: file ? { kind: 'doc_comment', thread_id: thread, ...file }
		: { kind: 'message', thread_id: thread, message_id: seeded.said[thread].id, seq: seeded.said[thread].seq };
	if (point.private) {
		const { ending_file: _ending, ...privatePoint } = point;
		return { ...privatePoint, source };
	}
	// Work nothing was seeded for still reads as a link; what the walk presses is really there.
	const about = point.about?.map((named) => named.private || named.plan_target !== undefined ? named : {
		...named, plan_target: seeded.tasks[named.step_title ? `${named.title}/${named.step_title}` : named.title!] ?? { thread_id: thread, node_id: named.task_id, step_id: null },
	}) ?? null;
	const filePath = point.instruction_file?.path;
	const written = filePath && seeded.sampleFiles[filePath] ? { ...point.instruction_file!, path: seeded.sampleFiles[filePath] } : point.instruction_file;
	const endingPath = point.outcome === 'workflow' ? WORKFLOW : point.outcome === 'lesson' ? LESSON : null;
	const ending = endingPath && point.ending_file === undefined ? { ending_file: { path: seeded.sampleFiles[endingPath], name: path.basename(endingPath) } } : {};
	return { ...point, ...ending, source, about, instruction_file: written };
}
/** The counts reply of a test that answers the read itself: with the groups of that state's sorted rows. */
export const withGroups = (state: string, counts: Counts) => ({ ...counts, groups: groupsOf(listsFor(state).sorted) });
export function countsBody(state: string, lists: Lists = listsFor(state)): Counts {
	const recorded = lists.waiting.length + lists.sorted.length + lists.set_aside.length > 0;
	return {
		since: recorded ? (state === 'first' ? day2(21) : '2026-11-02T17:20:00+00:00') : null, waiting: lists.waiting.length, sorted_points: lists.sorted.length,
		sorted_corrections: new Set(lists.sorted.map((item) => item.subject_key)).size, set_aside: lists.set_aside.length, any_recorded: recorded || state === 'unasked',
	};
}
/** For the overview's states, an agent chosen in the walk narrows the sample to that agent's own points. */
function scoped(state: string, seeded: Seeded, url: URL): { lists: Lists; narrowedTo: string | null } {
	const lists = listsFor(state);
	const chosen = url.searchParams.get('agent');
	const name = chosen === seeded.threadId ? AGENT : chosen === seeded.writerThreadId ? WRITER : null;
	if (!state.startsWith('ov-') || !name) return { lists, narrowedTo: null };
	const theirs = (items: Item[]) => items.filter((item) => item.agent_name === name);
	return { lists: { waiting: theirs(lists.waiting), sorted: theirs(lists.sorted), set_aside: theirs(lists.set_aside) }, narrowedTo: name };
}
export function listBody(state: string, seeded: Seeded, url: URL): Page_ {
	const { lists } = scoped(state, seeded, url);
	const all: Item[] = narrowed(lists, url) ?? lists[url.searchParams.get('list') as ListId];
	const offset = Number(url.searchParams.get('offset'));
	const end = offset + Number(url.searchParams.get('limit'));
	return { items: all.slice(offset, end).map((item) => placed(item, seeded)), next_offset: end < all.length ? end : null };
}

// ---- the rest of the page ----

const day = (iso: string, plus: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + plus * 86_400_000).toISOString().slice(0, 10);
const LEVELS: Record<string, [number, number]> = {
	outcomes: [9, 4], active_hours_per_outcome: [0.3, 0.08], asks_per_outcome: [0.4, 0.1], took_recommendation_pct: [0.72, 0.06], answered_other_pct: [0.2, 0.04], answered_neither_pct: [0.08, 0.02],
	first_try_acceptance: [0.82, 0.05], rejections_per_outcome: [0.21, 0.05], fresh_tokens_per_outcome: [142_000, 18_000], estimated_human_hours_per_active_hour: [28, 5],
};

/** The shared fixtures answer for early October; these frames are read in late December, so their dates move with it. */
function current<T>(value: T): T {
	return JSON.parse(JSON.stringify(value), (_, item) => (typeof item === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(item) ? day(item, 77) : item));
}

function seriesBody(url: URL) {
	const grain = url.searchParams.get('grain');
	const period = current(mockPeriod(grain));
	const ids = url.searchParams.get('ids')?.split(',').filter(Boolean) ?? [];
	const days = Array.from({ length: 28 }, (_, index) => day(period.range.from, grain === 'weeks' ? index * 3 : index));
	const points = grain === 'weeks' ? Array.from({ length: 12 }, (_, index) => day(period.range.from, index * 7)) : days;
	const value = (id: string, index: number) => { const [mid, swing] = LEVELS[id] ?? [1, 0]; return Math.round((mid + swing * Math.sin(index * 1.7)) * 100) / 100; };
	return {
		period, average_periods: mockAveragePeriods(grain), definitions: [],
		windows: Object.fromEntries(ids.map((id) => [id, { latest: { value: value(id, 2), n: 58 }, previous: { value: value(id, 4), n: 51 } }])),
		rows: ids.flatMap((series) => points.map((date, index) => ({
			period: date, series, value: value(series, index), average: (LEVELS[series] ?? [1])[0], n: 24, proxy: false,
			partial: false, comparable: true, break: null, dimension: null, thin: false,
			...(series === 'estimated_human_hours_per_active_hour' ? { size: { ...sizeCoverage, data_start: '2026-10-05', comparability_before: null, comparable_reason: null } } : {}),
		}))),
	};
}

const measure = (value: number | null, numerator: number | null, n: number) => ({ value, numerator, n });
const workflow = (ref: string, name: string, owner: string, runs: number, first: number, corrections: number) => ({
	ref, name, owner: { id: ref, label: owner }, runs, history_runs: runs * 3, versions: 2, version: { id: `${ref}-2`, label: '2', started: '2026-12-03' }, verdict: null,
	measures: { first_try: measure(first, Math.round(runs * first), runs), corrections: measure(corrections, Math.round(runs * corrections), runs), gate_rounds: measure(1.4, Math.round(runs * 1.4), runs), cost: measure(0.62, 0.62 * runs, runs) },
	cost_partial: false,
});

function kpi(url: URL) {
	const tokens = (total: number) => ({ total: { value: total, unknown_records: 0 }, input: { value: total * 0.4, unknown_records: 0 }, cache_write: { value: total * 0.05, unknown_records: 0 }, cache_read: { value: total * 0.5, unknown_records: 0 }, output: { value: total * 0.05, unknown_records: 0 } });
	return { definition_version: 1, scope: { project: url.searchParams.get('project'), agent: null }, today: '2026-12-22', period: current(mockPeriod(url.searchParams.get('grain'))),
		kpi: { current: { start: '2026-12-21T07:00:00', end: '2026-12-22T07:00:00', from: '2026-12-14', to: '2026-12-20', tokens: tokens(8_400_000) }, previous: { start: '2026-12-20T07:00:00', end: '2026-12-21T07:00:00', from: '2026-12-07', to: '2026-12-13', tokens: tokens(7_900_000) } } };
}

/** For the frame on "too few to compare": the page's own words, "low n" and "new", on the neighbouring table. */
function thinAgents(body: ReturnType<typeof agentsBody>, state: string) {
	if (!/^ov-(19|20)-/.test(state)) return body;
	const [row] = body.rows;
	const cell = row.metrics.active_hours_per_outcome;
	const other = (name: string, hours: object) => ({ ...row, agent: { ...row.agent, id: name, name }, metrics: { ...row.metrics, active_hours_per_outcome: hours } });
	return { ...body, rows: [row, other(WRITER, { ...cell, value: null }), other('Scheduling agent', { ...cell, previous_value: null, previous_n: 4 })] as typeof body.rows };
}

/** What the server sends with a failed read. */
export const REFERENCE = 'K7M4QX';
export const FAILURE = { detail: 'Something went wrong in CORSIA. Try again.', reference: REFERENCE };

/**
 * Serves the section's read for `state`. With `around` (and unless the whole page is meant to be empty) it also serves
 * figures for the page's other sections, so this one is seen among them. `held` answers the section's read instead.
 */
export async function serveMeasurement(page: Page, seeded: Seeded, state: string, held?: () => Promise<{ status: number } | null>, around = true) {
	// The mock provider's model carries a test name; a person sees a real one in the chat a return lands on.
	await page.route('**/api/models**', async (route) => {
		const answer = await route.fetch();
		await route.fulfill({ response: answer, body: (await answer.text()).replaceAll('Mock Test Model', 'Claude Sonnet') });
	});
	let trendReads = 0;
	const opened = Date.now();
	await page.route('**/api/measurement/**', async (route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		if (path.endsWith('/corrected-mistakes/trend')) {
			if (state === 'loading' || state.startsWith('ov-loading')) return new Promise<void>(() => {});
			if (state === 'error' || state === 'ov-trend-failed') return route.fulfill({ status: 500, json: FAILURE });
			// Fails once and then never answers, so the line said before Retry is offered stays on screen.
			if (state === 'ov-trend-retrying') return ++trendReads > 1 ? new Promise<void>(() => {}) : route.fulfill({ status: 500, json: FAILURE });
			// Fails for its first seconds, whichever unit is asked for, and then answers.
			if (state === 'ov-trend-offered' && Date.now() - opened < 4_000) return route.fulfill({ status: 500, json: FAILURE });
			const { lists, narrowedTo } = scoped(state, seeded, url);
			return route.fulfill({ json: trendBody(narrowedTo && state !== 'ov-agent-late' ? 'ov-agent' : state, lists, url.searchParams.get('grain') === 'weeks' ? 'weeks' : 'days') });
		}
		if (path.endsWith('/corrected-mistakes/overview')) {
			if (state === 'loading' || state.startsWith('ov-loading')) return new Promise<void>(() => {});
			if (state === 'error') return route.fulfill({ status: 500, json: FAILURE });
			if (held) { const answer = await held(); if (answer) return route.fulfill({ status: answer.status, json: FAILURE }); }
			const { lists } = scoped(state, seeded, url);
			return route.fulfill({ json: overviewBody(countsBody(state, lists), lists, state, url.searchParams.get('grain')) });
		}
		if (path.endsWith('/corrected-mistakes/list')) {
			if (state === 'list-loading') return new Promise<void>(() => {});
			if (state === 'list-error' || (state === 'ov-group-failed' && url.searchParams.has('group'))) return route.fulfill({ status: 500, json: FAILURE });
			return route.fulfill({ json: listBody(state, seeded, url) });
		}
		// The line that points to Workflows is drawn only when that table has rows, so its states serve them even alone.
		if (state === 'empty-page' || (!around && !(state.startsWith('ov-workflows') && path.endsWith('/workflows')))) return route.continue();
		const grain = url.searchParams.get('grain');
		if (path.endsWith('/key-figures')) return route.fulfill({ json: kpi(url) });
		if (path.endsWith('/cost')) return route.fulfill({ json: current(mockCostBody(grain)) });
		if (path.endsWith('/agents')) return route.fulfill({ json: thinAgents(agentsBody(seeded.project, seeded.threadId, AGENT, url), state) });
		if (path.endsWith('/models')) return route.fulfill({ json: { rows: [], min_tasks: 14, token_shares: [], unmatched_failed_turns: 0, unresolved_token_share: 0, total_spend_usd: 0 } });
		if (path.endsWith('/where-to-look')) return route.continue();
		if (path.endsWith('/workflows')) {
			return route.fulfill({ json: { window: { from: '2026-12-14', to: '2026-12-20' }, coverage: { under_workflow: 41, all_tasks: 58 }, total: 3, offset: 0, next_offset: null, workflows: [
				workflow('client-letters', 'Client letters', 'Correspondence agent', 18, 0.83, 0.22),
				workflow('price-comparison', 'Supplier price comparison', 'Purchasing agent', 14, 0.79, 0.14),
				workflow('weekly-schedule', 'Weekly schedule', 'Scheduling agent', 9, 0.89, 0.11),
			] } });
		}
		if (url.searchParams.get('ids')) return route.fulfill({ json: seriesBody(url) });
		return route.continue();
	});
}

/** A live socket the offline state can drop and keep down. */
export async function droppableSocket(page: Page) {
	const sockets: { close: () => Promise<void> }[] = [];
	let down = false;
	await page.routeWebSocket(/\/ws(\?|$)/, (socket) => {
		if (down) { void socket.close(); return; }
		const server = socket.connectToServer();
		sockets.push(socket);
		server.onMessage((message) => socket.send(message));
		socket.onMessage((message) => server.send(message));
	});
	const drop = async () => { down = true; await Promise.all(sockets.map((socket) => socket.close())); };
	/** Lets the app's next attempt to connect through. */
	return Object.assign(drop, { restore: () => { down = false; } });
}

export const narrow = (page: Page) => (page.viewportSize()?.width ?? 0) <= 768;
export const section = (page: Page) => page.getByTestId('measurement-corrected-mistakes');

/** On a phone a document covers the chat, and its comments cover the document: closes both by their own buttons. */
export async function leaveDocument(page: Page) {
	const comments = page.getByRole('button', { name: 'Close comments', exact: true });
	if (await comments.isVisible()) { await comments.click(); await expect(comments).toHaveCount(0); }
	await page.locator('button.h-back-phone').click();
}
export async function openSidebarLink(page: Page) {
	if (narrow(page)) await page.getByRole('button', { name: /^Toggle sidebar/ }).click();
	await page.getByRole('link', { name: 'Measurement', exact: true }).click();
}

/** Opens Measurement and, for the states that need it, picks the project or agent. Waits for the section to settle. */
export async function enterMeasurement(page: Page, state: string) {
	await loginByUrl(page, { waitForComposer: false });
	await openSidebarLink(page);
	await expect(section(page)).toBeVisible({ timeout: 20_000 });
	// Three of the overview's states behave as the list's state of the same name, on the design's sample.
	const as = state.startsWith('ov-loading') ? 'loading' : state.replace(/^ov-(?=(agent|empty)$)/, '');
	if (as === 'empty-project') await selectProjectScope(page, PROJECT);
	if (as === 'agent' || as === 'empty-agent' || state === 'ov-agent-late') {
		await selectProjectScope(page, PROJECT);
		await page.getByRole('button', { name: /Showing:/ }).click();
		await page.getByRole('combobox', { name: 'Search projects and agents' }).fill(AGENT);
		await page.getByRole('option', { name: new RegExp(`^${AGENT}`) }).first().click();
	}
	const says: Record<string, string> = {
		error: 'Couldn’t load your corrections. Retry', empty: 'No corrections recorded.', 'empty-page': 'No corrections recorded.', 'empty-project': `No corrections recorded for ${PROJECT}.`,
		'empty-agent': `No corrections recorded for ${AGENT}.`, unasked: 'No agent has been asked to sort a correction.',
	};
	if (as === 'loading') await expect(page.getByRole('status', { name: 'Loading mistakes you corrected' })).toBeVisible();
	else await expect(section(page)).toContainText(says[as] ?? 'This counts the corrections CORSIA recognized.');
	// A change of project or agent reads again; the frame is of the settled screen.
	await expect(section(page).locator('.refreshing.on')).toHaveCount(0);
}

export const countButton = (page: Page, list: ListId) => section(page).locator(`button.count[data-opener="${list}"]`);
export const listItems = (page: Page, list: ListId) => section(page).locator(`[data-list="${list}"] li.point`);

/** The link to where a point was made, which every row has. */
export const madeLink = (row: Locator) => row.locator('.made button.link');
/** The link on a task's or a file's name under a point. */
export const nameLink = (page: Page, name: string) => section(page).locator('.name button.link').filter({ hasText: name }).first();

/** Presses a count and waits for its list. */
export async function openList(page: Page, list: ListId) {
	await countButton(page, list).click();
	await expect(countButton(page, list)).toHaveAttribute('aria-expanded', 'true');
	await expect(listItems(page, list).first()).toBeVisible();
}
export async function showAll(page: Page, list: ListId) {
	await section(page).locator(`[data-list="${list}"]`).getByRole('button', { name: /^Show all/ }).click();
	await expect(section(page).locator(`[data-list="${list}"]`).getByRole('button', { name: 'Show fewer' })).toBeVisible({ timeout: 60_000 });
}

/** Opens one listed point, then comes back by the sidebar. */
export async function openAndReturn(page: Page, list: ListId, index: number) {
	// Pressed while the list is still opening, a row is scrolled to inside it, and the frame would differ from run to run.
	await listItems(page, list).first().evaluate((row) => Promise.all(row.closest('.under')!.getAnimations({ subtree: true }).map((item) => item.finished.catch(() => undefined))));
	await madeLink(listItems(page, list).nth(index)).click();
	await expect(page.locator('.measurement-scroller')).toHaveCount(0);
	await openSidebarLink(page);
	await expect(section(page)).toContainText('This counts the corrections CORSIA recognized.');
}
