import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import { ACCEPT_UNRECORDED_KEPT, SuggestionRefused } from '$lib/api/commentSuggestions';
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
/** What a press on the bar acts on: the document and the asks it showed then. An answer sent later still goes to these. `visit` is the bar's stay on the document. */
export interface PressedAsk { artifactId: string; holdIds: string[]; raisedAt: string | null; visit: number; feedback?: FeedbackCounts }

export const SEND_FAILED = "Couldn’t send. Try again.";
export const ACCEPT_FAILED = 'Couldn’t accept the suggestions. Try again.';
/** Shown only when an accept-all left accepted text in the document while its acceptances went unrecorded; the comments say which. */
export const ACCEPT_KEPT = 'Some suggestions couldn’t be marked as accepted. Open the comments to see which.';
export const NOTE_NEEDED = 'Say what should change.';
export const DRAFT_OPEN = 'Finish or discard your comment first';

// Kept for the page, by document: an accept and the send after it run on when their bar is gone or shows another document.
/** The documents whose Approve is still accepting suggestions. */
const acceptingFor = new SvelteSet<string>();
/** Each document's last failure, the short error reference it carries when it has one, and the asks it is said on. */
const failedFor = new SvelteMap<string, { message: string; reference: string | null; holdIds: string[] }>();
export function resetReviewBarForTests(): void { acceptingFor.clear(); failedFor.clear(); }

/**
 * One artifact's review ask. Every asynchronous result belongs to the artifact generation that
 * started it, and the receipt is client state: it is shown only once the server has confirmed the
 * answer, and it stays until the artifact changes or a different ask is raised.
 */
