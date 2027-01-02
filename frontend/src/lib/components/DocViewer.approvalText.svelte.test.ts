import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import DocViewer from './DocViewer.svelte';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import type { ReviewBarRead } from '$lib/api/reviewBar';
import { createHash } from 'node:crypto';
import { resetReviewBarForTests } from '$lib/reviewBarState.svelte';
import { connectionState } from '$lib/stores/connection';
import { DocOpenError } from '$lib/docOpenRefusal';
import { clearDraft } from '$lib/stores/docSaveQueue';

const api = vi.hoisted(() => ({ fetchContent: vi.fn(), fetchRevision: vi.fn(), fetchComments: vi.fn() }));
const review = vi.hoisted(() => ({ fetchReviewBar: vi.fn(), answerReview: vi.fn() }));
vi.mock('$lib/api/docs', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/docs')>(), ...api }));
vi.mock('$lib/api/reviewBar', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/reviewBar')>(), ...review }));
vi.mock('$lib/stores/deviceDocument', () => ({ DeviceDocument: class {
	ready = Promise.resolve(); saved = true; error = ''; destroy = async () => {};
	subscribe(listener: (copy: unknown) => void) { listener(this); return () => {}; }
} }));
vi.mock('$lib/stores/liveDocuments', async importOriginal => ({ ...await importOriginal<typeof import('$lib/stores/liveDocuments')>(), openLiveDocument: vi.fn(async () => null) }));
vi.mock('$lib/stores/deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));

const ASK: ReviewBarRead = {
	ask_raised: true, hold_ids: ['h1'], ask_reason: 'Is the rollout plan right?', ask_raised_at: '2026-11-16T10:00:00',
	asker: { id: 'a1', name: 'Docs agent' }, other_askers: [], other_asks: [], other_request_count: 0,
	round_feedback_count: 0, round_feedback_counts: { comments: 0, suggestions: 0, edits: 0 },
};
const ALPHA = 'Alpha opens the plan.\n';
const sha = (text: string) => createHash('sha256').update(text, 'utf8').digest('hex');
const doc = (id: string): DocViewerTarget => ({ instanceId: `tab-${id}`, path: `/documents/${id}.md`, name: `${id}.md`, projectId: 'project', threadId: 'thread', artifactId: id });
const content = (id: string, text: string) => ({ text, writable: true, artifact: { id }, freshness: null });
const never = () => new Promise<never>(() => {});

let host: HTMLElement;
let component: ReturnType<typeof mount> | undefined;

const button = () => [...host.querySelectorAll<HTMLButtonElement>('[aria-label="Review request"] button')].find((b) => b.textContent?.trim() === 'Approve');
let props: { target: DocViewerTarget };
async function open() {
	const shown = $state({ target: doc('doc-alpha') });
	props = shown;
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(DocViewer, { target: host, props });
	flushSync();
	await vi.waitFor(() => expect(button()).toBeDefined());
}
/** What the press sent after the verdict's own arguments: the hash, or nothing. */
async function approve(): Promise<unknown[]> {
	await vi.waitFor(() => expect(button()?.disabled).toBe(false));
	button()!.click();
	await vi.waitFor(() => expect(review.answerReview).toHaveBeenCalled());
	return review.answerReview.mock.calls[0].slice(4);
}

beforeEach(() => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('IntersectionObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ open_count: 0, undelivered_batches: [], reviews: [], reviewers: [] }), { status: 200 })));
	HTMLElement.prototype.scrollIntoView = vi.fn();
	Range.prototype.getClientRects = vi.fn(() => [] as unknown as DOMRectList);
	Range.prototype.getBoundingClientRect = vi.fn(() => new DOMRect());
	api.fetchComments.mockResolvedValue({ comments: [], feedback: { open_count: 0, owner_label: null, undelivered_batches: [] } });
	api.fetchContent.mockResolvedValue(content('doc-alpha', ALPHA));
	api.fetchRevision.mockResolvedValue({ exists: true, writable: true, artifact_id: 'doc-alpha', freshness: null });
	review.fetchReviewBar.mockResolvedValue(ASK);
	review.answerReview.mockImplementation(never);
	connectionState.set('connected');
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	host?.remove();
	clearDraft(doc('doc-alpha'));
	clearDraft(doc('doc-beta'));
	resetReviewBarForTests();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	for (const mock of [...Object.values(api), ...Object.values(review)]) mock.mockReset();
});

it('names the text on screen by its own hash', async () => {
	await open();
	await vi.waitFor(() => expect(host.textContent).toContain('Alpha opens the plan.'));
	expect(await approve()).toEqual([sha(ALPHA)]);
});

it('names a file with a byte order mark and Windows line endings as the file stores it', async () => {
	const stored = '\uFEFFAlpha opens the plan.\r\nBeta follows.\r\n';
	api.fetchContent.mockResolvedValue(content('doc-alpha', stored));
	await open();
	await vi.waitFor(() => expect(host.textContent).toContain('Beta follows.'));
	expect(await approve()).toEqual([sha(stored)]);
});

it('sends no hash while the document is still loading', async () => {
	api.fetchContent.mockImplementation(never);
	await open();
	expect(await approve()).toEqual([]);
});

it('sends no hash for a document the viewer cannot show', async () => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	api.fetchContent.mockRejectedValue(new Error('413: File too large for the doc editor'));
	await open();
	await vi.waitFor(() => expect(host.textContent).toContain('Retry'));
	expect(await approve()).toEqual([]);
});

it('sends no hash where a refused open has nothing to show', async () => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	api.fetchContent.mockRejectedValue(new DocOpenError({ code: 'store_unavailable', title: 'Unavailable', message: 'Not now.' }));
	await open();
	await vi.waitFor(() => expect(host.textContent).toContain('Not now.'));
	expect(await approve()).toEqual([]);
});

it('sends no hash of the last document in the moment after switching to another', async () => {
	await open();
	await vi.waitFor(() => expect(host.textContent).toContain('Alpha opens the plan.'));
	api.fetchContent.mockImplementation(never);
	props.target = doc('doc-beta');
	flushSync();
	await vi.waitFor(() => expect(review.fetchReviewBar).toHaveBeenLastCalledWith('doc-beta'));
	await vi.waitFor(() => expect(button()).toBeDefined());
	expect(await approve()).toEqual([]);
	expect(review.answerReview.mock.calls[0][0]).toBe('doc-beta');
});
