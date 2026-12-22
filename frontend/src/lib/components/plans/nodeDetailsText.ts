import type { OperatorArtifactLink, OperatorCostAmount, OperatorExecutionCause, OperatorNode } from '$lib/api/plans';
import { formatCost } from '$lib/stores/costs';

/** The linked how-to that replaces a user step's inline details. */
export function personStepInstructionsDocument(node: OperatorNode): OperatorArtifactLink | undefined {
	return node.assignee === 'user'
		? node.artifacts.find((artifact) => artifact.role === 'input' && artifact.type === 'document')
		: undefined;
}

/**
 * Who moves a waiting node next, in the reader's words. An agent moving its own
 * work is the default and goes unsaid; only someone else is worth a line.
 */
const NEXT_MOVE: Partial<Record<OperatorExecutionCause['owner_kind'], string>> = {
	user: 'You',
	external: 'Outside CORSIA',
	system: 'CORSIA',
};

/**
 * Plain words for the reasons `plans/admission_attempts.release` callers pass.
 * Some callers pass their own reason, so a reason missing here still shows,
 * as its own words, rather than hiding behind a generic ending.
 */
const TRY_ENDINGS: Record<string, string> = {
	failed: 'released after failure',
	review_rejected: 'review sent it back',
	review_requested: 'sent for review',
	accepted: 'accepted',
	closed: 'closed',
	archived: 'archived',
	requirements_changed: 'requirements changed',
	executor_changed: 'reassigned to another agent',
	dependency_blocked: 'stopped for a prerequisite',
	watch_armed: 'set aside to wait',
	paused: 'paused',
	blocked: 'blocked',
	spawned_thread_attached: 'handed to a worker',
	selection_invalidated: 'set aside',
	turn_terminal: 'run ended',
};

/** Compact count formatting shared by plan details and finished-work summaries. */
export const compactNumber = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });

export function nextMove(causes: OperatorExecutionCause[]): string | null {
	const owners = [...new Set(
		causes
			.filter((cause) => cause.owner_kind !== 'thread')
			.map((cause) => NEXT_MOVE[cause.owner_kind] ?? cause.owner_kind),
	)];
	return owners.length ? owners.join(', ') : null;
}

export function tryEnding(releasedAt: string | null, reason: string | null): string {
	if (!releasedAt) return 'current';
	if (!reason) return 'ended';
	return TRY_ENDINGS[reason] ?? reason.replaceAll('_', ' ');
}

export function duration(totalSeconds: number): string {
	const days = Math.floor(totalSeconds / 86_400);
	const hours = Math.floor((totalSeconds % 86_400) / 3_600);
	const minutes = Math.floor((totalSeconds % 3_600) / 60);
	const seconds = totalSeconds % 60;
	if (days > 0) return `${days}d ${hours}h`;
	if (hours > 0) return `${hours}h ${minutes}m`;
	if (minutes > 0) return `${minutes}m ${seconds}s`;
	return `${seconds}s`;
}

export function tokens(value: number): string {
	return `${compactNumber.format(value)} tokens`;
}

/** A measured fact stays visibly partial when any matching usage was not recorded. */
function lowerBound(value: string, incomplete: boolean): string {
	return incomplete ? `at least ${value}` : value;
}

/** The spend facts a cost line reads; a commitment total carries these without the time facts. */
type SpendFacts = Pick<
	OperatorCostAmount,
	'tokens' | 'model_cost_usd' | 'usage_recording_failures' | 'priceable_recording_failures'
>;

function tokensIncomplete(amount: SpendFacts): boolean {
	return amount.tokens.unknown_rows > 0 || amount.usage_recording_failures > 0;
}

/**
 * The token count worth showing, or null for an empty fact. The server reports
 * a known 0 for work that never ran a Turn; with no recording gap that 0 says
 * nothing, so it disappears like any other empty detail fact.
 */
function shownTokens(amount: SpendFacts): number | null {
	const known = amount.tokens.known;
	return known !== null && (known > 0 || tokensIncomplete(amount)) ? known : null;
}

/** The token fragment every combined line shares, or null for an empty fact. */
function tokenPhrase(amount: SpendFacts): string | null {
	const known = shownTokens(amount);
	return known === null ? null : lowerBound(tokens(known), tokensIncomplete(amount));
}

/** Tokens are the stable subscription-backed usage fact on every detail row that used any. */
export function tokenLine(amount: SpendFacts): string | null {
	const known = shownTokens(amount);
	if (known !== null) return lowerBound(compactNumber.format(known), tokensIncomplete(amount));
	return tokensIncomplete(amount) ? 'not recorded' : null;
}

