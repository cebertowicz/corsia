import {
	answerReview, fetchReviewBar, ReviewRefusal,
	type FeedbackCounts, type ReviewAnswer, type ReviewBarRead, type ReviewVerdict,
} from '$lib/api/reviewBar';
import type { DocumentAsk } from '$lib/stores/documentBar';
import { personStepAsk } from '$lib/components/comments/commentTask';
import { createReviewBarRetry } from '$lib/reviewBarRetry';

export const REVIEW_ANSWERED = Symbol('review-answered');
/** Context key: Activity's place in a review's unread replies ("1 of 3 replies"), shown after the ask; empty when none. */
export const REVIEW_REPLIES = Symbol('review-replies');

export type ReviewBarPhase = 'ask' | 'noting' | 'sending' | 'answered' | 'stale';
export type ReviewAnswerOutcome = 'sent' | 'ignored' | 'failed';
export interface ReviewReceipt { verdict: ReviewVerdict; sent: FeedbackCounts; at: Date }
/** What a press on the bar acts on: the document and the asks it showed then. An answer sent later still goes to these. */
export interface PressedAsk { artifactId: string; holdIds: string[]; raisedAt: string | null; feedback?: FeedbackCounts }

export const SEND_FAILED = "Couldn’t send. Try again.";
export const ACCEPT_FAILED = 'Couldn’t accept the suggestions. Try again.';
export const NOTE_NEEDED = 'Say what should change.';
export const DRAFT_OPEN = 'Finish or discard your comment first';

/**
 * One artifact's review ask. Every asynchronous result belongs to the artifact generation that
 * started it, and the receipt is client state: it is shown only once the server has confirmed the
 * answer, and it stays until the artifact changes or a different ask is raised.
 */
