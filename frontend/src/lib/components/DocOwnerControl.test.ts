import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import DocOwnerControl from './DocOwnerControl.svelte';
import Harness from './DocOwnerControlTestHost.test.svelte';
import { changeOwnership, readOwnership, OwnershipChangeError } from '$lib/api/docOwnership';

vi.mock('$lib/api/docOwnership', async (original) => ({ ...(await original<typeof import('$lib/api/docOwnership')>()), changeOwnership: vi.fn(), readOwnership: vi.fn() }));
// Row motion is read from what each row's transition is asked to do: jsdom plays no animation to observe.
vi.mock('$lib/slotMotion', async (original) => { const real = await original<typeof import('$lib/slotMotion')>(); return { ...real, blockSlot: vi.fn(real.blockSlot) }; });
import { blockSlot } from '$lib/slotMotion';
import type { DocOwnership } from '$lib/api/docOwnership';

const agent = (id: string, name: string, status = 'ready', responsibility = '') => ({ id, name, status, responsibility });
const SHARED = 'Giving it to an agent would hide it from the other people who use CORSIA here.';
function ownership(patch: Partial<DocOwnership> = {}): DocOwnership {
	return {
		owner: { kind: 'agent', id: 'a1', name: 'Release planning', label: 'Release planning' },
		supervisor: { id: 'a2', name: 'Research coordinator', source: 'picked', status: 'ready' },
		can_act: true, multi_person: false, multi_person_refusal: null, scope: 'project',
		choices: [agent('a1', 'Release planning'), agent('a2', 'Research coordinator')],
		...patch,
	};
}
const changed = vi.mocked(changeOwnership);
const read = vi.mocked(readOwnership);
let component: Record<string, unknown> | null = null;
let host: HTMLElement | null = null;
async function render(value: DocOwnership, onChange: (value: DocOwnership) => void = () => {}) {
	if (!vi.mocked(readOwnership).getMockImplementation()) read.mockRejectedValue(new Error('offline'));
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(DocOwnerControl, { target: host, props: { artifactId: 'doc', ownership: value, onChange } });
	flushSync(); await tick();
}
async function settle() { flushSync(); for (let i = 0; i < 6; i++) await tick(); flushSync(); }
afterEach(() => { if (component) unmount(component); component = null; host?.remove(); host = null; document.body.querySelectorAll('[data-popover]').forEach((node) => node.remove()); changed.mockReset(); read.mockReset(); read.mockRejectedValue(new Error('offline')); });
const items = () => [...host!.querySelectorAll<HTMLButtonElement>('button.item')];
const item = (role: 'owner' | 'supervisor') => host!.querySelector<HTMLButtonElement>(`button.item[data-role="${role}"]`)!;
const picker = () => document.body.querySelector<HTMLElement>('.role-picker');
const options = () => [...document.body.querySelectorAll<HTMLElement>('[role="option"]')].map((option) => option.getAttribute('aria-label'));
async function mountHarness(initial: DocOwnership) {
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(Harness, { target: host, props: { initial } });
	flushSync(); await tick();
}
const pick = (name: string) => document.body.querySelector<HTMLElement>(`[role="option"][aria-label="${name}"]`)!.click();

