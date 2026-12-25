import { describe, expect, it } from 'vitest';
import {
	cardStateLabel,
	cardStateTone,
	nodeDisplayLabel,
	nodeDisplayState,
	nodeStateTone,
	nodeSubline,
	nodeSublineParts,
	ordinal,
	planCardState,
} from '$lib/components/plans/planDisplay';
import type {
	OperatorNode,
	OperatorPlanEntry,
	OperatorPlanLabelKey,
} from '$lib/api/plans';

const DISTRIBUTION = {
	done: 0, active: 0, pending_ready: 1, review_parent_agent: 0,
	review_human: 0, waiting: 0, blocked: 0, paused: 0, failed: 0,
};

const COST = {
	commitment_id: 'n1',
	attempts: { total: 0, failed: 0, correction: 0, delegated: 0 },
	tokens: { known: null, unknown_rows: 0 },
	model_cost_usd: { known: null, unknown_rows: 0 },
	usage_recording_failures: 0,
	priceable_recording_failures: 0,
	elapsed_seconds: { settled_seconds: 0, status: 'in_progress' as const, open_starts: [] },
	user_effort: { known_plan_actions: 0, status: 'partial' as const },
};

const AMOUNT = {
	tokens: { known: null, unknown_rows: 0 },
	model_cost_usd: { known: null, unknown_rows: 0 },
	usage_recording_failures: 0,
	priceable_recording_failures: 0,
	execution: { settled_seconds: 0, open_starts: [], unknown_turns: 0, turns: { completed: 0, error: 0, cancelled: 0, running: 0, waiting_retry: 0 } },
	waiting: { settled_seconds: 0, open_starts: [] },
};
const NODE_COST = { own: AMOUNT, rolled: AMOUNT };

function entry(over: Partial<OperatorPlanEntry> = {}): OperatorPlanEntry {
	return {
		plan: {
			id: 'p1', owner_kind: 'thread', owner_id: 't1',
			state: 'active', revision: 1, updated_at: 'now',
		},
		owner: { label: 'Thread', project_id: null, thread_id: 't1' },
		progress: { done: 0, total: 1, open: 1, open_above: 1, liveness: 'idle', distribution: DISTRIBUTION },
		display: { label_key: 'waiting', tone_key: 'waiting' },
		oversize: null,
		current_node_ids: [],
		next_node_ids: [],
		nodes: [], folds: [], root_count: 0,
		...over,
	};
}

function node(over: Partial<OperatorNode> = {}): OperatorNode {
	return {
		id: 'n1', parent_id: null, depth: 0, kind: 'task', title: 'Task',
		description: null, acceptance_criteria: 'DOD', state: 'pending',
		unmet_dependencies: [], held_by: null, revision: 1, requirements_revision: 1,
		commitment_id: 'n1', updated_at: 'now', last_transition_at: 'now', folded: false, container: false,
		requires_user_action: false, ask_open: false,
		executor: { thread_id: 't1', label: 'Agent' },
		execution: {
			condition: 'ready', primary_reason: null, causes: [], selection: null,
			conflict: null, attempt_count: 0, friction_count: 0, attempts: [],
		},
		display: { label_key: 'working', tone_key: 'active' },
		status_reason: null, evidence: null, commitment_cost: COST, node_cost: NODE_COST, initiative: null, branch_progress: null, attention_path: [],
		completion: null, child: null, review: null,
		discussion_artifact_id: null, artifacts: [], user_actions: [],
		...over,
	};
}

