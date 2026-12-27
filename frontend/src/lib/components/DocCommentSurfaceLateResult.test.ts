import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, get, writable } from 'svelte/store';

const mocks = vi.hoisted(() => ({
	decideSuggestion: vi.fn(), flushDraft: vi.fn(), seedDraft: vi.fn(), loadComments: vi.fn(),
}));
vi.mock('$lib/api/commentSuggestions', async (importOriginal) => ({
	...await importOriginal<typeof import('$lib/api/commentSuggestions')>(), decideSuggestion: mocks.decideSuggestion,
}));
vi.mock('$lib/stores/docSaveQueue', () => ({ flushDraft: mocks.flushDraft, seedDraft: mocks.seedDraft }));
vi.mock('$lib/stores/docComments', () => ({ docComments: { subscribe: (run: (value: object) => void) => { run({}); return () => {}; } }, loadComments: mocks.loadComments }));

import DocCommentSurface from './DocCommentSurface.svelte';
import { SuggestionRefused } from '$lib/api/commentSuggestions';
import { suggestionRefusals } from '$lib/stores/suggestionRefusals';
import { keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';

// Replies being typed outlive a surface, as on a page; each test is a fresh page.
afterEach(() => keptCommentDrafts.reset());

const first = { instanceId: 'tab-1', path: 'notes.md', name: 'Notes', projectId: 'project-1', threadId: 'thread-1', artifactId: 'artifact-1' };
const second = { ...first, instanceId: 'tab-2', path: 'other.md', name: 'Other', artifactId: 'artifact-2' };
const suggestion = {
	id: 'comment-1', anchor: 'old text', author: 'agent-1', authorKind: 'agent' as const,
	text: 'Prefer this wording', at: 'now', resolved: false, replacement: 'new text', replies: [],
};
const secondSuggestion = { ...suggestion, id: 'comment-2', anchor: 'other text' };

// The viewer is one component for every tab, so the document and the surface can change under a decision still running.
const shown = writable(first);
const surface = writable<{ kind: 'list' } | null>({ kind: 'list' });
const shownNow = fromStore(shown), surfaceNow = fromStore(surface);
let host: HTMLElement;
let component: Record<string, unknown> | null = null;
const onSuggestionAccepted = vi.fn(), onSuggestionBusy = vi.fn();

/** `narrow`: the sheet, where the list keeps Accept all; beside the margin column it is the review bar's. */
function render(narrow = false) {
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(DocCommentSurface, {
		target: host,
		props: Object.defineProperties({
			state: { kind: 'list' }, anchor: document.createElement('button'), narrow,
			comments: [suggestion, secondSuggestion], focusedId: null, draft: null, onClose: vi.fn(), restoreFocus: vi.fn(),
			onFocus: vi.fn(), onSubmit: vi.fn(), onReply: vi.fn(), onResolve: vi.fn(), onAgree: vi.fn(),
			target: first, artifactId: first.artifactId, onSuggestionAccepted, onSuggestionBusy,
		}, Object.getOwnPropertyDescriptors({
			get state() { return surfaceNow.current; },
			get target() { return shownNow.current; },
			get artifactId() { return shownNow.current.artifactId; },
		})),
	});
	flushSync();
}
/** A decision whose request the test settles by hand, after `meanwhile` has happened. */
function pendingDecision() {
	let succeed!: (result: unknown) => void, fail!: (error: Error) => void;
	mocks.flushDraft.mockResolvedValue(true);
	mocks.loadComments.mockResolvedValue(undefined);
	mocks.decideSuggestion.mockImplementation(() => new Promise((resolve, reject) => { succeed = resolve; fail = reject; }));
	return { succeed: (result: unknown) => succeed(result), fail: (error: Error) => fail(error) };
}
async function settled() {
	// Settled means no longer busy; the call also names the suggestion it held, which these cases don't check.
	await vi.waitFor(() => expect(onSuggestionBusy.mock.lastCall?.[0]).toBe(false));
	await new Promise((done) => setTimeout(done));
	flushSync();
}
// The margin column's exit takes a frame, as in the viewer, where closing and opening are separate events: reopening in the same step would find the column still leaving.
const nextFrame = () => new Promise((done) => setTimeout(done, 20));
async function reopen() {
	surface.set(null); flushSync();
	await nextFrame(); flushSync();
	surface.set({ kind: 'list' }); flushSync();
}
// What the viewer does on a tab switch: it closes the surface and shows the other document; the user opens its comments.
async function switchDocument() {
	surface.set(null); shown.set(second); flushSync();
	await nextFrame(); flushSync();
	surface.set({ kind: 'list' }); flushSync();
}
const meanwhile = [
	{ what: 'nothing changed', act: async () => {}, sameOpening: true, sameDocument: true },
	{ what: 'the surface closed and reopened', act: reopen, sameOpening: false, sameDocument: true },
	{ what: 'the document changed', act: switchDocument, sameOpening: false, sameDocument: false },
];

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host?.remove();
	shown.set(first); surface.set({ kind: 'list' }); suggestionRefusals.set({});
	vi.resetAllMocks();
});

