import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import {
	answerReview, ReviewRefusal,
	type FeedbackCounts, type ReviewAnswer, type ReviewBarRead, type ReviewVerdict,
} from '$lib/api/reviewBar';
import type { DocumentAsk } from '$lib/stores/documentBar';
import { personStepAsk } from '$lib/components/comments/commentTask';
import { createReviewBarRetry } from '$lib/reviewBarRetry';
import { textSha256 } from '$lib/stores/documentWire';
import { forgetReviewRead, keepReviewRead, keptReviewRead, readReviewBar } from '$lib/keptReviewRead';

export const REVIEW_ANSWERED = Symbol('review-answered');
/** Context key: Activity's place in a review's unread replies ("1 of 3 replies"), shown after the ask; empty when none. */
export const REVIEW_REPLIES = Symbol('review-replies');

export type ReviewBarPhase = 'ask' | 'noting' | 'sending' | 'answered' | 'stale';
export type ReviewAnswerOutcome = 'sent' | 'ignored' | 'failed';
export interface ReviewReceipt { verdict: ReviewVerdict; sent: FeedbackCounts; at: Date }
/** What a press on the bar acts on: the document and the asks it showed then. An answer sent later still goes to these. `visit` is the bar's stay on the document. */
export interface PressedAsk { artifactId: string; holdIds: string[]; raisedAt: string | null; visit: number; feedback?: FeedbackCounts; text?: string }

export const SEND_FAILED = "Couldn’t send. Try again.";
export const ACCEPT_FAILED = 'Couldn’t accept the suggestions. Try again.';
export const NOTE_NEEDED = 'Say what should change.';
export const DRAFT_OPEN = 'Finish or discard your comment first';

// Kept for the page, by document: an accept and the send after it run on when their bar is gone or shows another document.
/** The documents whose Approve is still accepting suggestions. */
const acceptingFor = new SvelteSet<string>();
/**
 * Each document's last failure and the asks it is said on, until a bar on screen shows an ask of that document.
 * `visit` is the stay it happened in, when the person was still there.
 */
const failedFor = new SvelteMap<string, { message: string; holdIds: string[]; visit?: number }>();
/** Counts every bar's stays on a document, so no two share a number. */
let visits = 0;
export function resetReviewBarForTests(): void { acceptingFor.clear(); failedFor.clear(); }

/** Send the verdict to the asks pressed on. An approval of a document names the text approved by its hash. */
async function send(ask: PressedAsk, verdict: 'approved' | 'changes_requested', note: string): Promise<ReviewAnswer> {
	const args: [string, typeof verdict, string, string[]] = [ask.artifactId, verdict, note, ask.holdIds];
	if (verdict !== 'approved' || ask.text === undefined) return answerReview(...args);
	return answerReview(...args, await textSha256(ask.text));
}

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
	/** `read` is what the document's last bar heard; this one's own read has not answered yet. */
	let kept = $state(false);
	let phase = $state<ReviewBarPhase>('ask');
	/** The layout a send came from: the sending bar keeps it, so nothing remounts under the user's hands. */
	let sendingFrom = $state<'ask' | 'noting'>('ask');
	let note = $state('');
	let failure = $state('');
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
	function fail(ask: PressedAsk, message: string, error: unknown) {
		console.error('[review bar] an answer or the accept before it failed', error);
		const stayed = ask.visit === generation && !closed;
		failedFor.set(ask.artifactId, stayed ? { message, holdIds: [...(read?.hold_ids ?? [])], visit: generation } : { message, holdIds: ask.holdIds });
	}
	/**
	 * Says the shown document's failure, once, or drops it when none of its asks is open any more: "Try again" would be about
	 * another ask. Only a bar whose status line is on screen calls this, so no other can use it up. A kept read can't tell
	 * which asks are still open, so a failure from before this visit waits for this bar's own read.
	 */
	function sayFailure() {
		const id = artifactId, failed = id === null ? undefined : failedFor.get(id);
		if (id === null || failed === undefined || (kept && failed.visit !== generation)) return;
		if (read?.hold_ids.some((hold) => failed.holdIds.includes(hold))) failure = failed.message;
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
		artifactId = id; generation = ++visits; loadSequence += 1; settled = null;
		read = id ? keptReviewRead(id) : null; kept = read !== null; phase = 'ask'; note = ''; receipt = null; noteDemanded = false; failure = '';
		return true;
	}
	/** `text` is the document on screen at the press, where the bar has one. */
	function pressed(text?: string): PressedAsk | null {
		return artifactId ? { artifactId, holdIds: [...(read?.hold_ids ?? [])], raisedAt: read?.ask_raised_at ?? null, visit: generation, feedback: read?.round_feedback_counts, text } : null;
	}
	async function load(isRetry = false) {
		if (isRetry) retry.cancel(); else retry.reset();
		const id = artifactId, stamp = generation, sequence = ++loadSequence;
		if (!id) return;
		try {
			const next = await readReviewBar(id);
			if (!current(id, stamp) || sequence !== loadSequence) return;
			retry.reset();
			read = next; kept = false;
			keepReviewRead(id, next);
			if ((phase === 'answered' || phase === 'stale') && askLeft(next)) {
				// A request this answer named is still open after the refusal, so the answer to it didn't count.
				failure = '';
				if (phase === 'stale' && next.hold_ids?.some((hold) => settled?.holdIds.includes(hold))) failedFor.set(id, { message: SEND_FAILED, holdIds: next.hold_ids });
				phase = 'ask'; receipt = null; note = ''; settled = null; noteDemanded = false;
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

	/** Run the accept that goes before an approval: how many it accepted, or null when it failed. Only its own document's bars show it. */
	async function acceptBefore(ask: PressedAsk, accept: () => Promise<number | void>): Promise<number | null> {
		const id = ask.artifactId;
		acceptingFor.add(id); failure = '';
		try {
			return (await accept()) ?? 0;
		} catch (error) {
			fail(ask, ACCEPT_FAILED, error);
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
		if (verdict !== 'approved' && noteRequired() && !note.trim()) { failure = NOTE_NEEDED; return 'ignored'; }
		// One of several asks may have ended since the press; the server takes an answer only to exactly the open ones.
		const open = ask.holdIds.filter((hold) => read?.hold_ids?.includes(hold));
		const answered: PressedAsk = open.length ? { ...ask, holdIds: open } : ask;
		const from = phase;
		sendingFrom = from;
		phase = 'sending'; failure = '';
		onSendStarted?.(answered);
		try {
			const sent = await send(answered, verdict, verdict !== 'approved' ? note : '');
			// The hold-keyed card overlay must receive the canonical server response even if this bar moved on.
			onSendConfirmed?.(sent);
			forgetReviewRead(id);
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
				// The text moved on, the ask did not: it stays, and says so.
				if (error.cause === 'document_changed') { phase = 'ask'; failure = error.message; }
			} else if (error instanceof ReviewRefusal && error.code === 'note_required') {
				noteDemanded = true; phase = 'noting'; failure = NOTE_NEEDED;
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
			onSendConfirmed?.(await send(ask, 'approved', ''));
			forgetReviewRead(ask.artifactId);
			return 'sent';
		} catch (error) {
			fail(ask, SEND_FAILED, error);
			return 'failed';
		}
	}
	return {
		get read() { return read; }, get kept() { return kept; }, get phase() { return phase; }, get sendingFrom() { return sendingFrom; }, get receipt() { return receipt; },
		get note() { return note; }, set note(value: string) { note = value; },
		get accepting() { return artifactId !== null && acceptingFor.has(artifactId); },
		get failure() { return failure; }, set failure(value: string) { failure = value; },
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
