import type { ReviewBarRead } from '$lib/api/reviewBar';
import { token } from '$lib/stores/sessionToken';

/**
 * The last read of each document whose ask is still open, so opening the document again draws its bar in the first
 * frame and the text never moves down to make room. The next read replaces it; an answer sends the ask's own ids, so
 * the server refuses one that ended meanwhile.
 */
const kept = new Map<string, ReviewBarRead>();
// Another person's session never sees this one's asks.
token.subscribe(() => kept.clear());

export const keptReviewRead = (artifactId: string): ReviewBarRead | null => kept.get(artifactId) ?? null;

export function keepReviewRead(artifactId: string, read: ReviewBarRead): void {
	if (read.ask_raised || read.person_step) kept.set(artifactId, read);
	else kept.delete(artifactId);
}

export function forgetReviewRead(artifactId: string): void {
	kept.delete(artifactId);
}