export function createReviewBarState() {
	let artifactId: string | null = null;
	let generation = 0;
	let loadSequence = 0;
	const retry = createReviewBarRetry(() => void load(true));
	function deactivate() { loadSequence += 1; retry.reset(); }
	/** The raise time of the ask the receipt or the replaced notice belongs to. */
	let settledAsk: string | null = null;
	let read = $state<ReviewBarRead | null>(null);
	let phase = $state<ReviewBarPhase>('ask');
	/** The layout a send came from: the sending bar keeps it, so nothing remounts under the user's hands. */
	let sendingFrom = $state<'ask' | 'noting'>('ask');
	let note = $state('');
	/** The documents whose Approve is still accepting suggestions; the bar is busy only while it shows one of them. */
	const acceptingFor = new Set<string>();
	let accepting = $state(false);
	let failure = $state('');
	/** The server refused a verdict without a note: the note stays required for this ask whatever the local count says. */
	let noteDemanded = $state(false);
	let receipt = $state<ReviewReceipt | null>(null);
	const current = (id: string, stamp: number) => artifactId === id && generation === stamp;

	const noteRequired = () => noteDemanded || (read?.round_feedback_count ?? 0) === 0;
	const visible = () => phase === 'answered' || phase === 'stale' || phase === 'sending' || Boolean(read?.ask_raised);

	function setTarget(id: string | null): boolean {
		if (id === artifactId) return false;
		retry.reset();
		artifactId = id; generation += 1; loadSequence += 1; settledAsk = null;
		read = null; phase = 'ask'; note = ''; failure = ''; receipt = null; noteDemanded = false;
		accepting = id !== null && acceptingFor.has(id);
		return true;
	}
	function pressed(): PressedAsk | null {
		return artifactId ? { artifactId, holdIds: [...(read?.hold_ids ?? [])], raisedAt: read?.ask_raised_at ?? null, feedback: read?.round_feedback_counts } : null;
	}
	async function load(isRetry = false) {
		if (isRetry) retry.cancel(); else retry.reset();
		const id = artifactId, stamp = generation, sequence = ++loadSequence;
		if (!id) return;
		try {
			const next = await fetchReviewBar(id);
			if (!current(id, stamp) || sequence !== loadSequence) return;
			retry.reset();
			read = next;
			if ((phase === 'answered' || phase === 'stale') && next.ask_raised && next.ask_raised_at !== settledAsk) {
				phase = 'ask'; receipt = null; failure = ''; note = ''; settledAsk = null; noteDemanded = false;
			} else if (phase === 'noting' && !next.ask_raised) {
				phase = 'ask'; note = '';
			}
		} catch {
			if (!current(id, stamp) || sequence !== loadSequence) return;
			retry.schedule();
		}
	}
	function openNote() { if (phase === 'ask') { failure = ''; phase = 'noting'; } }
	function cancelNote() { if (phase === 'noting') { note = ''; failure = ''; phase = 'ask'; } }

	/** Run the accept that goes before an approval: how many it accepted, or null when it failed. Only its own document's bar shows it. */
	async function acceptBefore(ask: PressedAsk, accept: () => Promise<number | void>): Promise<number | null> {
		const id = ask.artifactId;
		acceptingFor.add(id); accepting = true; failure = '';
		try {
			return (await accept()) ?? 0;
		} catch {
			if (artifactId === id) failure = ACCEPT_FAILED;
			return null;
		} finally {
			acceptingFor.delete(id);
			if (artifactId === id) accepting = false;
		}
	}

	/**
	 * Send the verdict to the ask it was pressed on. The bar shows the send only while it shows that document;
	 * `from` is where a failed send returns to, with the note kept.
	 */
	async function answer(
		verdict: 'approved' | 'changes_requested',
		onSendStarted?: () => void,
		onSendConfirmed?: (answer: ReviewAnswer) => void,
		ask: PressedAsk | null = pressed(),
	): Promise<ReviewAnswerOutcome> {
		if (!ask) return 'ignored';
		// Only an approval waits for anything before it is sent, so only an approval can find another document here.
		if (ask.artifactId !== artifactId) return verdict === 'approved' ? approveElsewhere(ask, onSendStarted, onSendConfirmed) : 'ignored';
		const id = ask.artifactId, stamp = generation;
		if (phase !== 'ask' && phase !== 'noting') return 'ignored';
		if (verdict !== 'approved' && noteRequired() && !note.trim()) { failure = NOTE_NEEDED; return 'ignored'; }
		const from = phase;
		sendingFrom = from;
		phase = 'sending'; failure = '';
		onSendStarted?.();
		try {
			const sent = await answerReview(id, verdict, verdict !== 'approved' ? note : '', ask.holdIds);
			// The hold-keyed card overlay must receive the canonical server response even if this bar moved on.
			onSendConfirmed?.(sent);
			if (!current(id, stamp)) return 'sent';
			const counts = sent.feedback_counts;
			settledAsk = ask.raisedAt;
			receipt = { verdict: sent.verdict, sent: counts, at: new Date() };
			phase = 'answered';
			return 'sent';
		} catch (error) {
			if (!current(id, stamp)) return 'failed';
			if (error instanceof ReviewRefusal && error.code === 'ask_stale') {
				settledAsk = ask.raisedAt;
				phase = 'stale';
				await load();
			} else if (error instanceof ReviewRefusal && error.code === 'note_required') {
				noteDemanded = true; phase = 'noting'; failure = NOTE_NEEDED;
			} else {
				phase = from; failure = SEND_FAILED;
			}
			return 'failed';
		}
	}
	/** The document isn't shown any more: its approval still goes to it, and this bar shows nothing of it. If it can't be sent, the ask stays open there. */
	async function approveElsewhere(
		ask: PressedAsk, onSendStarted?: () => void, onSendConfirmed?: (answer: ReviewAnswer) => void,
	): Promise<ReviewAnswerOutcome> {
		onSendStarted?.();
		try {
			onSendConfirmed?.(await answerReview(ask.artifactId, 'approved', '', ask.holdIds));
			return 'sent';
		} catch {
			return 'failed';
		}
	}
	return {
		get read() { return read; }, get phase() { return phase; }, get sendingFrom() { return sendingFrom; }, get receipt() { return receipt; },
		get note() { return note; }, set note(value: string) { note = value; },
		get accepting() { return accepting; },
		get failure() { return failure; }, set failure(value: string) { failure = value; },
		get visible() { return visible(); },
		get noteRequired() { return noteRequired(); },
		get artifactId() { return artifactId; },
		setTarget, load, deactivate, openNote, cancelNote, pressed, acceptBefore, answer,
	};
}
export type ReviewBarState = ReturnType<typeof createReviewBarState>;

/** The ask waiting on a document, for its Details while the card is hidden; `hidden` is the card stepped aside under a comment sheet. */
export function documentAskOf(bar: Pick<ReviewBarState, 'read' | 'phase'>, hidden: boolean): DocumentAsk | null {
	const read = bar.read;
	if (!read || bar.phase === 'answered' || bar.phase === 'stale') return null;
	if (read.person_step) return { who: read.person_step.owner_name, text: personStepAsk(read.person_step), others: [], onCard: !hidden };
	if (!read.ask_raised) return null;
	return { who: read.asker?.name ?? 'An agent', text: read.ask_reason ?? '', others: read.other_asks ?? [], onCard: !hidden };
}
