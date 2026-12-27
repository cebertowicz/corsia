import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, tick } from 'svelte';
import { createViewerHistory } from './docViewerHistory.svelte';
import { fetchHistory, restoreVersion } from '$lib/docHistory';
import { existingDraft, flushDraft } from '$lib/stores/docSaveQueue';
import { emitProductEvent } from '$lib/product_events';
import { docSaveDrafts, patchDraft } from '$lib/stores/docSaveDrafts';
import { versionRecorded } from '$lib/stores/recordedVersions';

vi.mock('$lib/docHistory', () => ({ fetchHistory: vi.fn(), restoreVersion: vi.fn() }));
vi.mock('$lib/stores/docSaveQueue', () => ({ existingDraft: vi.fn(), flushDraft: vi.fn() }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

const target = { instanceId: 'tab', path: '/file.md', name: 'file.md', projectId: null, threadId: null, artifactId: null };
const version = { id: 'a'.repeat(40), author: 'Author', savedAt: '2026-11-03T16:02:00Z', reason: null };

function create(liveText?: () => string | null) {
	let history!: ReturnType<typeof createViewerHistory>;
	const dispose = $effect.root(() => {
		history = createViewerHistory({ key: () => 'tab', target: () => target, closeComments: vi.fn(), columnShown: () => false, showColumn: vi.fn(), root: () => undefined, liveText });
	});
	flushSync();
	return { history, dispose };
}

beforeEach(() => {
	vi.resetAllMocks();
	vi.mocked(flushDraft).mockResolvedValue(true);
	vi.mocked(existingDraft).mockReturnValue({ savedRevision: 'after-flush' } as ReturnType<typeof existingDraft>);
});

afterEach(() => vi.unstubAllGlobals());

it('reports History opened once per opening', () => {
	const { history, dispose } = create();
	history.toggle();
	expect(history.open).toBe(true);
	expect(emitProductEvent).toHaveBeenCalledExactlyOnceWith('document', 'history_opened');
	history.toggle();
	expect(history.open).toBe(false);
	dispose();
});

it('closes History when a held close needs the message under it seen, and not for the refusal alone', () => {
	const { history, dispose } = create();
	docSaveDrafts.set({ tab: { target, editText: 'typed', savedText: 'saved', status: 'error', error: 'Gone' } as never });
	history.toggle();
	patchDraft('tab', { failure: { code: 'no_such_file', generic: false } });
	flushSync();
	expect(history.open).toBe(true);
	patchDraft('tab', { failure: { code: 'no_such_file', generic: false, bringIntoView: true } });
	flushSync();
	expect(history.open).toBe(false);
	docSaveDrafts.set({});
	dispose();
});

it('offers History only for the tab whose open said it has history, and mirrors a pending restore', () => {
	let key = $state('tab');
	let history!: ReturnType<typeof createViewerHistory>;
	const dispose = $effect.root(() => {
		history = createViewerHistory({ key: () => key, target: () => target, closeComments: vi.fn(), columnShown: () => false, showColumn: vi.fn(), root: () => undefined });
	});
	flushSync();
	expect(history.available).toBe(false);
	history.setAvailable(true, target.path);
	history.setRestoring(true);
	expect(history.available).toBe(true);
	expect(history.restoring).toBe(true);
	history.setRestoring(false);
	key = 'other-tab';
	flushSync();
	expect(history.available).toBe(false);
	expect(history.restoring).toBe(false);
	dispose();
});

it('saves pending typing first and asks the server to restore against what was saved', async () => {
	const order: string[] = [];
	vi.mocked(flushDraft).mockImplementation(async () => { order.push('flush'); return true; });
	vi.mocked(restoreVersion).mockImplementation(async () => { order.push('restore'); return { version: 'b'.repeat(40), sha256: 'new' }; });
	const { history, dispose } = create();
	await history.restore(version);
	expect(order).toEqual(['flush', 'restore']);
	expect(restoreVersion).toHaveBeenCalledExactlyOnceWith(target, version.id, 'after-flush');
	dispose();
});

it('restores a live document against the same SHA-256 by software when the browser has no WebCrypto', async () => {
	const shown = 'Live téxt 🙂.\r\n';
	vi.stubGlobal('crypto', {});
	const { history, dispose } = create(() => shown);
	await history.restore(version);
	expect(restoreVersion).toHaveBeenCalledExactlyOnceWith(target, version.id, createHash('sha256').update(shown, 'utf8').digest('hex'));
	dispose();
});

it('restores an open live document against the full SHA-256 of the text it shows', async () => {
	const shown = 'Live text.\n';
	const { history, dispose } = create(() => shown);
	await history.restore(version);
	const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(shown));
	const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
	expect(restoreVersion).toHaveBeenCalledExactlyOnceWith(target, version.id, hex);
	dispose();
});

it.each([
	['refused', () => vi.mocked(flushDraft).mockResolvedValue(false)],
	['offline', () => vi.mocked(flushDraft).mockRejectedValue(new TypeError('offline'))],
])('sends nothing and names the cause when pending typing could not be saved first (%s)', async (_case, arrange) => {
	arrange();
	const { history, dispose } = create();
	await expect(history.restore(version)).rejects.toMatchObject({ kind: 'unsaved_typing' });
	expect(restoreVersion).not.toHaveBeenCalled();
	dispose();
});

it('names a missing saved revision as a document still loading', async () => {
	vi.mocked(existingDraft).mockReturnValue(undefined);
	const { history, dispose } = create();
	await expect(history.restore(version)).rejects.toMatchObject({ kind: 'not_loaded' });
	expect(restoreVersion).not.toHaveBeenCalled();
	dispose();
});

function createWithColumn(initial: { shown: boolean }) {
	const showColumn = vi.fn();
	let history!: ReturnType<typeof createViewerHistory>;
	const dispose = $effect.root(() => {
		history = createViewerHistory({ key: () => 'tab', target: () => target, closeComments: vi.fn(() => { initial.shown = false; }), columnShown: () => initial.shown, showColumn, root: () => undefined });
	});
	flushSync();
	return { history, dispose, showColumn };
}

it('brings the margin column back when History closes, if it was up when History opened', async () => {
	const column = { shown: true };
	const { history, dispose, showColumn } = createWithColumn(column);
	history.toggle();
	expect(history.open).toBe(true);
	await tick();
	expect(showColumn).not.toHaveBeenCalled();
	history.toggle();
	expect(history.open).toBe(false);
	expect(showColumn).not.toHaveBeenCalled();
	await tick();
	expect(showColumn).toHaveBeenCalledTimes(1);
	dispose();
});

it('brings the column back when History is closed from its own Close button too, and only once', async () => {
	const { history, dispose, showColumn } = createWithColumn({ shown: true });
	history.toggle();
	history.close();
	history.close();
	await tick();
	expect(showColumn).toHaveBeenCalledTimes(1);
	dispose();
});

it('leaves the column closed when it was not up before History opened', async () => {
	const { history, dispose, showColumn } = createWithColumn({ shown: false });
	history.toggle();
	history.toggle();
	await tick();
	expect(showColumn).not.toHaveBeenCalled();
	dispose();
});

it('does not remember a column from an earlier opening', async () => {
	const column = { shown: true };
	const { history, dispose, showColumn } = createWithColumn(column);
	history.toggle(); history.toggle();
	await tick();
	showColumn.mockClear();
	column.shown = false;
	history.toggle(); history.toggle();
	await tick();
	expect(showColumn).not.toHaveBeenCalled();
	dispose();
});

describe('a recorded file whose latest state holds no version', () => {
	type Target = typeof target;
	let file = target, other = target, count = 0;
	let shown = $state<Target | null>(null);
	let answers: { path: string; versions: (count: number) => Promise<void>; fail: () => Promise<void> }[] = [];
	let history: ReturnType<typeof createViewerHistory>;
	let dispose: () => void;
	const settled = async () => { await tick(); await Promise.resolve(); await tick(); flushSync(); };
	const show = (next: Target | null) => { shown = next; flushSync(); };
	/** The open's answer for the shown document when its latest state holds no version. */
	const opened = () => { history.setAvailable(false, shown!.path); flushSync(); };
	const wrote = (of: Target) => { versionRecorded(of.path); flushSync(); };

	beforeEach(() => {
		// What the page knows lasts as long as the page, so each case has files of its own.
		count += 1; answers = [];
		file = { ...target, path: `/file-${count}.md` };
		other = { ...target, instanceId: 'other-tab', path: `/other-${count}.md` };
		shown = file;
		vi.mocked(fetchHistory).mockImplementation((of) => new Promise((resolve, reject) => {
			answers.push({ path: of.path, versions: (found) => { resolve({ versions: Array(found).fill(version), truncated: false }); return settled(); },
				fail: () => { reject(new TypeError('offline')); return settled(); } });
		}));
		dispose = $effect.root(() => {
			history = createViewerHistory({ key: () => shown ? `${shown.instanceId}|${shown.path}` : '', target: () => shown, closeComments: vi.fn(), columnShown: () => false, showColumn: vi.fn(), root: () => undefined });
		});
		flushSync();
	});
	afterEach(() => { dispose(); vi.restoreAllMocks(); });

	it('asks the version list and offers History when it holds one, then asks no more', async () => {
		opened();
		expect(history.available).toBe(false);
		expect(answers.map(({ path }) => path)).toEqual([file.path]);
		await answers[0].versions(1);
		expect(history.available).toBe(true);
		opened();
		expect(history.available).toBe(true);
		expect(answers).toHaveLength(1);
	});

	it('asks once however often the document reloads or is opened again, while it has no version', async () => {
		opened(); opened();
		await answers[0].versions(0);
		opened();
		show(null); show(file);
		opened();
		expect(history.available).toBe(false);
		expect(answers).toHaveLength(1);
	});

	it('starts no second question when the person switches away and back while the first is out', async () => {
		opened();
		show(other); show(file);
		opened();
		expect(answers.map(({ path }) => path)).toEqual([file.path]);
		await answers[0].versions(1);
		expect(history.available).toBe(true);
	});

	it('gives an answer to the document it was asked about, whatever is shown when it lands', async () => {
		opened();
		show(other); opened();
		expect(answers.map(({ path }) => path)).toEqual([file.path, other.path]);
		await answers[0].versions(1);
		expect(history.available).toBe(false);
		show(file); opened();
		expect(history.available).toBe(true);
		expect(answers).toHaveLength(2);
	});

	it('offers History once a write recorded a version, whatever the question answers later', async () => {
		opened();
		wrote(file);
		expect(history.available).toBe(true);
		await answers[0].versions(0);
		expect(history.available).toBe(true);
	});

	it('keeps a write that is answered after a switch with the file it wrote', () => {
		opened();
		show(other); opened();
		wrote(file);
		expect(history.available).toBe(false);
		show(file); opened();
		expect(history.available).toBe(true);
	});

	it('does not offer History at the new path of a moved file, where no version is recorded', async () => {
		opened();
		wrote(file);
		expect(history.available).toBe(true);
		const moved = { ...file, path: `/moved-${count}.md` };
		show(moved);
		expect(history.available).toBe(false);
		opened();
		await answers.at(-1)!.versions(0);
		expect(history.available).toBe(false);
		wrote(moved);
		expect(history.available).toBe(true);
	});

	it('offers History for a tab opened through a link once the live document names the file itself', () => {
		history.setAvailable(false, `/real-${count}.md`); flushSync();
		expect(history.available).toBe(false);
		versionRecorded(`/real-${count}.md`); flushSync();
		expect(history.available).toBe(true);
	});

	it('asks nothing for a file never recorded, or one whose open already found a version', () => {
		history.setAvailable(false, null);
		wrote(file);
		expect(history.available).toBe(false);
		history.setAvailable(true, file.path);
		expect(answers).toHaveLength(0);
	});

	it('leaves History absent when the question fails, without asking again, until a write records a version', async () => {
		vi.spyOn(console, 'warn').mockImplementation(() => {});
		opened();
		await answers[0].fail();
		opened();
		expect(history.available).toBe(false);
		expect(answers).toHaveLength(1);
		wrote(file);
		expect(history.available).toBe(true);
	});
});
