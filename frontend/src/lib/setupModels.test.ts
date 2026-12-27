import { describe, expect, it } from 'vitest';
import type { ModelSource } from './conductorSources';
import type { RunsOn } from './stores/modelTurn';

import {
	hasReadySetupModel,
	modelsStillOffered,
	readySetupEndpoint,
	setupModelWorks,
	type SetupModel,
} from './setupModels';

function model(overrides: Partial<SetupModel> = {}): SetupModel {
	return {
		id: 'model',
		name: 'Model',
		size: '',
		backend: 'harness',
		speed: '',
		litellm_model: 'provider/model',
		status: 'ready',
		...overrides,
	} as SetupModel;
}

function account(overrides: Partial<RunsOn> = {}): RunsOn {
	return {
		account_id: 'setup-account', selected: true, status: 'ready',
		status_reason: null, resets_at: null,
		usage: { state: 'allowed', usable: true, windows: [] },
		...overrides,
	};
}

describe('setup model readiness', () => {
	it('requires a ready selected account for Claude Code and Codex', () => {
		const sourceOnly = model({
			connection: 'claude-code',
			runs_on: [account({ selected: false })],
		});
		const selectedUnavailable = model({
			connection: 'codex',
			runs_on: [account({ status: 'unavailable', status_reason: 'usage_limited' })],
		});
		const selectedReady = model({
			connection: 'claude-code',
			runs_on: [account()],
		});

		expect(setupModelWorks(sourceOnly)).toBe(false);
		expect(setupModelWorks(selectedUnavailable)).toBe(false);
		expect(setupModelWorks(selectedReady)).toBe(true);
	});

	it('counts a ready subscription, local model or tested API provider', () => {
		const claude = model({ connection: 'claude-code', runs_on: [account()] });
		const local = model({ connection: 'omlx' });
		const api = model({ provider: 'anthropic' });

		expect(hasReadySetupModel([claude])).toBe(true);
		expect(hasReadySetupModel([local])).toBe(true);
		expect(hasReadySetupModel([api], [{ source: 'anthropic' }])).toBe(true);
	});

	it('requires a ready source and selectable model for the exact external server', () => {
		const external = model({ connection: 'external', provider: 'external', litellm_model: 'external@server-10/model' });
		const source = { source: 'external:server-10', name: 'My server', state: 'ready' as const };
		expect(readySetupEndpoint([source], [external])).toEqual(source);
		expect(readySetupEndpoint([{ ...source, source: 'external:server-1' }], [external])).toBeUndefined();
		expect(readySetupEndpoint([source], [{ ...external, status: 'unavailable' }])).toBeUndefined();
		expect(readySetupEndpoint([{ ...source, state: 'unverified' }], [external])).toBeUndefined();
	});

	it('does not count an untested API provider or a subscription without a ready account', () => {
		const api = model({ provider: 'anthropic' });
		const claude = model({ connection: 'claude-code', runs_on: [account({ selected: false })] });

		expect(hasReadySetupModel([api])).toBe(false);
		expect(hasReadySetupModel([claude])).toBe(false);
		expect(hasReadySetupModel([])).toBe(false);
	});
});

describe('models still offered when only the sources could be read', () => {
	const source = (id: string, state: ModelSource['state']) => ({ source: id, name: id, state }) as ModelSource;
	const claude = model({ id: 'claude', connection: 'claude-code' });
	const key = model({ id: 'key', connection: 'openai' });
	const server = model({ id: 'server', connection: 'external', litellm_model: 'external@box/llama' });

	it('drops a model whose own source stopped being ready, and keeps the others', () => {
		expect(modelsStillOffered([claude, key, server], [source('claude-code', 'needs_auth'), source('external:box', 'ready')])).toEqual([key, server]);
		expect(modelsStillOffered([claude, key, server], [source('claude-code', 'ready'), source('external:box', 'unverified')])).toEqual([claude, key]);
	});

	it('does not take another server for a model’s own', () => {
		expect(modelsStillOffered([server], [source('external:bo', 'unverified')])).toEqual([server]);
	});
});
