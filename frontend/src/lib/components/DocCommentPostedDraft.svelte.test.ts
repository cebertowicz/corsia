import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import * as Y from 'yjs';
import { fromStore, get, writable } from 'svelte/store';
import type { DocComment } from '$lib/stores/docComments';
import { commentDraft, commentDraftScope, discardCommentDraft } from '$lib/stores/commentDraft';
import { documentDraftKey, keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';
import { createCommentSurfaceState } from '$lib/docCommentSurfaceState.svelte';
import { createViewerCommentDraft } from '$lib/docViewerCommentDraft.svelte';
import DocCommentSurface from './DocCommentSurface.svelte';

const post = vi.hoisted(() => ({ add: vi.fn() }));
vi.mock('$lib/stores/docComments', async (original) => ({
	...await original<typeof import('$lib/stores/docComments')>(), addComment: post.add,
}));
vi.mock('$lib/stores/commentSelection', async (original) => ({
	...await original<typeof import('$lib/stores/commentSelection')>(),
	captureComment: vi.fn(async (selection: { quote: string }) => ({ from: 0, to: selection.quote.length, quote: selection.quote, clientId: 'client' })),
}));

const target = { instanceId: 'tab', path: 'notes.md', name: 'Notes', projectId: 'project', threadId: null, artifactId: 'artifact' };
let host: HTMLElement;
let component: Record<string, unknown> | undefined;
let teardown: (() => void) | undefined;
afterEach(() => { if (component) unmount(component); teardown?.(); host?.remove(); discardCommentDraft(); keptCommentDrafts.reset(); vi.unstubAllGlobals(); });

it.each([[false, false], [false, true], [true, false], [true, true]])('keeps a new margin draft while a post is pending (live: %s, edited: %s)', async (live, edited) => {
	// This component test exercises the desktop margin composer.
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	host = document.createElement('div'); document.body.append(host);
	const surface = createCommentSurfaceState(() => {}, () => true);
	const liveDraft = fromStore(commentDraft);
	const doc = new Y.Doc(), text = doc.getText('text'); text.insert(0, 'alpha beta');
	const session = { artifactId: 'artifact', doc, text, releaseReservation: vi.fn() } as never;
	let finish!: (id: string) => void;
	post.add.mockReset().mockImplementation(() => new Promise<string>(resolve => { finish = resolve; }));
	let controller!: ReturnType<typeof createViewerCommentDraft>;
	teardown = $effect.root(() => {
		controller = createViewerCommentDraft({
			scope: () => commentDraftScope(target), target: () => target, draft: () => liveDraft.current,
			session: () => live ? session : undefined, generation: () => 0, text: () => 'alpha beta', isOpen: () => surface.state?.kind === 'draft',
			ensureArtifactId: async () => 'artifact', ready: () => false, offerFor: () => null,
			onStart: surface.openDraft, onClose: surface.close, awaitsMark: () => false,
		});
	});
	const scope = documentDraftKey(target);
	const comments = writable<DocComment[]>([]), liveComments = fromStore(comments);
	let settled = false;
	const onSubmit = async (text: string, tags: string[], mentions: import('./comments/mentionSelection').MentionOccurrence[]) => {
		const id = await controller.submit(text, tags, null, mentions);
		if (id) { comments.set([{ id, anchor: 'alpha', author: 'you', authorKind: 'user', text, at: 'now', resolved: false, replies: [] }]); surface.state = { kind: 'thread', id }; commentDraft.set(null); }
		settled = true;
	};
	component = mount(DocCommentSurface, { target: host, props: {
		get state() { return surface.state; }, get draft() { return liveDraft.current; }, get opened() { return surface.opened; },
		anchor: () => new DOMRect(100, 100, 10, 10), narrow: false, phone: false, draftOverColumn: true,
		get comments() { return liveComments.current; }, focusedId: null, onDraftBody: controller.setBody, onClose: surface.close, restoreFocus: () => {},
		onFocus: () => {}, onSubmit, onReply: async () => {}, onResolve: () => {}, onAgree: () => {}, target, artifactId: 'artifact', draftScope: scope,
	} });
	controller.select({ from: 0, to: 5, text: 'alpha', top: 100, left: 100 }); controller.start(); flushSync();
	const first = document.querySelector<HTMLTextAreaElement>('.composer textarea')!;
	expect(first).toBeTruthy();
	first.value = 'First comment'; first.dispatchEvent(new Event('input', { bubbles: true })); flushSync();
	document.querySelector<HTMLButtonElement>('.composer button.submit')!.click();
	await vi.waitFor(() => expect(post.add).toHaveBeenCalledOnce());
	comments.set([{ id: 'posted', anchor: 'alpha', author: 'you', authorKind: 'user', text: 'First comment', at: 'now', resolved: false, replies: [] }]);
	// The desktop offer can start a different passage while the first draft is still shown.
	controller.select({ from: 6, to: 10, text: 'beta', top: 100, left: 100 }); controller.start(); flushSync(); await tick();
	const next = document.querySelector<HTMLTextAreaElement>('.composer textarea')!;
	const nextValue = next?.value;
	if (edited) { next.value = 'Second comment'; next.dispatchEvent(new Event('input', { bubbles: true })); flushSync(); }
	finish('posted'); await vi.waitFor(() => expect(settled).toBe(true)); await tick(); flushSync();
	expect.soft(nextValue).toBe('');
	expect.soft(surface.state?.kind).toBe('draft');
	expect.soft(document.querySelector<HTMLTextAreaElement>('.composer textarea')?.value).toBe(edited ? 'Second comment' : '');
	expect.soft(get(commentDraft)?.text).toBe('beta');
	if (edited) expect.soft(keptCommentDrafts.get(get(commentDraft)?.key ?? '')?.body).toBe('Second comment');
});

it.each([false, true])('never reopens a comment whose post is still out when another draft is cancelled (live: %s)', async (live) => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	host = document.createElement('div'); document.body.append(host);
	const surface = createCommentSurfaceState(() => {}, () => true);
	const liveDraft = fromStore(commentDraft);
	const doc = new Y.Doc(), text = doc.getText('text'); text.insert(0, 'alpha beta');
	const session = { artifactId: 'artifact', doc, text, releaseReservation: vi.fn() } as never;
	let finish!: (id: string) => void;
	post.add.mockReset().mockImplementation(() => new Promise<string>(resolve => { finish = resolve; }));
	let controller!: ReturnType<typeof createViewerCommentDraft>;
	teardown = $effect.root(() => {
		controller = createViewerCommentDraft({
			scope: () => commentDraftScope(target), target: () => target, draft: () => liveDraft.current,
			session: () => live ? session : undefined, generation: () => 0, text: () => 'alpha beta', isOpen: () => surface.state?.kind === 'draft',
			ensureArtifactId: async () => 'artifact', ready: () => true, offerFor: () => ({ from: 0, to: 5, text: 'alpha', top: 100, left: 100 }),
			onStart: surface.openDraft, onClose: surface.close, awaitsMark: () => false,
		});
	});
	let settled = false;
	component = mount(DocCommentSurface, { target: host, props: {
		get state() { return surface.state; }, get draft() { return liveDraft.current; }, get opened() { return surface.opened; },
		anchor: () => new DOMRect(100, 100, 10, 10), narrow: false, phone: false, draftOverColumn: true,
		comments: [], focusedId: null, onDraftBody: controller.setBody, onClose: surface.close, restoreFocus: () => {},
		onFocus: () => {}, onSubmit: async (body: string) => { await controller.submit(body); settled = true; }, onReply: async () => {}, onResolve: () => {}, onAgree: () => {},
		target, artifactId: 'artifact', draftScope: documentDraftKey(target),
	} });
	controller.select({ from: 0, to: 5, text: 'alpha', top: 100, left: 100 }); controller.start(); flushSync();
	const first = document.querySelector<HTMLTextAreaElement>('.composer textarea')!;
	first.value = 'First comment'; first.dispatchEvent(new Event('input', { bubbles: true })); flushSync();
	document.querySelector<HTMLButtonElement>('.composer button.submit')!.click();
	await vi.waitFor(() => expect(post.add).toHaveBeenCalledOnce());
	// A second passage while the first is out, then Cancel on it.
	controller.select({ from: 6, to: 10, text: 'beta', top: 100, left: 100 }); controller.start(); flushSync(); await tick();
	controller.cancel(); flushSync(); await tick();
	expect.soft(get(commentDraft)?.body ?? '').not.toBe('First comment');
	finish('posted'); await vi.waitFor(() => expect(settled).toBe(true)); await tick(); flushSync();
	// Once it lands, no box holds the text the server already has.
	expect.soft(get(commentDraft)?.body ?? '').not.toBe('First comment');
	expect.soft(document.querySelector<HTMLTextAreaElement>('.composer textarea')?.value ?? '').not.toBe('First comment');
});
