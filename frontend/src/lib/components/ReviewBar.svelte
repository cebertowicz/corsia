<script lang="ts">
	import { keepTyped } from '$lib/actions/keepTyped';
	import { getContext, onMount, tick } from 'svelte';
	import { Button } from '$lib/components/ui';
	import { on } from '$lib/ws';
	import PersonStepReviewBar from './PersonStepReviewBar.svelte';
	import ReviewBarShell from './ReviewBarShell.svelte';
	import { forgetReviewRead, reviewBarShown } from '$lib/keptReviewRead';
	import { createReviewBarState, DRAFT_OPEN, REVIEW_ANSWERED, REVIEW_REPLIES, type ReviewBarState } from '$lib/reviewBarState.svelte';
	import { answerSubmissionFailed, answerSubmitted } from '$lib/stores/cardAnswers';
	import { ACTIVITY_EMAIL_REVIEW, type ActivityEmailReview } from '$lib/activityEmailReview';

	/**
	 * The in-view review bar (DCOL-FR12.4): when an agent has asked for a review of this artifact, the
	 * answer is one click from the reading. `draftOpen` is the comment composer's unsaved text.
	 */
	let { artifactId, bar = createReviewBarState(), draftOpen = false, reading = true, suppressed = false, docked = false, emailReview = false, capsuleClearance = $bindable(0), onAnswered, pendingSuggestions = 0, onAcceptAll, documentText }: {
		artifactId: string | null; bar?: ReviewBarState; draftOpen?: boolean; suppressed?: boolean; emailReview?: boolean;
		/** The document itself is on screen. A bar that comes before it takes its room at once, so the document is drawn in its place. */
		reading?: boolean;
		/** Answered from the card docked to the document canvas's bottom edge. The caller docks only on a phone or a short touch screen; without it the ask keeps its row in the header (also an image's). */
		docked?: boolean;
		/** Open suggestions the bar's own accept applies before it approves; with `onAcceptAll`, the approve button says so. */
		pendingSuggestions?: number;
		/** Accepts them all and puts the accepted text on screen, resolving to how many it accepted; throws when it could not, so no verdict is sent. `accepted` is told the document's text after the accept. */
		onAcceptAll?: (accepted: (text: string) => void) => Promise<number | void>;
		/** The document's own text on screen, which an approval names; undefined, or absent, while none of it is shown (a load running or failed, or a refused open with nothing to show). */
		documentText?: () => string | undefined;
		/** Out: px the bar's container leaves at its bottom so the floating capsule never covers it; 0 while it does not float. */
		capsuleClearance?: number;
		onAnswered?: () => void;
	} = $props();

	const emailActions = getContext<ActivityEmailReview | undefined>(ACTIVITY_EMAIL_REVIEW);
	const activityAnswered = getContext<((artifactId: string | null) => void) | undefined>(REVIEW_ANSWERED);
	const activityReplies = getContext<((artifactId: string | null) => string) | undefined>(REVIEW_REPLIES);
	const grows = $derived(reading && !bar.kept);
	function answered() { if (artifactId) forgetReviewRead(artifactId); onAnswered?.(); activityAnswered?.(artifactId); }

	let noteInput = $state<HTMLTextAreaElement>();
	let requestButton = $state<HTMLButtonElement>();
	/** The two answers: Approve, and Send back, which asks for another review (named for what it does with the document, so it is never read as the suggestion Reject). */
	const SEND_BACK = 'Send back';
	let approveButton = $state<HTMLButtonElement>();
	let refreshTimer: ReturnType<typeof setTimeout> | undefined;
	/** How many suggestions the last Approve accepted along with it ("Also accepts N suggestions"), for the receipt. */
	let acceptedCount = $state(0);

	const read = $derived(bar.read);
	const asker = $derived(read?.asker?.name ?? 'An agent');
	const ask = $derived([read?.ask_reason ?? '', activityReplies?.(artifactId) ?? ''].filter(Boolean).join(' · '));
	const others = $derived(read?.other_askers ?? []);
	const round = $derived(read?.round_feedback_count ?? 0);
	const pending = $derived(`${round} comment${round === 1 ? '' : 's'}`);
	const busy = $derived(bar.phase === 'sending' || bar.accepting);
	const personStep = $derived(bar.read?.person_step ?? null);
	let personReceipt = $state<'done' | 'wont_do' | null>(null);
	/** The document's comment task shows no card here (CommentTaskDismiss carries it); with no step or its receipt up, nothing floats. */
	const commentTaskAlone = $derived(!personStep && !personReceipt && !!bar.read?.comment_task);
	$effect(() => { if (commentTaskAlone) capsuleClearance = 0; });
	/** A send keeps the layout it came from: the note stays mounted while its own send is in flight. */
	const noting = $derived(bar.phase === 'noting' || (busy && bar.sendingFrom === 'noting'));
	const placeholder = $derived(bar.noteRequired ? `What should ${asker} change?` : `Add a note for ${asker} (optional)`);
	const label = $derived(
		`${asker} asked for your review: ${ask}${others.length ? `. ${others.join(' and ')} also asked.` : ''}`,
	);
	const approveSends = $derived(round > 0 ? `Your ${pending} ${round === 1 ? 'goes' : 'go'} to ${asker}` : undefined);
	const receiptText = $derived.by(() => {
		const receipt = bar.receipt;
		if (!receipt) return [];
		const said = { approved: 'Approved', approved_with_changes: 'Approved with changes', changes_requested: 'Sent back' }[receipt.verdict];
		const time = receipt.at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
		const comments = receipt.sent.comments;
		const delivered = receipt.verdict === 'approved' && comments > 0
			? `${comments} comment${comments === 1 ? '' : 's'} sent` : '';
		const accepted = receipt.verdict === 'approved' && acceptedCount > 0
			? `${acceptedCount} suggestion${acceptedCount === 1 ? '' : 's'} accepted` : '';
		return [said, accepted, delivered, time].filter(Boolean);
	});
	const view = $derived(bar.phase === 'answered' ? 'receipt' : bar.phase === 'stale' ? 'stale' : 'ask');

	// A new artifact starts a new bar; the read follows the artifact's and the plans' changes.
	$effect(() => {
		if (bar.setTarget(artifactId)) void bar.load();
	});
	$effect(() => artifactId ? reviewBarShown(artifactId) : undefined);
	/** The review ask is drawn: a document whose ask can't be read, or that has none, shows no bar. */
	const drawn = $derived(!personStep && !personReceipt && !commentTaskAlone && bar.visible);
	// Said only where its status line can be read; until then the page keeps it.
	$effect(() => { if (drawn && view === 'ask' && !busy && !suppressed) bar.sayFailure(); });
	$effect(() => {
		void artifactId;
		personReceipt = null;
		acceptedCount = 0;
	});
	$effect(() => {
		if (!draftOpen && bar.failure === DRAFT_OPEN) bar.failure = '';
	});
	onMount(() => {
		const refresh = () => {
			clearTimeout(refreshTimer);
			refreshTimer = setTimeout(() => void bar.load(), 150);
		};
		const visibilityChanged = () => {
			if (document.visibilityState === 'visible') { clearTimeout(refreshTimer); void bar.load(); }
		};
		// A comment read or decided changes the counts a comment task's bar reads out.
		const commentChanged = (message: unknown) => {
			if (message && typeof message === 'object' && 'artifact_id' in message && message.artifact_id === bar.artifactId) refresh();
		};
		const offs = [on('artifacts_changed', refresh), on('plans_changed', refresh), on('doc_comment_changed', commentChanged), on('connected', refresh)];
		document.addEventListener('visibilitychange', visibilityChanged);
		window.addEventListener('focus', refresh);
		return () => { clearTimeout(refreshTimer); document.removeEventListener('visibilitychange', visibilityChanged); window.removeEventListener('focus', refresh); offs.forEach((off) => off?.()); bar.deactivate(); };
	});
	// The note grows with its text to the CSS cap, then keeps an ending caret visible while it scrolls.
	$effect(() => {
		void bar.note;
		void tick().then(() => {
			if (!noteInput) return;
			noteInput.style.height = 'auto';
			noteInput.style.height = `${noteInput.scrollHeight}px`;
			if (document.activeElement === noteInput && noteInput.selectionEnd === noteInput.value.length) noteInput.scrollTop = noteInput.scrollHeight;
		});
	});

	function blocked(): boolean {
		if (!draftOpen) return false;
		bar.failure = DRAFT_OPEN;
		return true;
	}
	/** The answer closes the user's feedback batch on the server; the viewer's pending-batch state re-reads it. */
	async function settle(verdict: 'approved' | 'changes_requested', pressed = bar.pressed()) {
		if (!pressed) return;
		/** The asks the send names: one pressed on may have ended since, and its card must not say it was answered. */
		let named: string[] = [];
		const outcome = await bar.answer(
			verdict,
			(ask) => { named = ask.holdIds; answerSubmitted(named, { state: verdict, feedback: pressed.feedback }); },
			(sent) => answerSubmitted(named, { state: sent.verdict, feedback: sent.feedback_counts }),
			pressed,
		);
		const shown = bar.artifactId === pressed.artifactId;
		if (outcome === 'sent') {
			if (shown) answered();
			return;
		}
		if (outcome === 'failed') answerSubmissionFailed(named);
		if (outcome === 'ignored' || !shown) return;
		// A failed send that came back without a receipt leaves focus on the control that sent it.
		await tick();
		if (bar.phase === 'noting') noteInput?.focus();
		else if (bar.phase === 'ask') approveButton?.focus();
	}
	const acceptFirst = $derived(pendingSuggestions > 0 && onAcceptAll !== undefined);
	/** Beside Approve: what it also does with the suggestions still open. */
	const alsoAccepts = $derived(acceptFirst ? `Also accepts ${pendingSuggestions} suggestion${pendingSuggestions === 1 ? '' : 's'}` : '');
	const approveDescription = $derived(acceptFirst ? `Accepts the ${pendingSuggestions} suggestion${pendingSuggestions === 1 ? '' : 's'}, then approves` : approveSends);
	async function approve() {
		if (round > 0 && blocked()) return;
		// The bar may show another document by the time the accept answers: the approval stays with the ask it was pressed on.
		const pressed = bar.pressed(documentText?.());
		// The count belongs to the receipt this approve produces, so every approve starts it at zero.
		acceptedCount = 0;
		if (pressed && acceptFirst && onAcceptAll) {
			const accepted = await bar.acceptBefore(pressed, () => onAcceptAll((text) => { if (pressed.text !== undefined) pressed.text = text; }));
			if (accepted === null) return;
			if (bar.artifactId === pressed.artifactId) acceptedCount = accepted;
		}
		void settle('approved', pressed);
	}
	export async function requestChanges() {
		if (blocked()) return;
		bar.openNote();
		await tick();
		noteInput?.focus();
	}
	async function cancelNote() {
		bar.cancelNote();
		await tick();
		if (emailReview) emailActions?.focusRequest();
		else requestButton?.focus();
	}
	function sendNote() {
		if (blocked()) return;
		void settle('changes_requested');
	}
	function onNoteKey(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); sendNote(); }
		else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); void cancelNote(); }
	}