/**
 * Dollars are what the tokens would cost at the provider's public API list
 * price, so every dollar figure says so. Omitted when no priced amount exists.
 * `recordingFailures` is the priceable share: a failure on a model with no API
 * price (a local model) cannot change the dollars, so it never hedges them.
 */
function apiEquivalent(
	cost: OperatorCostAmount['model_cost_usd'],
	recordingFailures: number,
): string | null {
	if (cost.known === null || cost.known <= 0) return null;
	const amount = lowerBound(formatCost(cost.known), cost.unknown_rows > 0 || recordingFailures > 0);
	return `${amount} API-equivalent`;
}

export function dollarLine(amount: SpendFacts): string | null {
	return apiEquivalent(amount.model_cost_usd, amount.priceable_recording_failures);
}

/** Compact combined wording retained for revision/follow-up totals. */
export function costLine(amount: SpendFacts): string | null {
	return [dollarLine(amount), tokenPhrase(amount)]
		.filter((part): part is string => part !== null).join(' · ') || null;
}

/** A settled figure plus the time its open spans have run until `now`. */
export function liveSeconds(part: { settled_seconds: number; open_starts: string[] }, now: number): number {
	return part.settled_seconds + part.open_starts.reduce((total, start) => total + Math.max(0, Math.floor((now - Date.parse(start)) / 1000)), 0);
}

/** Time spent in model Turns, separate from cost and wall-clock waiting. */
export function workingTime(amount: OperatorCostAmount, now = Date.now()): string | null {
	const ran = Object.values(amount.execution.turns).some((count) => count > 0)
		|| liveSeconds(amount.execution, now) > 0;
	return ran
		? lowerBound(duration(liveSeconds(amount.execution, now)), amount.execution.unknown_turns > 0)
		: null;
}

/** Wall-clock waiting, separate from both execution time and spend. */
export function waitingTime(amount: OperatorCostAmount, now = Date.now()): string | null {
	const seconds = liveSeconds(amount.waiting, now);
	return seconds > 0 ? duration(seconds) : null;
}

/** Whether sub-steps add a known fact this human summary renders. */
export function ownDiffers(node: OperatorNode, now = Date.now()): boolean {
	const { own, rolled } = node.node_cost;
	return own.tokens.known !== rolled.tokens.known
		|| own.model_cost_usd.known !== rolled.model_cost_usd.known
		|| liveSeconds(own.execution, now) !== liveSeconds(rolled.execution, now)
		|| liveSeconds(own.waiting, now) !== liveSeconds(rolled.waiting, now);
}

/**
 * The node with its revisions and follow-ups, when they add something. A task
 * with none is its own commitment, so that total would only repeat its cost.
 */
export function withFollowUps(node: OperatorNode): string | null {
	const commitment = node.commitment_cost;
	if (!commitment) return null;
	const { rolled } = node.node_cost;
	const incomplete = commitment.tokens.unknown_rows > 0
		|| commitment.model_cost_usd.unknown_rows > 0
		|| commitment.usage_recording_failures > 0;
	const hasLaterAttempts = commitment.attempts.total > node.execution.attempt_count;
	const adds = commitment.tokens.known !== rolled.tokens.known
		|| commitment.model_cost_usd.known !== rolled.model_cost_usd.known
		|| (hasLaterAttempts && incomplete);
	if (!adds) return null;
	// Exact counts can differ by a few tokens and still read the same; say it once.
	const line = costLine(commitment);
	return line && line !== costLine(rolled) ? line : null;
}

/**
 * The Initiative total line as a label and segments: the label rides with the
 * first segment, and the line wraps only between segments. Tokens, time, then the follow-up count;
 * no dollars. Each fragment is the amount's own wording, so "at least" and
 * a missing figure follow the same rules as the lines above it.
 */
export function initiativeLine(node: OperatorNode, now = Date.now()): { label: string; segments: string[] } | null {
	const initiative = node.initiative;
	if (!initiative) return null;
	const { cost, follow_ups: count, open } = initiative;
	const segments: string[] = [];
	const spent = tokenPhrase(cost);
	if (spent) segments.push(spent);
	else if (tokensIncomplete(cost)) segments.push('tokens not recorded');
	const working = workingTime(cost, now);
	if (working) segments.push(`${working} working`);
	segments.push(`${count} ${count === 1 ? 'follow-up' : 'follow-ups'}`);
	return { label: `Initiative total${open ? ' so far' : ''}:`, segments };
}

export function isFinished(node: OperatorNode): boolean {
	return node.execution.condition === 'terminal';
}

export function artifactCount(count: number): string {
	return `${count} ${count === 1 ? 'artifact' : 'artifacts'} linked`;
}
