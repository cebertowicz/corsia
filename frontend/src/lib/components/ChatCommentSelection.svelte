<script lang="ts">
	import { onMount, tick, untrack } from 'svelte';
	import { messages } from '$lib/stores/threads';
	import { chatPickKey, pickedComments } from '$lib/stores/docComments';
	import { needsAttention, replySending } from '$lib/chatCommentDelivery';
	import { chatCommentDrafts, chatPress } from '$lib/chatCommentDrafts.svelte';
	import { unsentComments } from '$lib/stores/unsentComments.svelte';
	import { bodyOf, KeptResume, rangeRect } from './chatKeptResume';
	import { clipChatSelection, chatTextPoint, sendCommentReply, type SendableChatComment, type ChatCommentAnchor } from '$lib/chatCommentAnchors';
	import { commentIdsAt, keepingSelection, unpaint, wrapRange } from '$lib/cm/widget-paint';
	import { chatCommentPlacement } from './chatCommentPlacement.svelte';
	import { commentHighlight, commentLanding, quoteLabel, messageBody } from './chatUnreadTargets';
	import { transcriptTextChanged } from './chatTranscriptMutations';
	import AdaptiveDrawer from './ui/AdaptiveDrawer.svelte';
	import Popover from './ui/Popover.svelte';
	import CommentComposer from './comments/CommentComposer.svelte';
	import ChatThreadSheet from './ChatThreadSheet.svelte';
	import { placeHighlightDot } from './comments/highlightDot';
	import { createChatSheetReveal } from '$lib/chatSheetReveal.svelte';
	import { keepAboveSheet, scrollArrowRect, transcriptBounds } from './chatCommentViewport';
	import { readerPlaced } from './messageListScrollControl';
	import { focusTrap } from '$lib/actions/focusTrap';
	import type { MarginComposer } from '$lib/docMarginSource';
	import { chatButtonPlace, coarsePointer } from '$lib/selectionButtonPlace';
	import './commentAnchors.css';

	let { threadId, onSendReply, surface, marginComments = false, selectedCommentId = $bindable(null), marginComposer = $bindable(null) }: { threadId: string | null; onSendReply: (reply: SendableChatComment) => Promise<void>; surface?: HTMLElement; /** The threads show as cards in the transcript's margin column, so a highlight picks its card instead of opening a popover. */ marginComments?: boolean; /** The thread whose margin card is picked, shared with the column. */ selectedCommentId?: string | null; /** The comment being written, drawn by the column as a card level with its text while the column is up. */ marginComposer?: MarginComposer | null } = $props();
	function messageRoot(): HTMLElement | null {
		return surface?.closest('.subagent-conversation')?.querySelector<HTMLElement>('.messages') ?? document.querySelector<HTMLElement>('.messages');
	}
	const threadBounds = () => transcriptBounds(messageRoot());
	// On a phone the comment-writing sheet covers the lower part of the transcript, so the passage it is about scrolls into the space above it.
	let sheet = $state<HTMLElement | null>(null);
	/** `unplaced`: a kept draft whose passage no longer reads as kept: its box opens at its message, on no text. */
	type Pick = { messageId: string; seq: number; anchor: ChatCommentAnchor; rect: DOMRect; root_user_message_id?: string; root_cid?: string; unplaced?: boolean };
	let pick = $state<Pick | null>(null);
	let draft = $state<Pick | null>(null);
	// `list` is every thread on the pressed text when there are two or more; `listed` says the list, not one of its threads, is showing.
	let viewing = $state<{ messageId: string; commentId: string; list?: string[]; listed?: boolean } | null>(null);
	const viewedMessage = $derived($messages.find(message => message.id === viewing?.messageId && message.thread_id === threadId));
	const viewedComment = $derived(viewedMessage?.chat_comments?.find(comment => comment.id === viewing?.commentId));
	const listedComments = $derived(viewing?.listed ? (viewing.list ?? []).flatMap(id => viewedMessage?.chat_comments?.find(comment => comment.id === id) ?? []) : []);
	const threadAnchor = () => viewing ? commentRect(viewing.commentId, viewing.messageId) : null;
	const fromList = $derived(!!viewing?.list && !viewing.listed);
	let sheetPanel = $state<HTMLElement | null>(null);
	let sheetDialog = $state<HTMLElement | null>(null);
	const sheetReveal = createChatSheetReveal(() => sheetPanel, () => viewing?.list ? (viewing.listed ? 'list' : 'thread') : null, () => viewing?.commentId, () => sheetDialog);
	// The same keeping for an opened comment's sheet: the pressed text (after the sheet is capped above it) rises into the space above the sheet.
	$effect(() => keepAboveSheet(sheet ?? sheetPanel, messageRoot, () => sheet ? writingRect() : sheetReveal.pressedText() ?? threadAnchor(), sheet ? undefined : sheetReveal.pressedText));
	// Text typed in the open popover, tied to its target; kept here because the narrow/wide branch remounts the composer.
	let typed = $state<{ target: string | number; text: string } | null>(null);
	const rootDraft = $derived(threadId && draft ? chatCommentDrafts.root(threadId, draft.messageId, draft.anchor) : undefined);
	const draftKey = $derived(threadId && draft ? chatCommentDrafts.rootKey(threadId, draft.messageId, draft.anchor) : '');
	// A box on a draft that posted on its own closes, as when its own press posts.
	$effect(() => { if (draftKey && chatCommentDrafts.postedOnItsOwn(draftKey)) untrack(() => { chatCommentDrafts.closedOn(draftKey); requestClose(); }); });
	let buttonWidth = $state(0), buttonHeight = $state(0);
	let narrow = $state(false);
	const coarse = coarsePointer();
	const open = $derived(!!draft);
	const target = $derived(draft?.anchor.from_off);
	const isReply = $derived(!!draft?.root_cid);
	const heading = $derived(isReply ? 'Reply' : 'New comment');
	let returnFocus: HTMLElement | null = null;
	let closing = $state(false);
	let afterClose: (() => void) | null = null;
	const place = $derived(pick ? chatButtonPlace(pick.rect, coarse, threadBounds(), buttonHeight) : null);
	const left = $derived.by(() => {
		if (!pick) return 0;
		const bounds = messageRoot()?.getBoundingClientRect();
		const wanted = pick.rect.right - buttonWidth;
		return bounds ? Math.max(bounds.left + 8, Math.min(wanted, bounds.right - 8 - buttonWidth)) : wanted;
	});
	// With the column up a comment is written in it, level with its text, so the text stays uncovered; there is no popover to close.
	const inMargin = $derived(open && marginComments && !narrow);
	$effect(() => { marginComposer = inMargin ? { id: 'composer', anchor: writingRect, body: marginBody } : null; });
	$effect(() => { if (closing && inMargin) closed(); });

	function commentRect(commentId: string, messageId: string): DOMRect | null {
		return commentLanding(document, messageId, { id: commentId })?.getBoundingClientRect() ?? null;
	}
	/** Where the comment being written is now: its highlight, which rides the transcript, not the place it was picked. */
	function writingRect(): DOMRect | null {
		if (!draft) return null;
		// The draft's highlight is not a control, so it carries no comment id: its wraps are the ones painted for it.
		const body = messageBody(document.querySelector(`[data-message-id="${CSS.escape(draft.messageId)}"]`));
		const wraps = (body && painted.get(body)?.get('draft')?.wraps.filter(wrap => wrap.isConnected)) ?? [];
		if (!wraps.length) return draft.rect;
		const rects = wraps.map(wrap => wrap.getBoundingClientRect());
		const top = Math.min(...rects.map(rect => rect.top)), bottom = Math.max(...rects.map(rect => rect.bottom));
		const left = Math.min(...rects.map(rect => rect.left)), right = Math.max(...rects.map(rect => rect.right));
		return new DOMRect(left, top, right - left, bottom - top);
	}
	function close() {
		pick = null; draft = null; viewing = null; typed = null;
		window.getSelection()?.removeAllRanges();
		const focus = returnFocus; returnFocus = null;
		if (focus) void tick().then(() => focus.focus());
	}
	function requestClose() { if (!closing) { afterClose = close; closing = true; } }
	/** Cancel lets the passage's typed text and any failure go, so they never come back on the next comment. */
	function cancel() { if (draft && threadId) chatCommentDrafts.dropRoot(threadId, draft.messageId, draft.anchor); requestClose(); }
	function closed() { const finish = afterClose; afterClose = null; finish?.(); closing = false; }
	function readSelection() {
		if (open) return;
		const selection = document.getSelection();
		if (!selection || selection.isCollapsed || !selection.rangeCount) { pick = null; return; }
		const start = selection.getRangeAt(0).startContainer;
		const element = start instanceof Element ? start : start.parentElement;
		const row = element?.closest<HTMLElement>('.messages .message.assistant[data-message-id]');
		const message = $messages.find(m => m.id === row?.dataset.messageId && m.thread_id === threadId);
		const body = messageBody(row ?? null);
		if (!body || !message || typeof message.seq !== 'number') { pick = null; return; }
		const clipped = clipChatSelection(selection, body);
		if (!clipped) { pick = null; return; }
		if (!body.contains(selection.getRangeAt(0).endContainer)) {
			selection.removeAllRanges(); selection.addRange(clipped.range);
		}
		const rect = rangeRect(clipped.range);
		if (!rect) { pick = null; return; }
		pick = { messageId: message.id, seq: message.seq, anchor: clipped.anchor, rect };
	}
	type PaintedMark = { from: number; to: number; quote: string; wraps: HTMLElement[]; labels: string[] };
	const painted = new WeakMap<HTMLElement, Map<string, PaintedMark>>();
	let observer: MutationObserver | undefined;
	let dotCleanups: (() => void)[] = [];
	let painting = false;
	/** The messages this surface recorded unplaced comments for, so closing it can clear them again. */
	let recorded: string[] = [];
	function recordUnplaced(messageId: string | undefined, sent: { id: string }[], placed: { id: string }[]): void {
		if (!messageId) return;
		// With the margin column up a comment whose text is gone keeps a card there, so nothing is unplaced: the row under the message is not its surface then.
		const left = marginComments ? [] : sent;
		const placedIds = new Set(placed.map(comment => comment.id));
		chatCommentPlacement.record(messageId, left.filter(comment => !placedIds.has(comment.id)).map(comment => comment.id));
		if (!recorded.includes(messageId)) recorded.push(messageId);
	}
	const unreadNow = (comment: { answers: Array<{ author_kind?: string; unread?: boolean }> }) => comment.answers.some(answer => answer.author_kind === 'agent' && answer.unread);
	// Opening a thread reads it at once; its highlight keeps the unread look until the popover or sheet closes, or its picked margin card is let go, so the sign the reader came to see does not vanish under them.
	const heldUnread = new Set<string>();
	const openCommentId = $derived(viewing?.commentId ?? (marginComments ? selectedCommentId : null));
	$effect(() => {
		const open = openCommentId;
		const released = [...heldUnread].filter(id => id !== open);
		if (released.length) { for (const id of released) heldUnread.delete(id); untrack(schedule); }
		if (!open) return;
		for (const message of $messages) {
			if (message.thread_id !== threadId) continue;
			for (const comment of message.chat_comments ?? []) if (comment.id === open && unreadNow(comment)) heldUnread.add(comment.id);
		}
	});
	// A chat's kept comments come back the first time it is drawn (`KeptResume`): its one box opens, brought into view once painted.
	const kept = new KeptResume();
	function paint() {
		const root = messageRoot();
		if (!root) return;
		const resumed = kept.run(root, threadId, $messages.filter(message => message.thread_id === threadId), !open && !viewing);
		if (resumed) draft = resumed;
		const focusedMark = document.activeElement instanceof HTMLElement && root.contains(document.activeElement)
			? document.activeElement.closest<HTMLElement>('[data-comment-ids][role="button"]') : null;
		const focusedId = focusedMark?.dataset.commentIds?.split(',')[0];
		const focusedMessageId = focusedMark?.closest<HTMLElement>('[data-message-id]')?.dataset.messageId;
		painting = true;
		for (const cleanup of dotCleanups) cleanup();
		dotCleanups = [];
		const byId = new Map<string, (typeof $messages)[number]>();
		for (const message of $messages) {
			if (message.thread_id !== threadId) continue;
			if (!byId.has(message.id)) byId.set(message.id, message);
		}
		for (const row of root.querySelectorAll<HTMLElement>('[data-message-id]')) {
			const body = messageBody(row);
			// With no body to measure there is no surface for a thread under this message either: show nothing rather than what an earlier pass found.
			if (!body) { recordUnplaced(row.dataset.messageId, [], []); continue; }
			let previous = painted.get(body);
			if (!previous) {
				if (body.querySelector('.cm-comment-wrap')) keepingSelection(body, () => unpaint(body));
				previous = new Map();
				painted.set(body, previous);
			}
			const target = byId.get(row.dataset.messageId ?? '');
			const sent = target?.chat_comments ?? [];
			const marks = sent.map(comment => ({ ...comment, kind: replySending(comment) ? 'pending' as const : 'placed' as const }));
			if (draft && !draft.unplaced && draft.messageId === row.dataset.messageId) marks.push({ ...draft.anchor, id: 'draft', kind: 'pending' } as typeof marks[number]);
			const valid = marks.filter(comment => (body.textContent ?? '').slice(comment.from_off, comment.to_off) === comment.quote);
			recordUnplaced(row.dataset.messageId, sent, valid);
			for (const [id, old] of previous) {
				const next = valid.find(comment => comment.id === id);
				const first = old.wraps[0];
				const before = document.createRange();
				if (first && body.contains(first)) { before.selectNodeContents(body); before.setEndBefore(first); }
				const unchanged = next && old.from === next.from_off && old.to === next.to_off && old.quote === next.quote
					&& old.wraps.length > 0 && old.wraps.every(wrap => body.contains(wrap))
					&& before.toString().length === next.from_off && old.wraps.map(wrap => wrap.textContent ?? '').join('') === next.quote;
				if (unchanged) continue;
				keepingSelection(body, () => { for (const wrap of old.wraps) if (body.contains(wrap)) wrap.replaceWith(...wrap.childNodes); });
				previous.delete(id);
			}
			for (const comment of valid) {
				let current = previous.get(comment.id);
				if (!current) {
					const priorWraps = new Set(body.querySelectorAll<HTMLElement>('.cm-comment-wrap'));
					const range = document.createRange();
					range.setStart(...chatTextPoint(body, comment.from_off)); range.setEnd(...chatTextPoint(body, comment.to_off));
					keepingSelection(body, () => wrapRange(range, { from: comment.from_off, to: comment.to_off, id: comment.id, kind: comment.kind }, comment.id !== 'draft'));
					const wraps = [...body.querySelectorAll<HTMLElement>('.cm-comment-wrap')].filter(wrap => !priorWraps.has(wrap));
					current = { from: comment.from_off, to: comment.to_off, quote: comment.quote, wraps, labels: wraps.map(wrap => wrap.getAttribute('aria-label') ?? '') };
					previous.set(comment.id, current);
				}
				for (const [index, wrap] of current.wraps.entries()) {
					wrap.classList.toggle('cm-comment-anchor', comment.kind !== 'pending');
					wrap.classList.toggle('cm-comment-pending', comment.kind === 'pending');
					wrap.setAttribute('aria-label', current.labels[index]);
				}
				if (comment.id !== 'draft' && current.wraps[0]) {
					current.wraps[0].tabIndex = 0; current.wraps[0].setAttribute('role', 'button'); current.wraps[0].setAttribute('aria-haspopup', 'dialog');
				}
			}
			// An unread thread's highlight is its sign: every wrap of it is drawn unread, and only while it is unread.
			for (const el of body.querySelectorAll('[data-unread]')) el.removeAttribute('data-unread');
			for (const comment of sent) {
				const failed = needsAttention(comment);
				const sending = replySending(comment);
				const unread = unreadNow(comment) || heldUnread.has(comment.id);
				if (!failed && !sending && !unread) continue;
				const wraps = [...body.querySelectorAll<HTMLElement>('[data-comment-ids]')].filter(el => el.dataset.commentIds?.split(',').includes(comment.id));
				const anchor = wraps.at(-1);
				if (unread) for (const wrap of wraps) wrap.dataset.unread = '';
				if (anchor) {
					const quote = quoteLabel(comment.quote);
					wraps[0].setAttribute('aria-label', failed ? `Your reply on ${quote} wasn’t delivered.` : sending ? `Your reply on ${quote} is sending.` : `The comment on ${quote} has a new reply.`);
					if (failed || !sending) dotCleanups.push(placeHighlightDot(body, anchor, failed ? quote : null));
				}
			}
		}
		const resumedBody = resumed && bodyOf(root, resumed.messageId);
		if (resumedBody) { (painted.get(resumedBody)?.get('draft')?.wraps.find(wrap => wrap.isConnected) ?? resumedBody).scrollIntoView({ block: 'center', behavior: 'instant' }); readerPlaced(root); }
		if (focusedId && focusedMessageId) {
			const row = root.querySelector<HTMLElement>(`.message[data-message-id="${CSS.escape(focusedMessageId)}"]`);
			const replacement = [...(row?.querySelectorAll<HTMLElement>('[data-comment-ids][role="button"]') ?? [])]
				.find(mark => mark.dataset.commentIds?.split(',').includes(focusedId));
			replacement?.focus({ preventScroll: true });
		}
		observer?.takeRecords(); painting = false;
	}
	let queued = false;
	function schedule() {
		if (queued) return;
		queued = true;
		void tick().then(() => requestAnimationFrame(() => { queued = false; paint(); }));
	}
	$effect(() => { void draft; void $messages; void chatCommentDrafts.posting(); void marginComments; schedule(); });
	// Changing thread removes the open surface before its close callback can run, so discard that pending close along with the pick.
	// Untracked: close() reads the open thread, and opening one must not close it.
	$effect(() => { void threadId; untrack(() => { close(); afterClose = null; closing = false; selectedCommentId = null; }); chatCommentPlacement.forget(recorded); recorded = []; });
	// The column coming up while a thread is open hands that thread to its card: picked there, with its unsent reply, so it is never open twice.
	// The popover is removed mid-exit, so a close it had begun is dropped with it: no exit will end to run it, and a later one would clear the next comment.
	$effect(() => { if (marginComments) untrack(() => { if (viewing) { selectedCommentId = viewing.commentId; viewing = null; returnFocus = null; afterClose = null; closing = false; } }); });
	onMount(() => {
		const update = () => { narrow = window.innerWidth <= 768; };
		update(); window.addEventListener('resize', update);
		document.addEventListener('selectionchange', readSelection);
		const replyClick = (event: Event) => {
			const { threadId: sourceThread, messageId, commentId, target } = (event as CustomEvent<{ threadId: string; messageId: string; commentId: string; target: HTMLElement }>).detail;
			const message = $messages.find(item => item.id === messageId && item.thread_id === threadId);
			const comment = message?.chat_comments?.find(item => item.id === commentId);
			if (open || sourceThread !== threadId || !(messageRoot()?.contains(target) || viewing?.listed)) return;
			// One reply behavior: a thread's Reply opens that comment's thread, whose send goes straight through onSendReply, the same as the popover and the drawer. It never routes through the composer.
			// A Reply from the list keeps the press's focus return: that button leaves the page once the thread opens.
			if (message && comment) { if (!viewing?.listed) returnFocus = target; viewing = { messageId: message.id, commentId: comment.id, list: viewing?.list }; }
		};
		const openHighlight = (ids: string[], source: HTMLElement, row: number) => {
			// Two or more threads on the pressed text open as a list of them; a row's Reply opens that thread, and Back returns to the list.
			if (!marginComments) {
				for (const message of $messages) {
					if (message.thread_id !== threadId) continue;
					const stacked = (message.chat_comments ?? []).filter(item => ids.includes(item.id)).map(item => item.id);
					if (stacked.length > 1) { sheetReveal.notePress(source, row); returnFocus = source; viewing = { messageId: message.id, commentId: stacked[0], list: stacked, listed: true }; return; }
				}
			}
			for (const message of $messages) {
				if (message.thread_id !== threadId) continue;
				// The press's own thread first, then the ones around it, so a press on an inner highlight picks it.
				const comment = ids.map(id => message.chat_comments?.find(item => item.id === id)).find(item => !!item);
				if (!comment) continue;
				// With the column up the thread is already on screen beside its text: the highlight picks it, as a highlight picks a card
				// in a document, and every press reads it, so an answer that arrived while its card stayed picked is read by the next press.
				if (marginComments) { selectedCommentId = comment.id; pickedComments.set(new Set([chatPickKey(comment.id)])); return; }
				sheetReveal.notePress(source, row); returnFocus = source; viewing = { messageId: message.id, commentId: comment.id }; return;
			}
		};
		let pressedAt: Element | null = null; const press = (event: PointerEvent) => { pressedAt = event.target as Element | null; };
		const click = (event: MouseEvent) => {
			const root = messageRoot();
			const target = event.target as Element | null;
			const hit = target?.closest<HTMLElement>('[data-comment-ids]');
			// A press that began on the transcript away from any highlight or card lets the picked card go, as Escape does. Read where the pointer went down: a click lands on what the press and its release share, the transcript when the card moved under a still pointer between them.
			const from = event.detail > 0 ? pressedAt ?? target : target; pressedAt = null;
			if (!hit && marginComments && selectedCommentId && !open && (document.getSelection()?.isCollapsed ?? true) && from && root?.contains(from) && !from.closest('.chat-margin, [data-comment-ids]')) { selectedCommentId = null; returnFocus = null; return; }
			if (!hit || !(document.getSelection()?.isCollapsed ?? true) || !root?.contains(hit)) return;
			const row = Math.max(0, [...hit.getClientRects()].findIndex(rect => event.clientY >= rect.top && event.clientY <= rect.bottom));
			// Highlights on overlapping text are nested spans: every comment on the pressed text is on the press's own span or one around it.
			const ids = commentIdsAt(root, hit);
			if (closing) {
				const finish = afterClose;
				afterClose = () => { finish?.(); openHighlight(ids, hit, row); };
				return;
			}
			if (!open) openHighlight(ids, hit, row);
		};
		// In the column the thread is already on screen, so the first Escape no layer above has used lets the picked card go, as in a document's margin, and
		// focus in the card goes back to its highlight. An unsent reply stays in the card. On the window, as the composer's sheet takes its Escape on the document.
		const releaseOnEscape = (event: KeyboardEvent) => {
			if (event.key !== 'Escape' || event.defaultPrevented || !marginComments || open || !selectedCommentId) return;
			const released = selectedCommentId, inCard = !!document.querySelector(`.chat-margin [data-comment-uuid="${CSS.escape(released)}"]`)?.contains(document.activeElement);
			selectedCommentId = null; returnFocus = null;
			if (inCard) commentHighlight(messageRoot(), released)?.focus({ preventScroll: true });
		};
		const keydown = (event: KeyboardEvent) => {
			if ((event.key === 'Enter' || event.key === ' ') && (event.target as HTMLElement | null)?.matches('[data-comment-ids][role="button"]')) {
				event.preventDefault(); (event.target as HTMLElement).click();
			}
		};
		document.addEventListener('pointerdown', press, true); document.addEventListener('click', click);
		document.addEventListener('keydown', keydown); window.addEventListener('keydown', releaseOnEscape);
		document.addEventListener('chat-comment-reply', replyClick);
		observer = new MutationObserver(records => {
			if (!painting && transcriptTextChanged(records)) schedule();
		});
		const root = messageRoot();
		if (root) observer.observe(root, { childList: true, subtree: true, characterData: true });
		return () => { for (const cleanup of dotCleanups) cleanup(); chatCommentPlacement.forget(recorded); recorded = []; observer?.disconnect(); window.removeEventListener('resize', update); document.removeEventListener('selectionchange', readSelection); document.removeEventListener('pointerdown', press, true); document.removeEventListener('click', click); document.removeEventListener('keydown', keydown); window.removeEventListener('keydown', releaseOnEscape); document.removeEventListener('chat-comment-reply', replyClick); };
	});
	function replyInThread(note: string, inputId: string): Promise<void> {
		// The row this thread opened on may have been replaced or removed while the reply was being typed.
		return sendCommentReply($messages.find(item => item.id === viewing?.messageId && item.thread_id === threadId), viewedComment, note, onSendReply, inputId);
	}
	async function submit(note: string) {
		const currentDraft = draft;
		if (!currentDraft || !threadId) return;
		// The box stays, read-only, until the server stores the comment, then closes; a refusal keeps it open with its cause.
		// Pressed, it keeps where it goes, so a post that fails for a reason that passes goes on its own.
		const press = chatPress({ threadId, messageId: currentDraft.messageId, seq: currentDraft.seq, ...currentDraft.anchor });
		const stored = await chatCommentDrafts.postRoot(threadId, currentDraft.messageId, currentDraft.anchor, note, (inputId) => onSendReply({ id: crypto.randomUUID(), input_id: inputId, messageId: currentDraft.messageId, seq: currentDraft.seq, ...currentDraft.anchor, note, root_user_message_id: currentDraft.root_user_message_id, root_cid: currentDraft.root_cid }), press);
		if (stored && draft === currentDraft && !closing) {
			afterClose = () => { close(); focusPosted(currentDraft, note); };
			closing = true;
		}
	}
	/**
	 * A posted comment has no box left to hold focus, so focus moves on to the comment: to its reply field where its
	 * thread is on screen (its card in the margin column, picked), otherwise to its highlight, which opens the thread.
	 * Never left on the page, where the next Tab starts from the top. Focus the person already moved stays put.
	 */
	function focusPosted(posted: Pick, note: string) {
		const free = () => !document.activeElement || document.activeElement === document.body;
		const comment = $messages.find(item => item.id === posted.messageId && item.thread_id === threadId)?.chat_comments
			?.findLast(item => item.from_off === posted.anchor.from_off && item.to_off === posted.anchor.to_off && item.note === note);
		if (!comment) return;
		if (marginComments) selectedCommentId = comment.id;
		void tick().then(() => requestAnimationFrame(() => {
			if (!free()) return;
			const reply = marginComments ? document.querySelector<HTMLElement>(`[data-comment-uuid="${CSS.escape(comment.id)}"] textarea`) : null;
			(reply ?? commentHighlight(messageRoot(), comment.id, posted.messageId))?.focus({ preventScroll: true });
		}));
	}
