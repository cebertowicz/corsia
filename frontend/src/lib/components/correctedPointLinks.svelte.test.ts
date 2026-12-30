import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { openArtifactTab } from '$lib/stores/artifactWorkspace';
import { measurementScope } from '$lib/stores/measurement';
import { openSubagentRequest, subagentMeta } from '$lib/stores/subagents';
import { uiScope } from '$lib/stores/uiScope';
import { focusPlanNode } from '$lib/planNodeFocus';
import { takeReturn } from './correctedMistakesRead';
import type { About, Point } from './correctedPoints';
import MeasurementCorrectedMistakes from './MeasurementCorrectedMistakes.svelte';

vi.mock('$lib/planNodeFocus', () => ({ focusPlanNode: vi.fn(async () => {}) }));
vi.mock('$lib/stores/artifactWorkspace', async (original) => ({ ...await original<object>(), openArtifactTab: vi.fn() }));

const task = (extra: Partial<About> = {}): About => ({
	task_id: 'k1', title: 'Welcome letters', step_id: 's1', step_title: 'Draft', private: false,
	plan_target: { thread_id: 'planner', node_id: 's1', step_id: 'nest' }, ...extra,
});
const point = (extra: Partial<Point> = {}): Point => ({
	subject_key: 'c1', point: 1, points: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: false,
	source: { kind: 'message', thread_id: 't1', message_id: 'm', seq: 1 }, went_wrong: 'I used last year’s address.', about: [task()],
	instruction_file: { path: 'context/letters.md', name: 'letters.md', private: false }, outcome: 'instruction', outcome_reason: null, ...extra,
});
const COUNTS = { since: '2026-12-03T17:20:00+00:00', waiting: 0, sorted_points: 1, sorted_corrections: 1, set_aside: 0, any_recorded: true };
const answer = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });

let component: Record<string, unknown> | null = null;
let host: HTMLElement;
let scopes = 0;
/** What the server says of a chat's status and of a file, what it was asked, and the chats that were opened. */
let chat: number;
let chats: Record<string, object>;
let file: { status: number; body: unknown };
let asked: URL[];
let went: string[];
let stop: () => void;

beforeEach(() => {
	chat = 200;
	chats = {};
	file = { status: 200, body: { exists: true, path: '/work/context/letters.md', revision: 'r', artifact_id: 'a9' } };
	asked = []; went = [];
	vi.clearAllMocks();
	measurementScope.set({ project: `links-${++scopes}`, agent: null });
	openSubagentRequest.set(null);
	stop = openSubagentRequest.subscribe((request) => { if (request && typeof request !== 'string') { went.push(request.threadId); request.onOpened(); } });
});
afterEach(() => {
	stop();
	openSubagentRequest.set(null);
	subagentMeta.set(new Map());
	uiScope.set(null);
	if (component) unmount(component);
	component = null;
	host?.remove();
	sessionStorage.clear();
	vi.unstubAllGlobals();
	measurementScope.set({ project: 'all', agent: null });
});

async function listed(items: Point[]) {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async (address: string) => {
		const url = new URL(address, 'http://x');
		asked.push(url);
		if (url.pathname.endsWith('/status')) return answer(chat, chats[url.pathname.split('/').at(-2)!] ?? { project_id: 'home' });
		if (url.pathname === '/api/files/tree') return answer(200, { roots: [{ kind: 'workspace', path: '/work', label: 'Workspace' }] });
		if (url.pathname === '/api/files/revision') return answer(file.status, file.body);
		if (url.pathname.endsWith('/trend')) return answer(200, { since: '2026-12-03', periods: [], pending: null, breaks: [] });
		return answer(200, url.pathname.endsWith('/list') ? { items, next_offset: null } : { ...COUNTS, groups: { missed: 0, detail: 0, local: 0, cause: [], ended: [], agent: [] } });
	}));
	host = document.body.appendChild(document.createElement('div'));
	component = mount(MeasurementCorrectedMistakes, { target: host });
	await vi.waitFor(() => { flushSync(); expect(host.querySelector('.loaded')).not.toBeNull(); });
	host.querySelector<HTMLButtonElement>('button.count')!.click();
	await vi.waitFor(() => { flushSync(); expect(host.querySelector('li.point')).not.toBeNull(); });
}
const links = () => [...host.querySelectorAll<HTMLButtonElement>('.name button.link')];
const link = (name: string) => links().find((item) => item.textContent === name)!;
const told = () => host.querySelector('[role="alert"]')?.textContent;