describe('contract-v2 server display keys', () => {
	it('uses the server plan key despite contradictory lifecycle and liveness fields', () => {
		const value = entry({
			plan: {
				id: 'p1', owner_kind: 'thread', owner_id: 't1',
				state: 'paused', revision: 1, updated_at: 'now',
			},
			progress: {
				done: 1, total: 1, open: 0, open_above: 0, liveness: 'advancing',
				distribution: { ...DISTRIBUTION, done: 1, pending_ready: 0 },
			},
			display: { label_key: 'working', tone_key: 'active' },
		});
		expect(planCardState(value)).toBe('working');
		expect(cardStateTone(value)).toBe('active');
	});

	it('fails visibly when a future server display key is unknown', () => {
		const futurePlan = entry();
		futurePlan.display = {
			label_key: 'future_plan_state' as OperatorPlanEntry['display']['label_key'],
			tone_key: 'future_tone' as OperatorPlanEntry['display']['tone_key'],
		};
		const futureNode = node();
		futureNode.display = {
			label_key: 'future_node_state' as OperatorNode['display']['label_key'],
			tone_key: 'future_tone' as OperatorNode['display']['tone_key'],
		};

		expect(planCardState(futurePlan)).toBe('unknown');
		expect(cardStateLabel('unknown')).toBe('Unavailable');
		expect(cardStateTone(futurePlan)).toBe('unknown');
		expect(nodeDisplayState(futureNode)).toBe('unknown');
		expect(nodeDisplayLabel(futureNode)).toBe('Unavailable');
		expect(nodeStateTone(futureNode)).toBe('unknown');
	});

	it('uses the server node keys despite contradictory lifecycle and blocked fields', () => {
		const value = node({
			state: 'accepted',
			unmet_dependencies: [], held_by: 'user',
			display: { label_key: 'waiting', tone_key: 'waiting' },
		});
		expect(nodeDisplayState(value)).toBe('waiting');
		expect(nodeDisplayLabel(value, true)).toBe('Waiting');
		expect(nodeStateTone(value)).toBe('waiting');
	});

	it('renders every non-settled server node label key', () => {
		const labels = {
			working: 'Working',
			needs_you: 'Needs you',
			waiting: 'Waiting',
		} as const;
		for (const [label_key, label] of Object.entries(labels)) {
			expect(nodeDisplayLabel(node({
				display: { label_key: label_key as keyof typeof labels, tone_key: 'waiting' },
			}))).toBe(label);
		}
	});

	it.each([
		['accepted', 'complete', 'Done'],
		['closed', 'closed', 'Won’t do'],
		['failed', 'failed', 'Failed'],
	] as const)('uses the settled outcome word for a %s node', (state, tone, label) => {
		const value = node({ state, display: { label_key: 'finished', tone_key: tone } });
		expect(nodeDisplayLabel(value)).toBe(label);
		expect(nodeStateTone(value)).toBe(tone);
		expect(nodeDisplayState(value)).toBe('finished');
	});

	it('keeps an unsettled archived node reading Finished, with Archived below', () => {
		const value = node({ state: 'pending', display: { label_key: 'finished', tone_key: 'closed' } });
		expect(nodeDisplayLabel(value)).toBe('Finished');
		expect(nodeSubline(value)).toMatch(/^Archived/);
	});

	it.each([
		['complete', 'Done'],
		['closed', 'Won’t do'],
		['failed', 'Failed'],
	] as const)('says what an open container’s %s work did, row and details alike', (tone, label) => {
		const value = node({
			state: 'active',
			branch_progress: { done: 3, total: 3 },
			display: { label_key: 'finished', tone_key: tone },
		});
		expect(nodeDisplayLabel(value)).toBe(label);
		expect(nodeSubline(value)).toMatch(new RegExp(`^${label}`));
	});

	it('labels every server plan state', () => {
		// Exhaustive by construction: a new OperatorPlanLabelKey that nobody
		// maps fails here rather than silently rendering "Unavailable" to a
		// user. The Record type makes omission a compile error too.
		const expected: Record<OperatorPlanLabelKey, string> = {
			working: 'Working',
			needs_you: 'Needs you',
			waiting: 'Waiting',
			finished: 'Finished',
		};
		for (const [key, label] of Object.entries(expected)) {
			const value = entry();
			value.display = {
				label_key: key as OperatorPlanLabelKey,
				tone_key: 'waiting',
			};
			const state = planCardState(value);
			expect(state, `${key} must map to a known card state`).not.toBe('unknown');
			expect(cardStateLabel(state)).toBe(label);
		}
	});
});

describe('a Later member subline', () => {
	const NOW = new Date(2026, 8, 25, 10, 0);

	it('leads with the bare ordinal, then the agent’s reason', () => {
		const member = node({ later: true, later_reason: 'Waiting on the design review' });
		expect(nodeSublineParts(member, NOW, undefined, { n: 3 }).lead).toBe('3rd · Waiting on the design review');
	});

	it('says only the ordinal when the agent gave no reason', () => {
		expect(nodeSublineParts(node({ later: true }), NOW, undefined, { n: 4 }).lead).toBe('4th');
	});
});

describe('ordinal', () => {
	it.each([
		[1, '1st'], [2, '2nd'], [3, '3rd'], [4, '4th'], [11, '11th'], [12, '12th'], [13, '13th'],
		[21, '21st'], [22, '22nd'], [23, '23rd'], [24, '24th'], [101, '101st'], [111, '111th'],
		[112, '112th'], [113, '113th'], [121, '121st'],
	] as const)('%i reads %s', (n, want) => expect(ordinal(n)).toBe(want));
});
