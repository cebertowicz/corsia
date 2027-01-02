import { beforeEach, describe, expect, it, vi } from 'vitest';

import { acceptAllOpen, openSuggestionCount } from './docAcceptAll';
import { commentsInDocumentOrder } from './docCanvasComments';
import { SuggestionRefused } from '$lib/api/commentSuggestions';
import type { DocComment } from '$lib/stores/docComments';
import type { DocViewerTarget } from '$lib/docViewerTarget';

const mocks = vi.hoisted(() => ({ acceptAllSuggestions: vi.fn(), flushDraft: vi.fn(), seedDraft: vi.fn(), loadComments: vi.fn(), versionRecorded: vi.fn() }));
vi.mock('$lib/api/commentSuggestions', async (importOriginal) => ({ ...(await importOriginal<object>()), acceptAllSuggestions: mocks.acceptAllSuggestions }));
vi.mock('$lib/stores/docSaveQueue', () => ({ flushDraft: mocks.flushDraft, seedDraft: mocks.seedDraft }));
vi.mock('$lib/stores/recordedVersions', () => ({ versionRecorded: mocks.versionRecorded }));
vi.mock('$lib/stores/docComments', async (importOriginal) => ({ ...(await importOriginal<object>()), loadComments: mocks.loadComments }));

const target = { instanceId: 'tab-1', path: '/doc.md' } as DocViewerTarget;
const comment = (patch: Partial<DocComment>) => ({ resolved: false, orphaned: false, replacement: 'x', ...patch }) as DocComment;
const hooks = () => ({ onText: vi.fn(), onDocumentChanged: vi.fn() });

beforeEach(() => {
	Object.values(mocks).forEach((mock) => mock.mockReset());
	mocks.flushDraft.mockResolvedValue(true);
	mocks.loadComments.mockResolvedValue({});
});

describe('openSuggestionCount', () => {
	it('counts open suggestions, not comments, decided ones or orphaned ones', () => {
		expect(openSuggestionCount([
			comment({}), comment({ replacement: '' }), comment({ replacement: null }), comment({ resolved: true }), comment({ orphaned: true }),
		])).toBe(2);
	});

	it('leaves out a suggestion edited inside, which the server refuses as stale', () => {
		expect(openSuggestionCount([comment({}), comment({ textChanged: true })])).toBe(1);
	});

	it.each(['stale', 'no_such_file'] as const)('excludes a %s refusal from Accept all', (kind) => {
		const rows = [comment({ id: 'refused', anchor: 'quote', from: 0, to: 5, statusText: 'quote here' }), comment({ id: 'open', anchor: 'here', from: 6, to: 10, statusText: 'quote here' })];
		const projected = commentsInDocumentOrder(rows, 'quote here', { refused: { message: 'Refused', kind } });
		expect(openSuggestionCount(projected)).toBe(1);
	});
});