</script>

{#if pick && !open}
	<button bind:offsetWidth={buttonWidth} bind:offsetHeight={buttonHeight} class="sel-comment" class:above={place?.above} class:below={!place?.above} style="top:{place?.top}px; left:{left}px" onmousedown={event => event.preventDefault()} onclick={() => { draft = pick; if (draftKey) chatCommentDrafts.closedOn(draftKey); }}>
		<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></svg>Comment
	</button>
{/if}
{#if viewing && (viewing.listed ? listedComments.length > 0 : viewedComment) && threadId && !open}
	<ChatThreadSheet bind:panel={sheetPanel} bind:dialog={sheetDialog} messageId={viewing.messageId} {threadId} comments={viewing.listed ? listedComments : [viewedComment!]} listed={!!viewing.listed} {fromList} {closing} {narrow} anchor={threadAnchor} bounds={threadBounds} onReply={replyInThread} onBack={() => { if (viewing) viewing = { ...viewing, listed: true }; }} onClose={requestClose} onClosed={closed} />
{/if}
{#snippet composerBody()}
	<CommentComposer mentions={false} quote={draft?.anchor.quote ?? ''} body={typed && typed.target === target ? typed.text : rootDraft?.text ?? ''} onBody={text => { if (target !== undefined) typed = { target, text }; if (draft && threadId) chatCommentDrafts.setRoot(threadId, draft.messageId, draft.anchor, text); }} fieldLabel={isReply ? 'Reply' : 'Comment'} placeholder={isReply ? 'Reply…' : 'Comment…'} submitLabel={isReply ? 'Reply' : 'Comment'} submittingLabel={isReply ? 'Replying…' : 'Posting…'} pending={!!rootDraft?.posting} sending={!!draftKey && unsentComments.sending(draftKey)} error={rootDraft?.error ?? ''} shownKey={threadId && draft ? chatCommentDrafts.rootKey(threadId, draft.messageId, draft.anchor) : ''} retryable={!rootDraft?.final} retainText={!!draft} onSubmit={submit} onCancel={cancel} onEscape={requestClose} />
{/snippet}
{#snippet marginBody()}
	{#key target}<div role="dialog" aria-label={heading}>{@render composerBody()}</div>{/key}
{/snippet}
{#if open && !inMargin}
	{#key target}
		{#if narrow}
			<AdaptiveDrawer bind:panel={sheet} keepsText fill ariaLabel={heading} {heading} doneLabel="Close" opaque followKeyboard open={!closing} onClose={requestClose} onClosed={closed}>
				<div class="comment-dialog">{@render composerBody()}</div>
			</AdaptiveDrawer>
		{:else}
			<Popover fill anchor={writingRect} bounds={threadBounds} avoidRect={() => scrollArrowRect(messageRoot())} placement="bottom" clearAnchor open={!closing} initialFocus="textarea" surfaceRole={null} onClose={requestClose} onClosed={closed}>
				<div class="comment-dialog" role="dialog" aria-label={heading} use:focusTrap={{ autoFocus: false }}>
					{@render composerBody()}
				</div>
			</Popover>
		{/if}
	{/key}
{/if}

<style>
	.comment-dialog { display: flex; flex-direction: column; min-height: 0; }
</style>