export function createReviewBarState() {
	let artifactId = $state<string | null>(null);
	let generation = 0;
	let loadSequence = 0;
	const retry = createReviewBarRetry(() => void load(true));
	/** The bar is off screen, until its document is set again. */
	let closed = false;
	function deactivate() { closed = true; loadSequence += 1; retry.reset(); }
	/** The ask the receipt or the replaced notice belongs to. */
	let settled: PressedAsk | null = null;
	let read = $state<ReviewBarRead | null>(null);
	let phase = $state<ReviewBarPhase>('ask');
	/** The layout a send came from: the sending bar keeps it, so nothing remounts under the user's hands. */
	let sendingFrom = $state<'ask' | 'noting'>('ask');
	let note = $state('');
	let failure = $state('');
	/** The short error reference the shown failure carries, drawn under its line. */
	let failureReference = $state<string | null>(null);
	/** The server refused a verdict without a note: the note stays required for this ask whatever the local count says. */
	let noteDemanded = $state(false);
	let receipt = $state<ReviewReceipt | null>(null);
	const current = (id: string, stamp: number) => artifactId === id && generation === stamp;

	const noteRequired = () => noteDemanded || (read?.round_feedback_count ?? 0) === 0;
	const visible = () => phase === 'answered' || phase === 'stale' || phase === 'sending' || Boolean(read?.ask_raised);

	/**
	 * A failure belongs to its own document, whose bar says it: at once if it is on screen, and otherwise when it next is.
	 * Someone who stayed on the bar is told on the ask it shows now; someone who left, only on an ask they pressed on.
	 */
	function fail(ask: PressedAsk, message: string, error: unknown, reference: string | null = null) {
		console.error('[review bar] an answer or the accept before it failed', error);
		const stayed = ask.visit === generation && !closed;
		failedFor.set(ask.artifactId, { message, reference, holdIds: stayed ? [...(read?.hold_ids ?? [])] : ask.holdIds });
	}
	/**
	 * Says the shown document's failure, once, or drops it when none of its asks is open any more: "Try again" would be about
	 * another ask. Only a bar whose status line is on screen calls this, so no other can use it up.
	 */
	function sayFailure() {
		const id = artifactId, kept = id === null ? undefined : failedFor.get(id);
		if (id === null || kept === undefined) return;
		if (read?.hold_ids.some((hold) => kept.holdIds.includes(hold))) {
			failure = kept.message;
			failureReference = kept.reference;
		}
		failedFor.delete(id);
	}
	/** Whether a read shows an ask the settled answer did not end: a newer one, or, after a refusal, a different set still open. */
	function askLeft(next: ReviewBarRead): boolean {
		if (!next.ask_raised) return false;
		if (next.ask_raised_at !== (settled?.raisedAt ?? null)) return true;
		const refused = settled?.holdIds ?? [], open = next.hold_ids ?? [];
		return phase === 'stale' && (open.length !== refused.length || open.some((hold) => !refused.includes(hold)));
	}

	function setTarget(id: string | null): boolean {
		closed = false;
		if (id === artifactId) return false;
		retry.reset();
		artifactId = id; generation += 1; loadSequence += 1; settled = null;
		read = null; phase = 'ask'; note = ''; receipt = null; noteDemanded = false; failure = ''; failureReference = null;
		return true;
	}
	function pressed(): PressedAsk | null {
		return artifactId ? { artifactId, holdIds: [...(read?.hold_ids ?? [])], raisedAt: read?.ask_raised_at ?? null, visit: generation, feedback: read?.round_feedback_counts } : null;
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
			if ((phase === 'answered' || phase === 'stale') && askLeft(next)) {
				// A request this answer named is still open after the refusal, so the answer to it didn't count.
				failure = ''; failureReference = null;
				if (phase === 'stale' && next.hold_ids?.some((hold) => settled?.holdIds.includes(hold))) failedFor.set(id, { message: SEND_FAILED, reference: null, holdIds: next.hold_ids });
				phase = 'ask'; receipt = null; note = ''; settled = null; noteDemanded = false;
			} else if (phase === 'noting' && !next.ask_raised) {
				phase = 'ask'; note = '';
			}
		} catch {
			if (!current(id, stamp) || sequence !== loadSequence) return;
			retry.schedule();
		}
	}
	function openNote() { if (phase === 'ask') { failure = ''; failureReference = null; phase = 'noting'; } }
	function cancelNote() { if (phase === 'noting') { note = ''; failure = ''; failureReference = null; phase = 'ask'; } }

	/** Run the accept that goes before an approval: how many it accepted, or null when it failed. Only its own document's bars show it. */
	async function acceptBefore(ask: PressedAsk, accept: () => Promise<number | void>): Promise<number | null> {
		const id = ask.artifactId;
		acceptingFor.add(id); failure = ''; failureReference = null;
		try {
			return (await accept()) ?? 0;
		} catch (error) {
			// An accept-all that left accepted text in the document says so on its own line, with its reference.
			const kept = error instanceof SuggestionRefused && error.kind === ACCEPT_UNRECORDED_KEPT;
			fail(ask, kept ? ACCEPT_KEPT : ACCEPT_FAILED, error, kept ? error.reference : null);
			return null;
		} finally {
			acceptingFor.delete(id);
		}
	}

	/**
	 * Send the verdict to the ask it was pressed on. The bar shows the send only while it shows that document;
	 * `from` is where a failed send returns to, with the note kept. `onSendStarted` is told the ask the send names.
	 */
	async function answer(
		verdict: 'approved' | 'changes_requested',
		onSendStarted?: (named: PressedAsk) => void,
		onSendConfirmed?: (answer: ReviewAnswer) => void,
		ask: PressedAsk | null = pressed(),
	): Promise<ReviewAnswerOutcome> {
		if (!ask) return 'ignored';
		// Only an approval waits for anything before it is sent, so only an approval can find another document here.
		if (ask.artifactId !== artifactId) return verdict === 'approved' ? approveElsewhere(ask, onSendStarted, onSendConfirmed) : 'ignored';
		const id = ask.artifactId, stamp = generation;
		if (phase !== 'ask' && phase !== 'noting') return 'ignored';
		if (verdict !== 'approved' && noteRequired() && !note.trim()) { failure = NOTE_NEEDED; failureReference = null; return 'ignored'; }
		// One of several asks may have ended since the press; the server takes an answer only to exactly the open ones.
		const open = ask.holdIds.filter((hold) => read?.hold_ids?.includes(hold));
		const answered: PressedAsk = open.length ? { ...ask, holdIds: open } : ask;
		const from = phase;
		sendingFrom = from;
		phase = 'sending'; failure = ''; failureReference = null;
		onSendStarted?.(answered);
		try {
			const sent = await answerReview(id, verdict, verdict !== 'approved' ? note : '', answered.holdIds);
			// The hold-keyed card overlay must receive the canonical server response even if this bar moved on.
			onSendConfirmed?.(sent);
			if (!current(id, stamp)) return 'sent';
			const counts = sent.feedback_counts;
			settled = answered;
			receipt = { verdict: sent.verdict, sent: counts, at: new Date() };
			phase = 'answered';
			return 'sent';
		} catch (error) {
			if (!current(id, stamp)) { fail(answered, SEND_FAILED, error); return 'failed'; }
			// A closed bar has no one to show a notice to, so whatever the refusal was, it is kept for its document.
			if (closed) {
				phase = from;
				fail(answered, SEND_FAILED, error);
			} else if (error instanceof ReviewRefusal && error.code === 'ask_stale') {
				settled = answered;
				phase = 'stale';
				await load();
			} else if (error instanceof ReviewRefusal && error.code === 'note_required') {
				noteDemanded = true; phase = 'noting'; failure = NOTE_NEEDED; failureReference = null;
			} else {
				phase = from;
				fail(answered, SEND_FAILED, error);
			}
			return 'failed';
		}
	}
	/** The document isn't shown any more: its approval still goes to it, and this bar shows nothing of it. If it can't be sent, the ask stays open there and says so. */
	async function approveElsewhere(
		ask: PressedAsk, onSendStarted?: (named: PressedAsk) => void, onSendConfirmed?: (answer: ReviewAnswer) => void,
	): Promise<ReviewAnswerOutcome> {
		onSendStarted?.(ask);
		try {
			onSendConfirmed?.(await answerReview(ask.artifactId, 'approved', '', ask.holdIds));
			return 'sent';
		} catch (error) {
			fail(ask, SEND_FAILED, error);
			return 'failed';
		}
	}
	return {
		get read() { return read; }, get phase() { return phase; }, get sendingFrom() { return sendingFrom; }, get receipt() { return receipt; },
		get note() { return note; }, set note(value: string) { note = value; },
		get accepting() { return artifactId !== null && acceptingFor.has(artifactId); },
		get failure() { return failure; }, set failure(value: string) { failure = value; failureReference = null; },
		get failureReference() { return failureReference; },
		get visible() { return visible(); },
		get noteRequired() { return noteRequired(); },
		get artifactId() { return artifactId; },
		setTarget, sayFailure, load, deactivate, openNote, cancelNote, pressed, acceptBefore, answer,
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
