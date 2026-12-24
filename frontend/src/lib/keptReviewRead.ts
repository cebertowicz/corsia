import { fetchReviewBar, type ReviewBarRead } from '$lib/api/reviewBar';
import { token } from '$lib/stores/sessionToken';
import { on } from '$lib/ws/events';

/**
 * The last read of each document whose ask is still open, so opening the document again draws its bar in the first
 * frame and the text never moves down to make room. The next read replaces it; an answer sends the ask's own ids, so
 * the server refuses one that ended meanwhile.
 */
const kept = new Map<string, ReviewBarRead>();
/** The newest re-read of each document still under way; anything kept or forgotten since makes its answer old. */
const reading = new Map<string, symbol>();

function forgetAll(): void {
	kept.clear();
	reading.clear();
}
// Another person's session never sees this one's asks.
token.subscribe(forgetAll);

export const keptReviewRead = (artifactId: string): ReviewBarRead | null => kept.get(artifactId) ?? null;

export function keepReviewRead(artifactId: string, read: ReviewBarRead): void {
	reading.delete(artifactId);
	if (read.ask_raised || read.person_step) kept.set(artifactId, read);
	else kept.delete(artifactId);
}

export function forgetReviewRead(artifactId: string): void {
	reading.delete(artifactId);
	kept.delete(artifactId);
}

/**
 * An ask can end while its document is closed (withdrawn, or answered on another device). Its kept read is read again
 * when the asking agent's plan or the document changes, so the document never opens under a bar that then goes away.
 * A document on screen is re-read by its own bar first, and the wait leaves it time to.
 */
const REREAD_AFTER_MS = 400;
const changed = new Map<string, ReviewBarRead>();
let timer: ReturnType<typeof setTimeout> | undefined;

async function reread(artifactId: string): Promise<void> {
	const mine = Symbol();
	reading.set(artifactId, mine);
	const next = await fetchReviewBar(artifactId).catch(() => null);
	if (reading.get(artifactId) !== mine) return;
	// A read that failed can't say the ask is still open, so the document opens without its bar, as on a first open.
	if (next) keepReviewRead(artifactId, next);
	else forgetReviewRead(artifactId);
}

function rereadWhere(touched: (artifactId: string, read: ReviewBarRead) => boolean): void {
	for (const [id, read] of kept) if (touched(id, read)) changed.set(id, read);
	if (changed.size === 0) return;
	timer ??= setTimeout(() => {
		timer = undefined;
		const due = [...changed];
		changed.clear();
		for (const [id, read] of due) if (kept.get(id) === read) void reread(id);
	}, REREAD_AFTER_MS);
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