describe('a name under a corrected point', () => {
	it('is a link for a task and a file that can be opened, and only then', async () => {
		await listed([point({ about: [
			task(), task({ title: 'Old letters', step_title: null, plan_target: null }), task({ title: null, step_title: null, plan_target: null }),
			task({ private: true, title: null, step_title: null, plan_target: null }),
		] })]);
		expect(links().map((item) => item.textContent)).toEqual(['Welcome letters (Draft)', 'context/letters.md']);
		const text = host.querySelector('li.point')!.textContent;
		for (const plain of ['Old letters', 'a task with no name', '1 task in Local only work']) expect(text).toContain(plain);
	});
	it('names the step a subagent’s task was done under, which is what its plan shows', async () => {
		await listed([point({ about: [task({ step_title: null, plan_target: { thread_id: 'planner', node_id: 'k1', step_id: 'nest', step_title: 'Check the addresses' } })] })]);
		link('Welcome letters, under “Check the addresses”').click();
		await vi.waitFor(() => expect(focusPlanNode).toHaveBeenCalledWith('planner', 'k1', 'nest'));
	});
	it('still says which name is the step when both names are long', async () => {
		await listed([point({ about: [task({ title: 'Compare the delivery times every supplier quoted', step_title: null, plan_target: { thread_id: 'planner', node_id: 'k1', step_id: 'nest', step_title: 'Check the sources the quotes were taken from' } })] })]);
		const [shown] = links().map((button) => button.textContent!.trim());
		expect(shown).toMatch(/^Compare.*…\S.*, under “Check.*…\S.*from”$/);
		expect(shown.length).toBeLessThanOrEqual(60);
	});
	it('is no link, and says why, for a file the agent’s chat may not show', async () => {
		await listed([point({ about: [], instruction_file: { path: 'standards/letters.md', name: 'letters.md', private: false, outside_project: true } })]);
		expect(links()).toEqual([]);
		expect(host.querySelector('li.point')!.textContent).toContain('standards/letters.md, which this agent’s chat can’t open');
	});
	it('is no link for a file in Local only work', async () => {
		await listed([point({ about: [], instruction_file: { path: null, name: null, private: true } })]);
		expect(links()).toEqual([]);
	});

	it('opens the matched workflow or lesson file from its Resolution', async () => {
		await listed([point({ about: [], instruction_file: null, outcome: 'workflow', ending_file: { path: 'workflows/booking.md', name: 'booking.md' } })]);
		link('Written into a workflow.').click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalled());
		expect(asked.find((url) => url.pathname === '/api/files/revision')!.searchParams.get('path')).toBe('/work/workflows/booking.md');
	});
	it.each([
		['no unique match', { ending_file: null }],
		['withheld file', { ending_file: { path: null, name: null, private: true } }],
		['file outside the project', { ending_file: { path: 'workflows/booking.md', name: 'booking.md', outside_project: true } }],
		['a Local only row', { private: true }],
	] as [string, Partial<Point>][])('draws no resolution link for %s', async (_, extra) => {
		await listed([point({ about: [], instruction_file: null, outcome: 'lesson', ...extra })]);
		expect(links()).toEqual([]);
		expect(host.querySelector('li.point')!.textContent!.includes('Saved as a lesson.')).toBe(!extra.private);
	});

	it('opens a task at its step in the plan that shows it', async () => {
		await listed([point()]);
		link('Welcome letters (Draft)').click();
		await vi.waitFor(() => expect(focusPlanNode).toHaveBeenCalledWith('planner', 's1', 'nest'));
		expect(went).toEqual(['planner']);
		expect(openArtifactTab).not.toHaveBeenCalled();
	});
	it('opens the file from the workspace, in the chat of the agent that wrote it', async () => {
		await listed([point()]);
		link('context/letters.md').click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalledWith('t1', { artifactId: 'a9', path: '/work/context/letters.md', title: 'letters.md' }));
		const read = asked.find((url) => url.pathname === '/api/files/revision')!;
		expect([read.searchParams.get('path'), read.searchParams.get('project_id')]).toEqual(['/work/context/letters.md', 'home']);
		expect(went).toEqual(['t1']);
	});
	it.each([
		['the instruction file a subagent wrote in', point(), 'context/letters.md', { artifactId: 'a9', title: 'letters.md' }],
		['the document a subagent was corrected on', point({ source: { kind: 'doc_comment', thread_id: 't1', artifact_id: 'a9', path: '/work/context/letters.md', title: 'Letters' } }), 'on “Letters”', { artifactId: 'a9', title: 'Letters' }],
	])('opens %s beside its parent’s chat, whose tabs are the ones on screen', async (_, item, name, tab) => {
		subagentMeta.set(new Map([['t1', { childThreadId: 't1', parentThreadId: 'parent', name: 'Source checks', provider: '', status: 'idle' }]]));
		// Its parent was moved to another project, which leaves a subagent where it was.
		chats = { t1: { project_id: 'away', thread_kind: 'subagent', parent_thread_id: 'parent' } };
		await listed([item]);
		[...host.querySelectorAll<HTMLButtonElement>('li.point button.link')].find((button) => button.textContent === name)!.click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalledWith('parent', { ...tab, path: '/work/context/letters.md' }));
		expect(asked.find((url) => url.pathname === '/api/files/revision')!.searchParams.get('project_id')).toBe('home');
		expect(went).toEqual(['t1']);
	});
	it('checks the file of a subagent’s own subagent under the project on screen, which opening it does not change', async () => {
		uiScope.set({ id: 'shown', name: 'Shown', color: '' });
		chats = { t1: { project_id: 'away', thread_kind: 'subagent', parent_thread_id: 'parent' }, parent: { project_id: 'home', thread_kind: 'subagent', parent_thread_id: 'root' } };
		await listed([point()]);
		link('context/letters.md').click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalled());
		expect(asked.find((url) => url.pathname === '/api/files/revision')!.searchParams.get('project_id')).toBe('shown');
	});
	it('takes a file outside the workspace by its whole path, whatever is in its name', async () => {
		await listed([point({ instruction_file: { path: '/notes/50% #1.md', name: '50% #1.md', private: false } })]);
		link('/notes/50% #1.md').click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalled());
		expect(asked.find((url) => url.pathname === '/api/files/revision')!.searchParams.get('path')).toBe('/notes/50% #1.md');
	});
	it('is where the person comes back to', async () => {
		await listed([point()]);
		const pressed = link('context/letters.md');
		pressed.click();
		await vi.waitFor(() => expect(openArtifactTab).toHaveBeenCalled());
		expect(takeReturn()?.opener).toBe(pressed.dataset.opener);
		const names = [...host.querySelectorAll<HTMLElement>('[data-opener]')].map((item) => item.dataset.opener);
		expect(new Set(names).size).toBe(4);
	});

	it.each([
		['the chat of the task is gone', 'Welcome letters (Draft)', () => { chat = 404; }, 'The chat that task was in was deleted. Its link leaves this list when it next loads.'],
		['the server cannot be read', 'Welcome letters (Draft)', () => { chat = 503; }, 'Couldn’t open it. Try again.'],
		['the file is gone', 'context/letters.md', () => { file = { status: 200, body: { exists: false } }; }, 'That file was moved or deleted. Ask this agent where it is.'],
	])('says so beside the link, and stays, when %s', async (_, name, given, sentence) => {
		await listed([point()]);
		given();
		link(name).focus();
		link(name).click();
		await vi.waitFor(() => { flushSync(); expect(told()).toBe(sentence); });
		expect(link(name).closest('.name')!.textContent).toContain(sentence);
		await vi.waitFor(() => expect(document.activeElement).toBe(link(name)));
		expect([went, takeReturn(), get(openSubagentRequest)]).toEqual([[], null, null]);
		expect(host.querySelectorAll('li.point')).toHaveLength(1);
	});
});