describe('DocOwnerControl', () => {
	it('shows Owner and Supervisor as two separate controls', async () => {
		await render(ownership());
		expect(items().map((button) => button.getAttribute('aria-label'))).toEqual(['Owner: Release planning', 'Supervisor: Research coordinator']);
		expect(host!.querySelector('[role="group"]')!.getAttribute('aria-label')).toBe('Owner and supervisor');
	});
	it('opens a picker for the owner only, offering You on a one-person CORSIA', async () => {
		await render(ownership());
		item('owner').click(); await settle();
		expect(picker()!.dataset.role).toBe('owner');
		expect(document.getElementById('supervisor-choice')).toBeNull();
		expect(document.body.querySelector('[data-popover]')!.getAttribute('aria-label')).toBe('Owner');
		expect(options()).toEqual(['You', 'Release planning', 'Research coordinator']);
	});
	it('opens a picker for the supervisor only, without You', async () => {
		await render(ownership());
		item('supervisor').click(); await settle();
		expect(picker()!.dataset.role).toBe('supervisor');
		expect(document.getElementById('owner-choice')).toBeNull();
		expect(options()).toEqual(['Release planning', 'Research coordinator']);
	});
	it('switches from one picker to the other when the other item is pressed', async () => {
		await render(ownership());
		item('owner').click(); await settle();
		item('supervisor').click(); await settle();
		expect(document.body.querySelectorAll('.role-picker')).toHaveLength(1);
		expect(picker()!.dataset.role).toBe('supervisor');
	});
	it('offers You when more than one person uses this CORSIA', async () => {
		await render(ownership({ multi_person: true }));
		item('owner').click(); await settle();
		expect(options()).toContain('You');
	});
	it('offers only You for a shared owner while preserving supervisor choices', async () => {
		await render(ownership({ owner: { kind: 'person', id: null, name: null, label: 'You' }, multi_person: true, multi_person_refusal: SHARED }));
		item('owner').click(); await settle();
		expect(options()).toEqual(['You']);
		expect(picker()!.textContent).toContain(SHARED);
		item('supervisor').click(); await settle();
		expect(options()).toEqual(['Release planning', 'Research coordinator']);
		expect(picker()!.textContent).not.toContain(SHARED);
	});
	it('offers only You and the agents who may own a document agents follow as instructions, and every agent as supervisor', async () => {
		await render(ownership({ owner_choices: ['a2'] }));
		item('owner').click(); await settle();
		expect(options()).toEqual(['You', 'Research coordinator']);
		item('supervisor').click(); await settle();
		expect(options()).toEqual(['Release planning', 'Research coordinator']);
	});
	it('offers only You when no agent may own the document', async () => {
		await render(ownership({ owner_choices: [] }));
		item('owner').click(); await settle();
		expect(options()).toEqual(['You']);
	});
	it.each([
		['project owner with no recorded person', false, true],
		['person owner with no recorded person', false, true],
		['person owner recorded to someone else', false, true],
		['person owner recorded to this viewer', true, false],
	])('choosing You for %s sends only when needed', async (_case, recorded, shouldSend) => {
		const value = ownership({ owner: { kind: 'person', id: null, name: null, label: 'You', recorded_viewer: recorded } });
		changed.mockResolvedValue(value);
		await render(value);
		item('owner').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="You"]')!.click(); await settle();
		if (shouldSend) expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
		else expect(changed).not.toHaveBeenCalled();
	});
	it('reads You when the person owns the document', async () => {
		await render(ownership({ owner: { kind: 'person', id: null, name: null, label: 'You' } }));
		expect(item('owner').getAttribute('aria-label')).toBe('Owner: You');
	});
	it('reads Owner: None for a released document', async () => {
		await render(ownership({ owner: { kind: 'none', id: null, name: null, label: 'None' } }));
		expect(item('owner').getAttribute('aria-label')).toBe('Owner: None');
	});
	it('merges the two when one agent holds both roles, and its picker still reaches the supervisor', async () => {
		await render(ownership({ supervisor: { id: 'a1', name: 'Release planning', source: 'owner', status: 'ready' } }));
		expect(items()).toHaveLength(1);
		expect(items()[0].textContent).toContain('Owner and supervisor:');
		items()[0].click(); await settle();
		expect(picker()!.dataset.role).toBe('owner');
		picker()!.querySelector<HTMLButtonElement>('.link')!.click(); await settle();
		expect(picker()!.dataset.role).toBe('supervisor');
	});
	it.each([
		['owner', 'You', false],
		['supervisor', 'Research coordinator', true],
	] as const)('puts focus on the %s item when a pick splits the merged item in two', async (role, name, viaLink) => {
		changed.mockReturnValue(new Promise(() => {}));
		await render(ownership({ supervisor: { id: 'a1', name: 'Release planning', source: 'owner', status: 'ready' } }));
		items()[0].click(); await settle();
		if (viaLink) { picker()!.querySelector<HTMLButtonElement>('.link')!.click(); await settle(); }
		pick(name); await settle();
		expect(items()).toHaveLength(2);
		expect(document.activeElement).toBe(item(role));
	});
	it('keeps a paused supervisor named, with the Paused mark', async () => {
		await render(ownership({ supervisor: { id: 'a2', name: 'Research coordinator', source: 'picked', status: 'paused' }, can_act: false }));
		expect(item('supervisor').getAttribute('aria-label')).toBe('Supervisor: Research coordinator, paused');
		expect(item('supervisor').querySelector('.mark')!.textContent).toBe('Paused');
	});
	it('saves as soon as a name is picked, sending only the owner', async () => {
		const next = ownership({ owner: { kind: 'person', id: null, name: null, label: 'You' } });
		changed.mockResolvedValue(next);
		const onChange = vi.fn();
		await render(ownership(), onChange);
		item('owner').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="You"]')!.click(); await settle();
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
		expect(onChange).toHaveBeenCalledWith(next);
		expect(picker()).toBeNull();
	});
	it('says Couldn’t change on the item whose save failed, and what to retry in its picker', async () => {
		changed.mockRejectedValue(new Error('no'));
		await render(ownership());
		item('supervisor').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="Release planning"]')!.click(); await settle();
		expect(item('supervisor').getAttribute('aria-label')).toContain('couldn’t change');
		expect(item('supervisor').textContent).toContain('Couldn’t change');
		expect(item('owner').textContent).not.toContain('Couldn’t change');
		item('supervisor').click(); await settle();
		expect(picker()!.textContent).toContain('Couldn’t change the supervisor. Try again.');
	});
	it('sends no owner for a Supervisor pick', async () => {
		changed.mockResolvedValue(ownership());
		await render(ownership({ owner: { kind: 'none', id: null, name: null, label: 'Not set' } }));
		item('supervisor').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="Release planning"]')!.click(); await settle();
		expect(changed).toHaveBeenCalledWith('doc', { supervisor: expect.any(String) });
	});
	it('shows the server’s refusal in the picker when it sent one', async () => {
		changed.mockRejectedValue(new OwnershipChangeError(409, SHARED));
		await render(ownership());
		item('owner').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="You"]')!.click(); await settle();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain(SHARED);
	});
	it('offers what the refusal says may be picked now, keeping its sentence', async () => {
		const ONLY_YOU = 'Couldn’t change the owner. Agents follow this document as instructions, so only you can own it.';
		const now = ownership({ owner_choices: [] });
		changed.mockRejectedValue(new OwnershipChangeError(409, ONLY_YOU, now));
		read.mockRejectedValue(new Error('offline'));
		await mountHarness(ownership({ owner_choices: ['a2'] }));
		item('owner').click(); await settle();
		pick('Research coordinator'); await settle();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain(ONLY_YOU);
		expect(options()).toEqual(['You']);
	});
	it('keeps the list it has when a refusal carries no ownership', async () => {
		changed.mockRejectedValue(new OwnershipChangeError(400, 'Pick a person or an agent.'));
		const onChange = vi.fn();
		await render(ownership(), onChange);
		item('owner').click(); await settle();
		document.body.querySelector<HTMLElement>('[role="option"][aria-label="You"]')!.click(); await settle();
		expect(onChange).not.toHaveBeenCalled();
	});
	it('tells agents with the same name apart by what each is responsible for', async () => {
		await render(ownership({ choices: [agent('a1', 'Planner', 'ready', 'Release planning'), agent('a2', 'Planner', 'paused', 'Research')] }));
		item('supervisor').click(); await settle();
		expect(options()).toEqual(['Planner Release planning', 'Planner Paused · Research']);
	});
	it('keeps Paused apart from the responsibility, so a narrow row can drop the responsibility and keep Paused whole', async () => {
		await render(ownership({ choices: [agent('a1', 'Planner', 'ready', 'Release planning'), agent('a2', 'Planner', 'paused', 'Research'), agent('a3', 'Idle', 'paused')] }));
		item('supervisor').click(); await settle();
		const row = (id: string) => document.getElementById(`supervisor-options-option-${id}`)!;
		expect(row('a1').querySelector('.option-paused')).toBeNull();
		expect(row('a1').querySelector('.option-role')!.textContent).toBe('​Release planning');
		expect(row('a2').querySelector('.option-paused')!.textContent).toBe('Paused');
		expect(row('a2').querySelector('.option-role')!.textContent).toBe('​ · Research');
		expect(row('a3').querySelector('.option-paused')!.textContent).toBe('Paused');
		expect(row('a3').querySelector('.option-role')).toBeNull();
	});
	it('names the workspace, not a project, when a workspace document has no agents to choose from', async () => {
		await render(ownership({ choices: [], scope: 'workspace' }));
		item('supervisor').click(); await settle();
		expect(picker()!.textContent).toContain('There are no agents in this workspace to choose from.');
	});
	it('names the project when a project document has no agents to choose from', async () => {
		await render(ownership({ choices: [], scope: 'project' }));
		item('supervisor').click(); await settle();
		expect(picker()!.textContent).toContain('There are no agents in this project to choose from.');
	});
	it('says it couldn’t load the agents, not that there are none, when the scope couldn’t be resolved', async () => {
		await render(ownership({ choices: [], scope: null }));
		item('supervisor').click(); await settle();
		expect(picker()!.textContent).toContain('Couldn’t load the agents for this document. Reload the page to try again.');
		expect(picker()!.textContent).not.toContain('There are no agents');
		item('supervisor').click(); await settle();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain('Couldn’t load the agents for this document. Reload the page to try again.');
	});
	it('filters its list as the person types', async () => {
		await render(ownership());
		item('supervisor').click(); await settle();
		const input = document.getElementById('supervisor-choice') as HTMLInputElement;
		input.value = 'research'; input.dispatchEvent(new Event('input', { bubbles: true })); await settle();
		expect(options()).toEqual(['Research coordinator']);
	});
});