describe('acceptAllOpen', () => {
	it('saves the document, accepts, puts the accepted text on screen and reloads the comments', async () => {
		mocks.acceptAllSuggestions.mockResolvedValue({ accepted: ['c1'], skipped: [], text: 'new text', revision: 'r2' });
		const h = hooks();
		await expect(acceptAllOpen(() => target, 'art-1', h)).resolves.toBe(1);
		expect(mocks.flushDraft).toHaveBeenCalledWith(target);
		expect(mocks.acceptAllSuggestions).toHaveBeenCalledWith('art-1');
		expect(mocks.seedDraft).toHaveBeenCalledWith(target, 'new text', 'r2');
		expect(mocks.versionRecorded).not.toHaveBeenCalled();
		expect(h.onText).toHaveBeenCalledWith('new text');
		expect(mocks.loadComments).toHaveBeenCalledWith('art-1');
	});

	it('carries the batch receipt to the editor as one history step', async () => {
		mocks.acceptAllSuggestions.mockResolvedValue({ accepted: ['c1', 'c2'], decision_event_id: 'event', text: 'new text', revision: 'r2', version: 'v1' });
		const h = hooks();
		await acceptAllOpen(() => target, 'art-1', h);
		expect(mocks.seedDraft).toHaveBeenCalledWith(target, 'new text', 'r2');
		expect(mocks.versionRecorded).toHaveBeenCalledExactlyOnceWith('/doc.md');
		expect(h.onText).toHaveBeenCalledWith('new text', { eventId: 'event', ids: ['c1', 'c2'] });
	});

	it('changes nothing on screen when there was nothing to accept', async () => {
		mocks.acceptAllSuggestions.mockResolvedValue({ accepted: [], skipped: [], text: null, revision: null });
		const h = hooks();
		await expect(acceptAllOpen(() => target, 'art-1', h)).resolves.toBe(0);
		expect(h.onText).not.toHaveBeenCalled();
	});

	it('refuses to accept over text it could not save', async () => {
		mocks.flushDraft.mockResolvedValue(false);
		await expect(acceptAllOpen(() => target, 'art-1', hooks())).rejects.toThrow(/save the document/);
		expect(mocks.acceptAllSuggestions).not.toHaveBeenCalled();
	});

	it('reads the document again when the edit was applied but not recorded, and still fails', async () => {
		mocks.acceptAllSuggestions.mockRejectedValue(new SuggestionRefused('unrecorded', 409, 'unrecorded'));
		const h = hooks();
		await expect(acceptAllOpen(() => target, 'art-1', h)).rejects.toBeInstanceOf(SuggestionRefused);
		expect(h.onDocumentChanged).toHaveBeenCalled();
		expect(h.onText).not.toHaveBeenCalled();
	});

	it('counts the accept as done when only reading the comments again fails, and reads the document again', async () => {
		const log = vi.spyOn(console, 'error').mockImplementation(() => {});
		mocks.acceptAllSuggestions.mockResolvedValue({ accepted: ['c1', 'c2'], text: 'new text', revision: 'r2' });
		mocks.loadComments.mockRejectedValue(new Error('offline'));
		const h = hooks();
		await expect(acceptAllOpen(() => target, 'art-1', h)).resolves.toBe(2);
		expect(h.onText).toHaveBeenCalledWith('new text');
		expect(h.onDocumentChanged).toHaveBeenCalledTimes(1);
		log.mockRestore();
	});

	describe('once another tab is shown', () => {
		const other = { instanceId: 'tab-2', path: '/other.md' } as DocViewerTarget;
		function switching() {
			let now: DocViewerTarget = target;
			return { shown: () => now, leave: () => { now = other; } };
		}

		it('keeps the accepted text for its own tab and leaves the shown one alone', async () => {
			const tabs = switching();
			mocks.acceptAllSuggestions.mockImplementation(async () => { tabs.leave(); return { accepted: ['c1'], decision_event_id: 'event', text: 'new text', revision: 'r2', version: 'v1' }; });
			const h = hooks();
			await expect(acceptAllOpen(tabs.shown, 'art-1', h)).resolves.toBe(1);
			expect(mocks.seedDraft).toHaveBeenCalledWith(target, 'new text', 'r2');
			expect(mocks.versionRecorded).toHaveBeenCalledExactlyOnceWith('/doc.md');
			expect(h.onText).not.toHaveBeenCalled();
			expect(mocks.loadComments).toHaveBeenCalledWith('art-1');
		});

		it('reads its comments again, not the shown document, when the edit was applied but not recorded', async () => {
			const tabs = switching();
			mocks.acceptAllSuggestions.mockImplementation(async () => { tabs.leave(); throw new SuggestionRefused('unrecorded', 409, 'unrecorded'); });
			const h = hooks();
			await expect(acceptAllOpen(tabs.shown, 'art-1', h)).rejects.toBeInstanceOf(SuggestionRefused);
			expect(h.onDocumentChanged).not.toHaveBeenCalled();
			expect(mocks.loadComments).toHaveBeenCalledWith('art-1');
		});
	});
});

describe('the accepted text an approval names', () => {
	it('is told as soon as the server accepts, whatever tab is shown by then', async () => {
		mocks.acceptAllSuggestions.mockResolvedValue({ text: 'accepted text', revision: 'r2', accepted: ['c1'] });
		const shown = vi.fn().mockReturnValueOnce(target).mockReturnValue({ instanceId: 'tab-2', path: '/other.md' } as DocViewerTarget);
		const onAccepted = vi.fn();
		await acceptAllOpen(shown, 'artifact-1', { ...hooks(), onAccepted });
		expect(onAccepted).toHaveBeenCalledWith('accepted text');
	});

	it('is not told when the server had nothing to accept', async () => {
		mocks.acceptAllSuggestions.mockResolvedValue({ text: null, revision: null, accepted: [] });
		const onAccepted = vi.fn();
		await acceptAllOpen(() => target, 'artifact-1', { ...hooks(), onAccepted });
		expect(onAccepted).not.toHaveBeenCalled();
	});
});
