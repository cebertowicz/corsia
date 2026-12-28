import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { EditorView } from '@codemirror/view';
import DocViewer from './DocViewer.svelte';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import { connectionState } from '$lib/stores/connection';
import { commentLoads, docComments } from '$lib/stores/docComments';
import { focusedDocComment } from '$lib/stores/docCommentFocus';
import { clearDraft } from '$lib/stores/docSaveQueue';
import { suggestionLeftovers } from '$lib/stores/suggestionLeftovers';

const api = vi.hoisted(() => ({ fetchContent: vi.fn(), fetchRevision: vi.fn(), fetchComments: vi.fn() }));
vi.mock('$lib/api/docs', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/docs')>(), ...api }));
// A document without live editing: what is on screen is the saved file.
vi.mock('$lib/stores/liveDocuments', async importOriginal => ({ ...await importOriginal<typeof import('$lib/stores/liveDocuments')>(), openLiveDocument: vi.fn(async () => null) }));

const TEXT = 'Alpha opens the plan.\n\nBeta closes the plan.\n', ACCEPTED = 'Alpha opens the plan.\n\nGamma closes the plan.\n';
const AT = TEXT.indexOf('Beta');
const target: DocViewerTarget = { instanceId: 'refused-tab', path: '/documents/plan.md', name: 'plan.md', projectId: 'project', threadId: 'thread', artifactId: 'artifact' };
const SUGGESTION = {
	id: 'sug', artifact_id: 'artifact', parent_id: null, author: 'Maya Chen', author_kind: 'agent', body: 'Name it.', anchor_text: 'Beta', replacement: 'Gamma',
	from_off: AT, to_off: AT + 4, created_at: '2026-10-27T10:00:00Z', review: false, resolved: false, new_comment: true, new_reply_ids: [], replies: [],
};
const PUT_BACK = 'Couldn’t accept this suggestion. Try again.', KEPT = 'This change is already in the document.';
let host: HTMLElement, component: ReturnType<typeof mount> | undefined;
let refusal: Record<string, unknown>;
const file = (text: string) => ({ text, writable: true, artifact: { id: 'artifact' }, freshness: null });
const card = () => document.querySelector('[data-comment-id="sug"]');
const accept = () => [...card()?.querySelectorAll('button') ?? []].find(button => button.textContent?.trim() === 'Accept');
const text = () => host.querySelector('.cm-content')?.textContent;

beforeEach(async () => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('IntersectionObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async (url: string | URL | Request) => String(url instanceof Request ? url.url : url).includes('/decision')
		? new Response(JSON.stringify(refusal), { status: 409 })
		: new Response(JSON.stringify({ open_count: 0, undelivered_batches: [], reviews: [], reviewers: [] }), { status: 200 })));
	HTMLElement.prototype.scrollIntoView = vi.fn();
	Range.prototype.getClientRects = vi.fn(() => [] as unknown as DOMRectList);
	Range.prototype.getBoundingClientRect = vi.fn(() => new DOMRect());
	vi.spyOn(EditorView.prototype, 'coordsAtPos').mockReturnValue(null);
	connectionState.set('connected');
	api.fetchContent.mockResolvedValue(file(TEXT));
	api.fetchRevision.mockResolvedValue({ exists: true, writable: true, artifact_id: 'artifact', freshness: null });
	api.fetchComments.mockResolvedValue({ comments: [SUGGESTION], feedback: { open_count: 1, owner_label: null, undelivered_batches: [] } });
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(DocViewer, { target: host, props: { target } });
	flushSync();
	await vi.waitFor(() => expect(host.querySelector('[data-doc-jump] button')).not.toBeNull());
	host.querySelector<HTMLButtonElement>('[data-doc-jump] button')!.click();
	await vi.waitFor(() => expect(accept()).toBeDefined());
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	host.remove();
	clearDraft(target);
	docComments.set({}); commentLoads.set({}); suggestionLeftovers.set({}); focusedDocComment.set(null);
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	for (const mock of Object.values(api)) mock.mockReset();
});

describe('an Accept the server could not record, on a document without live editing', () => {
	it('says so on its card, with the comments still open and Accept offered again, once the text was put back', async () => {
		refusal = { detail: PUT_BACK, kind: 'unrecorded' };
		const reads = api.fetchContent.mock.calls.length;
		accept()!.click();
		await vi.waitFor(() => expect(api.fetchContent.mock.calls.length).toBeGreaterThan(reads));
		await vi.waitFor(() => expect(card()?.textContent).toContain(PUT_BACK));
		expect(accept()?.disabled).toBe(false);
		expect(text()).toContain('Beta closes the plan.');
	});

	it('shows the text that stayed and says so on its card, with the comments still open', async () => {
		refusal = { detail: KEPT, kind: 'unrecorded_kept', reference: 'ab12cd', landed: ['sug'] };
		api.fetchContent.mockResolvedValue(file(ACCEPTED));
		accept()!.click();
		await vi.waitFor(() => expect(text()).toContain('Gamma closes the plan.'));
		await vi.waitFor(() => expect(card()?.textContent).toContain(KEPT));
		expect(get(suggestionLeftovers).artifact?.sug).toBeDefined();
	});

	it('reads the document in full when it cannot be read in place', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		refusal = { detail: KEPT, kind: 'unrecorded_kept', reference: 'ab12cd', landed: ['sug'] };
		api.fetchContent.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(file(ACCEPTED));
		accept()!.click();
		await vi.waitFor(() => expect(text()).toContain('Gamma closes the plan.'));
	});
});
