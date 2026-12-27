import { afterEach, beforeEach, expect, expectTypeOf, it, vi } from 'vitest';
import * as api from '$lib/api/plans';
import type { OperatorEnvelope } from '$lib/api/plans';
import { planKeySet, planQuery } from '$lib/stores/planQuery.svelte';
import { entryFor, operatorEntryFor, refresh, resetPlanRuntimeForTests } from '$lib/stores/plans.svelte';
import { token } from '$lib/stores/auth';

/** Checked by svelte-check; never invokes runes outside a component. */
export function compileQueryContracts() {
	const operator = planQuery(() => ({ kind: 'thread', id: 't' }));
	expectTypeOf(operator.payload).toEqualTypeOf<OperatorEnvelope | null>();
	expectTypeOf(entryFor('thread:t').payload).toEqualTypeOf<OperatorEnvelope | null>();
	// @ts-expect-error Arbitrary strings cannot promise a cache representation.
	entryFor('unknown');
	const detail = planKeySet(() => [{ kind: 'child', id: 'n' }], () => ({ kind: 'workspace' }));
	expectTypeOf(detail.state({ kind: 'child', id: 'n' }).payload).toEqualTypeOf<OperatorEnvelope | null>();
}

beforeEach(() => { resetPlanRuntimeForTests(); token.set('test-bearer'); });
afterEach(() => vi.restoreAllMocks());

it('rejects a representation mismatch before it enters the operator cache', async () => {
	const wrong = {
		contract_version: 1, representation: 'activity_scope_index', as_of: 'now',
		target: { kind: 'workspace_scope', id: 'w', label: 'Workspace' },
		revision_token: 'wrong', plans: [], attention: { awaiting_count: 0 },
	};
	vi.spyOn(api, 'readOperatorThread').mockResolvedValue({
		status: 'fresh', etag: 'wrong',
		// @ts-expect-error Deliberate invalid adapter result to exercise admission.
		payload: wrong,
	});
	await refresh({ kind: 'thread', id: 't' });
	const entry = operatorEntryFor({ kind: 'thread', id: 't' });
	expect(entry.status).toBe('error');
	expect(entry.payload).toBeNull();
	expect(entry.etag).toBeNull();
	expect(entry.errorMessage).toContain('wrong representation');
});
