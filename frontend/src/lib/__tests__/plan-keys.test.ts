import { describe, it, expect } from 'vitest';
import { planKeyString, parseKeyString, keyMatchesChange, type OperatorKey } from '$lib/stores/planKeys';

describe('planKeyString / parseKeyString', () => {
	it('round-trips workspace, project, thread, and child keys', () => {
		const keys: OperatorKey[] = [
			{ kind: 'workspace' },
			{ kind: 'project', id: 'p1' },
			{ kind: 'thread', id: 't1' },
			{ kind: 'child', id: 'n1' },
		];
		for (const key of keys) {
			expect(parseKeyString(planKeyString(key))).toEqual(key);
		}
	});

	it('is stable across rebuilt-but-equal key objects', () => {
		const a: OperatorKey = { kind: 'thread', id: 't1' };
		const b: OperatorKey = { kind: 'thread', id: 't1' };
		expect(planKeyString(a)).toBe(planKeyString(b));
	});

	it('rejects malformed strings', () => {
		expect(parseKeyString('bogus')).toBeNull();
		expect(parseKeyString('thread:')).toBeNull();
	});

	it('round-trips ids containing colons', () => {
		const key: OperatorKey = { kind: 'thread', id: 'a:b:c' };
		expect(parseKeyString(planKeyString(key))).toEqual(key);
	});
});

describe('keyMatchesChange', () => {
	const scope = { workspace_id: 'ws', project_id: 'p1' };

	it('workspace and project scopes match plan changes inside them', () => {
		const change = {
			plan_id: 'x', revision: 1, owner: { kind: 'thread', id: 't1' }, scope,
		};
		expect(keyMatchesChange({ kind: 'workspace' }, null, change)).toBe(true);
		expect(keyMatchesChange({ kind: 'project', id: 'p1' }, null, change)).toBe(true);
		expect(keyMatchesChange({ kind: 'project', id: 'p2' }, null, change)).toBe(false);
	});

	it('thread matches only its own plan owner', () => {
		const key: OperatorKey = { kind: 'thread', id: 't1' };
		expect(keyMatchesChange(key, null, {
			plan_id: 'x', revision: 1, owner: { kind: 'thread', id: 't1' }, scope,
		})).toBe(true);
		expect(keyMatchesChange(key, null, {
			plan_id: 'x', revision: 1, owner: { kind: 'thread', id: 't2' }, scope,
		})).toBe(false);
	});

	it('child matches its resolved owner thread, never the node id', () => {
		const key: OperatorKey = { kind: 'child', id: 'node-1' };
		expect(keyMatchesChange(key, 'child-thread', {
			plan_id: 'x', revision: 1,
			owner: { kind: 'thread', id: 'child-thread' }, scope,
		})).toBe(true);
		expect(keyMatchesChange(key, 'child-thread', {
			plan_id: 'x', revision: 1,
			owner: { kind: 'thread', id: 'node-1' }, scope,
		})).toBe(false);
	});

	it('an unresolved child never matches', () => {
		const key: OperatorKey = { kind: 'child', id: 'node-1' };
		expect(keyMatchesChange(key, null, {
			plan_id: 'x', revision: 1,
			owner: { kind: 'thread', id: 'node-1' }, scope,
		})).toBe(false);
	});
});