describe('a decision that settles after the surface moved on', () => {
	it.each(meanwhile)('accept-all fails after $what: shown only on the opening that started it', async ({ act, sameOpening }) => {
		const decision = pendingDecision();
		render(true);
		document.body.querySelector<HTMLButtonElement>('.suggestion-status button')!.click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		await act();
		decision.fail(new Error('The document could not be saved'));
		await settled();
		expect(document.body.querySelector('.suggestion-error')?.textContent ?? null).toBe(sameOpening ? 'Couldn’t accept the suggestions. Try again.' : null);
	});

	it.each(meanwhile)('a reject fails after $what: shown only on the opening that started it', async ({ act, sameOpening }) => {
		const decision = pendingDecision();
		render();
		host.querySelector<HTMLButtonElement>('[data-comment-id="comment-1"] .ct-suggestion-actions .ct-link')!.click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		await act();
		decision.fail(new Error('Network down'));
		await settled();
		expect(host.querySelector('[role="alert"]')?.textContent ?? null).toBe(sameOpening ? 'Couldn’t reject this suggestion. Try again.' : null);
	});

	it.each(meanwhile)('an accept refused with 409 after $what: recorded only on the opening that started it', async ({ act, sameOpening }) => {
		const decision = pendingDecision();
		render();
		host.querySelector<HTMLButtonElement>('[data-comment-id="comment-1"] .ct-suggestion-accept')!.click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		await act();
		decision.fail(new SuggestionRefused('The text changed on the server', 409, 'stale'));
		await settled();
		expect(get(suggestionRefusals)).toEqual(sameOpening ? { 'artifact-1': { 'comment-1': { message: 'The text changed on the server', kind: 'stale' } } } : {});
	});

	it.each(meanwhile)('accept-all succeeds after $what: its text goes to its own document', async ({ act, sameOpening, sameDocument }) => {
		const decision = pendingDecision();
		render(true);
		document.body.querySelector<HTMLButtonElement>('.suggestion-status button')!.click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		await act();
		decision.succeed({ accepted: ['comment-1'], skipped: [{ id: 'comment-2', reason: 'overlaps an earlier suggestion' }], text: 'accepted document', revision: 'r3' });
		await settled();
		// The draft and the comments that are refreshed are the first document's, whichever one is shown now.
		expect(mocks.flushDraft).toHaveBeenCalledExactlyOnceWith(first);
		expect(mocks.seedDraft).toHaveBeenCalledExactlyOnceWith(first, 'accepted document', 'r3', false);
		expect(mocks.loadComments).toHaveBeenCalledExactlyOnceWith('artifact-1');
		// Closing the surface does not change which document is on screen; switching tabs does.
		expect(onSuggestionAccepted.mock.calls).toEqual(sameDocument ? [['accepted document']] : []);
		expect(document.body.textContent?.includes('1 skipped')).toBe(sameOpening);
	});

	it.each(meanwhile.slice(1))('a skipped list from a finished accept-all is gone after $what', async ({ act }) => {
		const decision = pendingDecision();
		render(true);
		document.body.querySelector<HTMLButtonElement>('.suggestion-status button')!.click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		decision.succeed({ accepted: ['comment-1'], skipped: [{ id: 'comment-2', reason: 'overlaps an earlier suggestion' }], text: 'accepted document', revision: 'r3' });
		await settled();
		expect(document.body.textContent?.includes('1 skipped')).toBe(true);
		// Its reasons are about the first document's suggestions, so they do not stay on what replaced it.
		await act();
		expect(document.body.textContent?.includes('1 skipped')).toBe(false);
	});

	it.each(meanwhile.slice(1))('an accept-all still running after $what is not shown as running, but still blocks another', async ({ act }) => {
		const decision = pendingDecision();
		render(true);
		const acceptAll = () => document.body.querySelector<HTMLButtonElement>('.suggestion-status button')!;
		acceptAll().click();
		await vi.waitFor(() => expect(mocks.decideSuggestion).toHaveBeenCalled());
		flushSync();
		expect(acceptAll().textContent).toBe('Accepting…');
		await act();
		// The request is the first document's; one at a time, so the button stays disabled wherever it is shown.
		expect(acceptAll().textContent).toBe('Accept suggestions');
		expect(acceptAll().disabled).toBe(true);
		decision.succeed({ accepted: ['comment-1', 'comment-2'], skipped: [], text: 'accepted document', revision: 'r3' });
		await settled();
		expect(acceptAll().disabled).toBe(false);
	});
});
