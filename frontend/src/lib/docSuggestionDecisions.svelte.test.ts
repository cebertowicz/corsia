import { flushSync } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { DocViewerTarget } from '$lib/docViewerTarget';

const api = vi.hoisted(() => ({ decideSuggestion: vi.fn() }));
const comments = vi.hoisted(() => ({ loadComments: vi.fn() }));
const queue = vi.hoisted(() => ({ flushDraft: vi.fn(), seedDraft: vi.fn() }));
const versions = vi.hoisted(() => ({ versionRecorded: vi.fn() }));

vi.mock('$lib/api/commentSuggestions', async (importOriginal) => ({ ...(await importOriginal<typeof import('$lib/api/commentSuggestions')>()), decideSuggestion: api.decideSuggestion }));
vi.mock('$lib/stores/docComments', () => ({ ...comments, docComments: { subscribe: () => () => {} } }));
vi.mock('$lib/stores/docSaveQueue', () => queue);
vi.mock('$lib/stores/recordedVersions', () => versions);

import { SuggestionRefused } from '$lib/api/commentSuggestions';
import { createSuggestionDecisions } from './docSuggestionDecisions.svelte';
import { createSuggestionBusy } from './docViewerSuggestionHistory.svelte';

const target: DocViewerTarget = { instanceId: 'tab1', path: 'a.md', name: 'a.md', projectId: null, threadId: null, artifactId: 'art1' };
const FALLBACK = 'Couldn’t accept this suggestion. Try again.';

function setup(callbacks: { onSuggestionAccepted?: (text: string) => void; onDocumentChanged?: () => void; onSuggestionBusy?: (busy: boolean, id?: string) => void } = {}) {
	let decisions!: ReturnType<typeof createSuggestionDecisions>;
	const stop = $effect.root(() => {
		decisions = createSuggestionDecisions({ comments: () => [], artifactId: () => 'art1', target: () => target, open: () => true, ...callbacks });
	});
	flushSync();
	return { decisions, stop };
}