</script>

{#if personStep || personReceipt}
	<PersonStepReviewBar {personStep} bind:receipt={personReceipt} {suppressed} {docked} {grows} bind:capsuleClearance onAnswered={answered} onConflict={() => void bar.load()} />
{:else if drawn}
	<ReviewBarShell
		{view} {grows} who={{ name: asker, id: read?.asker?.id ?? asker }} plus={others.length} {ask} full={ask} lineLabel={label}
		others={read?.other_asks ?? []} askLabel="Review request" {noting} {busy} status={busy ? 'Sending your review…' : bar.failure}
		{suppressed} {docked} {emailReview} bind:capsuleClearance
		receipt={{ icon: bar.receipt?.verdict === 'changes_requested' ? 'changes' : 'check', label: 'Review answered', segments: receiptText }}
		stale={{ label: 'Review request ended', text: 'This review request has ended', sub: 'Refreshing' }}
	>
		{#snippet actions()}
			{#if noting}
				<textarea use:keepTyped class="rb-note" rows="1" aria-label={`Note for ${asker}`} {placeholder} maxlength="2000" readonly={busy}
					bind:this={noteInput} bind:value={bar.note} onkeydown={onNoteKey}></textarea>
				<div class="rb-actions">
					<Button size="sm" variant="ghost" disabled={busy} onclick={cancelNote}>Cancel</Button>
					<Button size="sm" variant="primary" loading={busy} disabled={bar.noteRequired && !bar.note.trim()} onclick={sendNote}>{SEND_BACK}</Button>
				</div>
			{:else if !emailReview}
				{#if alsoAccepts}<p class="rb-derived">{alsoAccepts}</p>{/if}
				<div class="rb-actions">
					<Button size="sm" variant="ghost" disabled={busy} bind:el={requestButton} onclick={requestChanges}>{SEND_BACK}</Button>
					<Button size="sm" variant="primary" loading={busy} bind:el={approveButton} description={approveDescription} title={approveDescription} onclick={approve}>Approve</Button>
				</div>
			{/if}
		{/snippet}
	</ReviewBarShell>
{/if}