describe('DocOwnerControl reading the list as the picker opens', () => {
	const lead2 = ownership({ owner: { kind: 'agent', id: 'a1', name: 'Release planning', label: 'Release planning' }, owner_choices: ['a3'], choices: [agent('a1', 'Release planning'), agent('a2', 'Research coordinator'), agent('a3', 'New lead')] });
	const old = ownership({ owner_choices: ['a1'] });
	it('redraws the list from the server’s answer and hands it to onChange', async () => {
		read.mockResolvedValue(lead2);
		const onChange = vi.fn();
		await render(old, onChange);
		item('owner').click(); await settle();
		expect(read).toHaveBeenCalledWith('doc');
		expect(onChange).toHaveBeenCalledWith(lead2);
	});
	it('shows the new lead and not the old one once the row takes the answer', async () => {
		read.mockResolvedValue(lead2);
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(Harness, { target: host, props: { initial: old } });
		flushSync(); await tick();
		item('owner').click(); await settle();
		expect(options()).toEqual(['You', 'New lead']);
	});
	it('keeps the list it has when the read fails, with no sentence', async () => {
		read.mockRejectedValue(new Error('offline'));
		const onChange = vi.fn();
		await render(old, onChange);
		item('owner').click(); await settle();
		expect(onChange).not.toHaveBeenCalled();
		expect(options()).toEqual(['You', 'Release planning']);
		expect(host!.querySelector('.failure')).toBeNull();
	});
	it('ignores an answer that arrives after the picker closed', async () => {
		let answer!: (value: DocOwnership) => void;
		read.mockReturnValue(new Promise<DocOwnership>((resolve) => { answer = resolve; }));
		const onChange = vi.fn();
		await render(old, onChange);
		item('owner').click(); await settle();
		item('owner').click(); await settle();
		answer(lead2); await settle();
		expect(onChange).not.toHaveBeenCalled();
	});
	const REFUSED = 'Couldn’t change the owner. Agents follow this document as instructions, so pick yourself or Release planning.';
	const later = () => { let answer!: (value: DocOwnership) => void; let fail!: (error: Error) => void; const promise = new Promise<DocOwnership>((resolve, reject) => { answer = resolve; fail = reject; }); return { promise, answer, fail }; };
	// The press is the commitment: the item holds the pick, the picker closes, and the send waits for the open-time read.
	it('closes the picker and shows Saving… on the item at once when a name is pressed before the answer lands', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		expect(picker()).toBeNull();
		expect(item('owner').textContent).toContain('You');
		expect(item('owner').textContent).toContain('Saving…');
		expect(changed).not.toHaveBeenCalled();
	});
	it('sends the pick once, when the answer lands and still offers it', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		wait.answer(lead2); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
		expect(picker()).toBeNull();
	});
	it('sends the pick when the read fails, judged against the list it has', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		wait.fail(new Error('offline')); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
	});
	// On a file agents follow as instructions, a pick the read rules out gets the server's sentence for the same refusal.
	const GONE = 'Couldn’t change the owner. Agents follow this document as instructions, so pick yourself or New lead.';
	it('sends nothing when the answer no longer offers the pick: the item goes back and says Couldn’t change, nothing reopens and focus stays put', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness({ ...old, owner: you });
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		expect(item('owner').textContent).toContain('Saving…');
		expect(document.activeElement).toBe(item('owner'));
		wait.answer({ ...lead2, owner: you }); await settle();
		expect(changed).not.toHaveBeenCalled();
		expect(picker()).toBeNull();
		expect(document.activeElement).toBe(item('owner'));
		expect(item('owner').getAttribute('aria-label')).toBe('Owner: You, couldn’t change');
		expect(item('owner').textContent).toContain('Couldn’t change');
		item('owner').click(); await settle();
		expect(options()).toEqual(['You', 'New lead']);
		const described = picker()!.querySelector('input')!.getAttribute('aria-describedby');
		expect(described && document.getElementById(described)?.textContent).toBe(GONE);
	});
	it('says only you can own it when the read leaves no agent for a pick it rules out', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness(ownership({ owner: you, owner_choices: ['a2'] }));
		item('owner').click(); await settle();
		pick('Research coordinator'); await settle();
		wait.answer(ownership({ owner: you, owner_choices: [] })); await settle();
		expect(changed).not.toHaveBeenCalled();
		item('owner').click(); await settle();
		expect(options()).toEqual(['You']);
		expect(picker()!.textContent).toContain('Couldn’t change the owner. Agents follow this document as instructions, so only you can own it.');
	});
	it('keeps the generic sentence on an ordinary document, where the client does not know why the agent left the list', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness(ownership({ owner: you }));
		item('owner').click(); await settle();
		pick('Research coordinator'); await settle();
		wait.answer(ownership({ owner: you, choices: [agent('a1', 'Release planning')] })); await settle();
		expect(changed).not.toHaveBeenCalled();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain('Couldn’t change the owner. The agent you picked can’t own this document. Pick someone listed.');
	});
	it('draws the Owner list from the server while a Supervisor change is out, so a pick the server would refuse is never sent', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const out = later();
		// The lead moves after the Supervisor picker opened: the first read has the old lead, every later one the new.
		read.mockResolvedValueOnce({ ...old, owner: you }).mockResolvedValue({ ...lead2, owner: you });
		changed.mockReturnValueOnce(out.promise).mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness({ ...old, owner: you });
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		item('owner').click(); await settle();
		// The open-time read waits for the Supervisor change, so it can't predate it.
		expect(read).toHaveBeenCalledTimes(1);
		pick('Release planning'); await settle();
		expect(item('owner').textContent).toContain('Saving…');
		out.answer({ ...old, owner: you, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } }); await settle();
		expect(read).toHaveBeenCalledTimes(2);
		expect(changed).toHaveBeenCalledTimes(1);
		expect(item('owner').getAttribute('aria-label')).toBe('Owner: You, couldn’t change');
		item('owner').click(); await settle();
		expect(options()).toEqual(['You', 'New lead']);
		expect(picker()!.textContent).toContain(GONE);
	});
	// The press is the commitment: a pick still waiting when the person opens another document is sent all the same, every time.
	const host_ = () => component as unknown as { open: (id: string, value: DocOwnership) => void; hold: (value: boolean) => void };
	const other = ownership({ owner: { kind: 'agent', id: 'a2', name: 'Research coordinator', label: 'Research coordinator' } });
	it('sends a pick waiting on the read to its own document when another document is opened', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		host_().open('doc-2', other); await settle();
		expect(changed).not.toHaveBeenCalled();
		wait.answer(old); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
	});
	it('sends a pick waiting behind a Supervisor change to its own document when another document is opened', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const out = later();
		read.mockResolvedValue({ ...old, owner: you });
		changed.mockReturnValueOnce(out.promise).mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness({ ...old, owner: you });
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		host_().open('doc-2', other); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		out.answer({ ...old, owner: you, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } }); await settle();
		expect(changed).toHaveBeenCalledTimes(2);
		expect(changed).toHaveBeenLastCalledWith('doc', { owner: 'a1' });
	});
	it('judges a pick sent after another document is opened against the read, not the row it left', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness({ ...old, owner: { kind: 'person', id: null, name: null, label: 'You' } });
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		host_().open('doc-2', other); await settle();
		wait.answer({ ...lead2, owner: { kind: 'person', id: null, name: null, label: 'You' } }); await settle();
		expect(changed).not.toHaveBeenCalled();
	});
	// The answer to a pick sent after the switch belongs to the document it was pressed on: the row now shown keeps its own owner.
	const youOwn = { ...old, owner: { kind: 'person' as const, id: null, name: null, label: 'You' } };
	const answeredFor = () => (component as unknown as { answered: () => { id: string; value: DocOwnership }[] }).answered();
	it('hands the answer to a pick sent after another document is opened to its own document, not the row now shown', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockResolvedValue(youOwn);
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		host_().open('doc-2', other); await settle();
		wait.answer(old); await settle();
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
		expect(answeredFor().filter((each) => each.value === youOwn).map((each) => each.id)).toEqual(['doc']);
		expect(item('owner').textContent).toContain('Research coordinator');
		expect(item('owner').textContent).not.toContain('You');
	});
	it('hands the answer to a pick sent behind a Supervisor change after another document is opened to its own document', async () => {
		const out = later();
		const saved = { ...youOwn, owner: { kind: 'agent' as const, id: 'a1', name: 'Release planning', label: 'Release planning' }, supervisor: { id: 'a1', name: 'Release planning', source: 'picked' as const, status: 'ready' } };
		read.mockResolvedValue(youOwn);
		changed.mockReturnValueOnce(out.promise).mockResolvedValue(saved);
		await mountHarness(youOwn);
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		host_().open('doc-2', other); await settle();
		out.answer({ ...youOwn, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } }); await settle();
		expect(changed).toHaveBeenLastCalledWith('doc', { owner: 'a1' });
		expect(answeredFor().every((each) => each.id === 'doc')).toBe(true);
		expect(answeredFor().length).toBeGreaterThan(0);
		expect(item('owner').textContent).toContain('Research coordinator');
		expect(host!.textContent).not.toContain('Release planning');
	});
	it('keeps a waiting pick, Saving… on the item, while the row stands in for a reload, and sends it', async () => {
		const wait = later();
		read.mockReturnValue(wait.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		host_().hold(true); await settle();
		expect(item('owner').textContent).toContain('Saving…');
		wait.answer(old); await settle();
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
	});
	it('names every agent that may own an instruction file in one list: yourself, A or B', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness({ ...old, owner: you });
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		wait.answer({ ...lead2, owner: you, owner_choices: ['a2', 'a3'] }); await settle();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain('so pick yourself, Research coordinator or New lead.');
	});
	it('keeps focus on the item when a save makes one agent both owner and supervisor and the two items merge', async () => {
		const you = { kind: 'person' as const, id: null, name: null, label: 'You' };
		const both = { id: 'a1', name: 'Release planning', source: 'picked' as const, status: 'ready' };
		read.mockRejectedValue(new Error('offline'));
		const out = later();
		changed.mockReturnValue(out.promise);
		await mountHarness(ownership({ owner: you, supervisor: both }));
		item('owner').click(); await settle();
		pick('Release planning'); await settle();
		expect(document.activeElement).toBe(item('owner'));
		out.answer(ownership({ supervisor: both })); await settle();
		expect(items()).toHaveLength(1);
		expect(document.activeElement).toBe(items()[0]);
	});
	it('keeps a waiting pick of one role when the other role is picked, and sends both', async () => {
		const first = later();
		const second = later();
		read.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		expect(item('owner').textContent).toContain('You');
		expect(item('owner').textContent).toContain('Saving…');
		expect(item('supervisor').textContent).toContain('Saving…');
		first.answer(old); second.answer(old); await settle();
		expect(changed).toHaveBeenCalledTimes(2);
		expect(changed).toHaveBeenCalledWith('doc', { owner: 'user' });
		expect(changed).toHaveBeenCalledWith('doc', { supervisor: 'a1' });
	});
	it('keeps one role’s Couldn’t change when the other role is picked', async () => {
		read.mockResolvedValue(old);
		changed.mockRejectedValueOnce(new OwnershipChangeError(409, REFUSED, old)).mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		expect(item('owner').textContent).toContain('Couldn’t change');
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		expect(item('owner').textContent).toContain('Couldn’t change');
	});
	it('answers a press made while a change is being sent: the picker closes, the new pick shows Saving…, and it is sent once the first settles', async () => {
		const three = ownership({ choices: [agent('a1', 'Release planning'), agent('a2', 'Research coordinator'), agent('a4', 'Archivist')] });
		read.mockResolvedValue(three);
		const out = later();
		changed.mockReturnValueOnce(out.promise).mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(three);
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		item('supervisor').click(); await settle();
		pick('Archivist'); await settle();
		expect(picker()).toBeNull();
		expect(item('supervisor').textContent).toContain('Archivist');
		expect(item('supervisor').textContent).toContain('Saving…');
		expect(changed).toHaveBeenCalledTimes(1);
		out.answer({ ...three, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } }); await settle();
		expect(changed).toHaveBeenCalledTimes(2);
		expect(changed).toHaveBeenLastCalledWith('doc', { supervisor: 'a4' });
	});
	it('sends the saved value back when it is pressed while a change to another is being sent', async () => {
		// The second open's read waits for the change, so it answers with what that change saved.
		read.mockResolvedValueOnce(old).mockResolvedValue({ ...old, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } });
		const out = later();
		changed.mockReturnValueOnce(out.promise).mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(old);
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		item('supervisor').click(); await settle();
		pick('Research coordinator'); await settle();
		expect(item('supervisor').textContent).toContain('Research coordinator');
		expect(item('supervisor').textContent).toContain('Saving…');
		out.answer({ ...old, supervisor: { id: 'a1', name: 'Release planning', source: 'picked', status: 'ready' } }); await settle();
		expect(changed).toHaveBeenCalledTimes(2);
		expect(changed).toHaveBeenLastCalledWith('doc', { supervisor: 'a2' });
	});
	it('sends only the last name pressed when the picker is reopened and pressed again while a pick waits', async () => {
		const three = ownership({ choices: [agent('a1', 'Release planning'), agent('a2', 'Research coordinator'), agent('a4', 'Archivist')] });
		const first = later();
		const second = later();
		read.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
		changed.mockReturnValue(new Promise<DocOwnership>(() => {}));
		await mountHarness(three);
		item('supervisor').click(); await settle();
		pick('Release planning'); await settle();
		item('supervisor').click(); await settle();
		pick('Archivist'); await settle();
		expect(item('supervisor').textContent).toContain('Archivist');
		first.answer(three); await settle();
		expect(changed).not.toHaveBeenCalled();
		second.answer(three); await settle();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(changed).toHaveBeenCalledWith('doc', { supervisor: 'a4' });
	});
	it('does not bring back a refusal a read cleared when a later read shows the old list again', async () => {
		changed.mockRejectedValue(new OwnershipChangeError(409, REFUSED, old));
		read.mockResolvedValue(old);
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		read.mockResolvedValue(lead2);
		item('owner').click(); await settle();
		expect(picker()!.textContent).not.toContain(REFUSED);
		item('owner').click(); await settle();
		read.mockResolvedValue(old);
		item('owner').click(); await settle();
		expect(picker()!.textContent).not.toContain(REFUSED);
		expect(item('owner').textContent).not.toContain('Couldn’t change');
	});
	it('moves the rows the read redraws, and cuts the rows typing filters', async () => {
		const motion = vi.mocked(blockSlot);
		const rows = () => motion.mock.calls.filter(([node]) => node.getAttribute('role') === 'option');
		const wait = later();
		read.mockReturnValue(wait.promise);
		await mountHarness(old);
		item('owner').click(); await settle();
		motion.mockClear();
		wait.answer(lead2); await settle();
		expect(options()).toEqual(['You', 'New lead']);
		expect(rows().length).toBeGreaterThan(0);
		expect(rows().every(([, params]) => params?.off === false)).toBe(true);
		motion.mockClear();
		const input = document.getElementById('owner-choice') as HTMLInputElement;
		input.value = 'new'; input.dispatchEvent(new Event('input', { bubbles: true })); await settle();
		expect(options()).toEqual(['New lead']);
		expect(rows().length).toBeGreaterThan(0);
		expect(rows().every(([, params]) => params?.off === true)).toBe(true);
	});
	it('stops telling a refusal once a read shows other choices, and keeps it while the choices are the same', async () => {
		changed.mockRejectedValue(new OwnershipChangeError(409, REFUSED, old));
		read.mockResolvedValue(old);
		await mountHarness(old);
		item('owner').click(); await settle();
		pick('You'); await settle();
		item('owner').click(); await settle();
		expect(picker()!.textContent).toContain(REFUSED);
		expect(item('owner').textContent).toContain('Couldn’t change');
		item('owner').click(); await settle();
		read.mockResolvedValue(lead2);
		item('owner').click(); await settle();
		expect(options()).toEqual(['You', 'New lead']);
		expect(picker()!.textContent).not.toContain(REFUSED);
		expect(item('owner').textContent).not.toContain('Couldn’t change');
	});
});