describe('a suggestion decision the server applied or refused', () => {
	let error: ReturnType<typeof vi.spyOn>;
	beforeEach(() => {
		error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
		queue.flushDraft.mockResolvedValue(true);
		comments.loadComments.mockResolvedValue(undefined);
		api.decideSuggestion.mockResolvedValue({ text: 'accepted text', revision: 'r2' });
	});
	afterEach(() => { vi.clearAllMocks(); error.mockRestore(); });

	it('passes the receipt for one accepted suggestion to the editor', async () => {
		api.decideSuggestion.mockResolvedValue({ text: 'accepted text', revision: 'r2', comment: { id: 'c1', decision_event_id: 'event' } });
		const onSuggestionAccepted = vi.fn();
		const test = setup({ onSuggestionAccepted });
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(onSuggestionAccepted).toHaveBeenCalledWith('accepted text', { eventId: 'event', ids: ['c1'] });
		} finally { test.stop(); }
	});

	it.each([['v1', true], [null, false]])('says whether the accept recorded a version of the file (%s)', async (version, versioned) => {
		api.decideSuggestion.mockResolvedValue({ text: 'accepted text', revision: 'r2', version });
		versions.versionRecorded.mockClear();
		const test = setup({});
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(versions.versionRecorded.mock.calls).toEqual(versioned ? [['a.md']] : []);
		} finally { test.stop(); }
	});

	it('passes the author batch receipt and its accepted ids to the editor', async () => {
		api.decideSuggestion.mockResolvedValue({ text: 'accepted text', revision: 'r2', comment: { accepted: ['c1', 'c2'], decision_event_id: 'batch', skipped: [] } });
		const onSuggestionAccepted = vi.fn();
		const test = setup({ onSuggestionAccepted });
		try {
			await test.decisions.acceptAllFrom('ana', 'c1');
			expect(onSuggestionAccepted).toHaveBeenCalledWith('accepted text', { eventId: 'batch', ids: ['c1', 'c2'] });
		} finally { test.stop(); }
	});

	it('shows no error and logs when this side’s follow-up throws after the server applied the accept', async () => {
		const onDocumentChanged = vi.fn();
		const failure = new Error('editor gone');
		const test = setup({ onSuggestionAccepted: () => { throw failure; }, onDocumentChanged });
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(test.decisions.outcome.errors.c1).toBe('');
			expect(error).toHaveBeenCalledWith('[suggestion decision] follow-up after the server applied it failed', { id: 'c1', decision: 'accept', allFromAuthor: false }, failure);
			expect(onDocumentChanged).toHaveBeenCalledOnce();
		} finally { test.stop(); }
	});

	it('reads the comments again, with no error, when loading them throws after the server applied the decision', async () => {
		comments.loadComments.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(undefined);
		const onDocumentChanged = vi.fn();
		const test = setup({ onDocumentChanged });
		try {
			await test.decisions.decideOne('c1', 'reject');
			expect(test.decisions.outcome.errors.c1).toBe('');
			expect(onDocumentChanged).toHaveBeenCalledOnce();
		} finally { test.stop(); }
	});

	it('still shows the fallback and logs when the request never got an answer', async () => {
		const failure = new TypeError('Failed to fetch');
		api.decideSuggestion.mockRejectedValue(failure);
		const test = setup();
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(test.decisions.outcome.errors.c1).toBe(FALLBACK);
			expect(error).toHaveBeenCalledWith('[suggestion decision] failed', { id: 'c1', decision: 'accept' }, failure);
		} finally { test.stop(); }
	});

	it('logs an accept-all failure with its author scope', async () => {
		const failure = new TypeError('Failed to fetch');
		api.decideSuggestion.mockRejectedValue(failure);
		const test = setup();
		try {
			await test.decisions.acceptAllFrom('ana', 'c1');
			expect(test.decisions.outcome.acceptAllError).toBe('Couldn’t accept the suggestions. Try again.');
			expect(error).toHaveBeenCalledWith('[suggestion decision] failed', { id: 'c1', decision: 'accept', allFromAuthor: true }, failure);
		} finally { test.stop(); }
	});

	// #3049: the editor turned writable when the first of two overlapping accepts answered, while the second was still running.
	it('keeps the viewer busy until the last of overlapping decisions ends, marking the one still running', async () => {
		const answers: Record<string, (value: unknown) => void> = {};
		api.decideSuggestion.mockImplementation((id: string) => new Promise((resolve) => { answers[id] = resolve; }));
		let busy!: ReturnType<typeof createSuggestionBusy>;
		const root = $effect.root(() => { busy = createSuggestionBusy(); });
		// Wired as DocViewer wires it.
		const test = setup({ onSuggestionBusy: (held, id) => busy.hold(held, id) });
		try {
			const first = test.decisions.decideOne('c1', 'accept');
			const second = test.decisions.decideOne('c2', 'accept');
			const reject = test.decisions.decideOne('c3', 'reject');
			// A reject saves nothing first, so it can reach the server before the accepts do.
			await vi.waitFor(() => expect(Object.keys(answers).sort()).toEqual(['c1', 'c2', 'c3']));
			expect(busy.id).toBe('');
			answers.c3({}); await reject;
			expect(busy.id).toBe('c2');
			answers.c1({ text: 'one', revision: 'r2' }); await first;
			expect(busy.id).toBe('c2');
			answers.c2({ text: 'two', revision: 'r3' }); await second;
			expect(busy.id).toBeNull();
		} finally { test.stop(); root(); }
	});

	it('releases a failed decision’s hold too', async () => {
		api.decideSuggestion.mockRejectedValue(new TypeError('Failed to fetch'));
		const onSuggestionBusy = vi.fn();
		const test = setup({ onSuggestionBusy });
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(onSuggestionBusy.mock.calls).toEqual([[true, 'c1'], [false, 'c1']]);
		} finally { test.stop(); }
	});

	it('shows the server’s own text for a refusal and does not log', async () => {
		api.decideSuggestion.mockRejectedValue(new SuggestionRefused('Someone already decided this.', 409, 'decided'));
		const test = setup();
		try {
			await test.decisions.decideOne('c1', 'accept');
			expect(test.decisions.outcome.errors.c1).toBe('Someone already decided this.');
			expect(error).not.toHaveBeenCalled();
			expect(comments.loadComments).toHaveBeenCalledWith('art1');
		} finally { test.stop(); }
	});
});
