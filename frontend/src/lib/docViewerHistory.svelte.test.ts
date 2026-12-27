import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, tick } from 'svelte';
import { createViewerHistory } from './docViewerHistory.svelte';
import { fetchHistory, restoreVersion } from '$lib/docHistory';
import { existingDraft, flushDraft } from '$lib/stores/docSaveQueue';
import { emitProductEvent } from '$lib/product_events';
import { docSaveDrafts, patchDraft } from '$lib/stores/docSaveDrafts';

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
	history.setAvailable(true, true);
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
	const other = { ...target, instanceId: 'other-tab', path: '/other.md', name: 'other.md' };
	let shown = $state<typeof target | null>(target);
	let answers: { path: string; versions: (count: number) => Promise<void>; fail: () => Promise<void> }[] = [];
	let history: ReturnType<typeof createViewerHistory>;
	let dispose: () => void;
	const settled = async () => { await tick(); await Promise.resolve(); await tick(); flushSync(); };
	/** The tab's draft after a write; `versioned` when the write said it recorded a version. */
	const wrote = (versioned: boolean, of = target) => { docSaveDrafts.set({ [of.instanceId]: { target: of, editText: 'a', savedText: 'a', status: 'saved', error: '', versioned } as never }); flushSync(); };

	beforeEach(() => {
		shown = target; answers = [];
		docSaveDrafts.set({});
		vi.mocked(fetchHistory).mockImplementation((of) => new Promise((resolve, reject) => {
			answers.push({ path: of.path, versions: (count) => { resolve({ versions: Array(count).fill(version), truncated: false }); return settled(); },
				fail: () => { reject(new TypeError('offline')); return settled(); } });
		}));
		dispose = $effect.root(() => {
			history = createViewerHistory({ key: () => shown?.path ?? '', target: () => shown, closeComments: vi.fn(), columnShown: () => false, showColumn: vi.fn(), root: () => undefined });
		});
		flushSync();
	});
	afterEach(() => { dispose(); docSaveDrafts.set({}); vi.restoreAllMocks(); });

	it('asks the version list once and offers History when it holds one, then asks no more', async () => {
		history.setAvailable(false, true);
		expect(history.available).toBe(false);
		expect(answers.map(({ path }) => path)).toEqual(['/file.md']);
		await answers[0].versions(1);
		expect(history.available).toBe(true);
		// A reload's quick look still finds nothing in the latest state; the versions found stay offered.
		history.setAvailable(false, true);
		expect(history.available).toBe(true);
		expect(answers).toHaveLength(1);
	});

	it('offers History after any write that recorded a version, however many before it recorded none, and never asks', async () => {
		history.setAvailable(false, true);
		await answers[0].versions(0);
		wrote(false); wrote(false);
		expect(history.available).toBe(false);
		wrote(true);
		expect(history.available).toBe(true);
		expect(answers).toHaveLength(1);
	});

	it('offers History once the live document says a write recorded a version', async () => {
		history.setAvailable(false, true);
		await answers[0].versions(0);
		history.versionRecorded();
		expect(history.available).toBe(true);
		expect(answers).toHaveLength(1);
	});

	it('keeps History when the open answers none after the version was recorded', async () => {
		history.setAvailable(false, true);
		wrote(true);
		await answers[0].versions(0);
		expect(history.available).toBe(true);
	});

	it('has one question out at a time, and asks afresh for the next opening', async () => {
		history.setAvailable(false, true);
		history.setAvailable(false, true);
		expect(answers).toHaveLength(1);
		await answers[0].versions(0);
		shown = null; flushSync();
		shown = target; flushSync();
		history.setAvailable(false, true);
		expect(answers).toHaveLength(2);
	});

	it('offers each document its own: one written with a version, then another', () => {
		docSaveDrafts.set({ tab: { target, versioned: true } as never, 'other-tab': { target: other, versioned: true } as never }); flushSync();
		expect(history.available).toBe(true);
		shown = other; flushSync();
		expect(history.available).toBe(true);
		docSaveDrafts.set({ tab: { target, versioned: true } as never }); flushSync();
		shown = null; flushSync();
		expect(history.available).toBe(false);
	});

	it('asks nothing for a file never recorded, or one whose open already found a version', () => {
		history.setAvailable(false, false);
		history.setAvailable(true, true);
		expect(answers).toHaveLength(0);
	});

	it('leaves History absent when the question fails, until a write records a version', async () => {
		vi.spyOn(console, 'warn').mockImplementation(() => {});
		history.setAvailable(false, true);
		await answers[0].fail();
		expect(history.available).toBe(false);
		expect(answers).toHaveLength(1);
		wrote(true);
		expect(history.available).toBe(true);
	});

	it('changes nothing with an answer that lands after another document opened, or after a close', async () => {
		history.setAvailable(false, true);
		shown = other; flushSync();
		history.setAvailable(false, true);
		expect(answers.map(({ path }) => path)).toEqual(['/file.md', '/other.md']);
		await answers[0].versions(1);
		expect(history.available).toBe(false);
		shown = null; flushSync();
		await answers[1].versions(1);
		expect(history.available).toBe(false);
	});
});
