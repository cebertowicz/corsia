import { fetchReviewBar, type ReviewBarRead } from '$lib/api/reviewBar';
import { token } from '$lib/stores/sessionToken';
import { on } from '$lib/ws/events';

/**
 * The last read of each document whose ask is still open, so opening the document again draws its bar in the first
 * frame and the text never moves down to make room. The next read replaces it; an answer sends the ask's own ids, so
 * the server refuses one that ended meanwhile.
 */
const kept = new Map<string, ReviewBarRead>();
/** The end of the newest read of each document still under way, its bar's own included. */
const reading = new Map<string, Promise<void>>();
/** Kept documents that changed since they were last read. */
const changed = new Set<string>();
/** Documents that changed while the newest read of them was under way, so its answer may be from before the change. */
const changedSince = new Set<string>();
/** How many bars each document has on screen. */
const shown = new Map<string, number>();

function forgetAll(): void {
	kept.clear();
	changed.clear();
	for (const id of reading.keys()) changedSince.add(id);
}
// Another person's session never sees this one's asks.
token.subscribe(forgetAll);

export const keptReviewRead = (artifactId: string): ReviewBarRead | null => kept.get(artifactId) ?? null;

function keep(artifactId: string, read: ReviewBarRead): void {
	if (read.ask_raised || read.person_step) kept.set(artifactId, read);
	else kept.delete(artifactId);
}

/** What the document's own bar read. It answers every change from before that read began; a later one is still to be read. */
export function keepReviewRead(artifactId: string, read: ReviewBarRead): void {
	if (changedSince.has(artifactId)) changed.add(artifactId);
	else changed.delete(artifactId);
	keep(artifactId, read);
}

export function forgetReviewRead(artifactId: string): void {
	changed.delete(artifactId);
	kept.delete(artifactId);
}

/** Every read of a document's bar starts here, so a kept one is never read again beside a read still under way. */
export function readReviewBar(artifactId: string): Promise<ReviewBarRead> {
	changedSince.delete(artifactId);
	const read = fetchReviewBar(artifactId);
	const end = () => { if (reading.get(artifactId) === ended) reading.delete(artifactId); };
	const ended: Promise<void> = read.then(end, end);
	reading.set(artifactId, ended);
	return read;
}

/**
 * An ask can end while its document is closed (withdrawn, or answered on another device). Its kept read is read again
 * when the asking agent's plan or the document changes, so the document never opens under a bar that then goes away.
 * Counted from the last change that touched this document. Each document has its own wait: a change to another never puts
 * it off. While its bar is on screen only the bar reads it.
 */
const REREAD_AFTER_MS = 400;
const timers = new Map<string, ReturnType<typeof setTimeout>>();

/** Documents whose re-read is under way: one at a time each, so a later change waits for it and then is read once. */
const rereading = new Set<string>();

async function reread(artifactId: string): Promise<void> {
	if (rereading.has(artifactId)) return;
	rereading.add(artifactId);
	for (;;) {
		while (reading.has(artifactId)) await reading.get(artifactId);
		// Its bar hears every change and reads for itself; what it hasn't read when it goes is read then (`reviewBarShown`).
		if (shown.has(artifactId)) break;
		const was = kept.get(artifactId);
		// Nothing changed since the last read, its own bar's included, or the ask has ended.
		if (!changed.delete(artifactId) || !was) break;
		const next = await readReviewBar(artifactId).catch(() => null);
		// Its own bar read it, or the person answered, meanwhile.
		if (kept.get(artifactId) !== was) continue;
		// A read that failed can't say the ask is still open, so the document opens without its bar, as on a first open.
		if (next) keep(artifactId, next);
		else forgetReviewRead(artifactId);
	}
	rereading.delete(artifactId);
}

/** A document's bar is on screen until the returned function is called. */
export function reviewBarShown(artifactId: string): () => void {
	shown.set(artifactId, (shown.get(artifactId) ?? 0) + 1);
	return () => {
		const left = shown.get(artifactId)! - 1;
		if (left > 0) { shown.set(artifactId, left); return; }
		shown.delete(artifactId);
		// A wait still running reads it when it ends.
		if (changed.has(artifactId) && !timers.has(artifactId)) void reread(artifactId);
	};
}

function rereadWhere(touched: (artifactId: string, read: ReviewBarRead) => boolean): void {
	for (const id of reading.keys()) {
		const was = kept.get(id);
		// A first read can't say yet whose change would touch it, so any may.
		if (!was || touched(id, was)) changedSince.add(id);
	}
	for (const [id, read] of kept) {
		if (!touched(id, read)) continue;
		changed.add(id);
		clearTimeout(timers.get(id));
		timers.set(id, setTimeout(() => { timers.delete(id); void reread(id); }, REREAD_AFTER_MS));
	}
}

interface ChangedPlan { plan_id?: string; owner?: { id?: string } }
on('plans_changed', (message: { plans?: ChangedPlan[] } | undefined) => {
	const plans = message?.plans ?? [];
	rereadWhere((_, read) => plans.some((plan) =>
		(!!read.asker && plan.owner?.id === read.asker.id) || (!!read.person_step && plan.plan_id === read.person_step.plan_id)));
});
on('artifacts_changed', (message: { artifact_id?: string } | undefined) => rereadWhere((id) => id === message?.artifact_id));
// Changes sent while the connection was down never arrive, so nothing kept from before it is trusted.
on('connected', forgetAll);
