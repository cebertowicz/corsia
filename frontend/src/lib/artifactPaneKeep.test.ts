/**
 * artifactPaneKeep.test.ts
 *
 * Keep's save path: one route call then a pane re-read either way, and no message
 * of its own: the approved design gives Keep no error state, and the row's own
 * leave date is the feedback. A failed save is logged, never swallowed.
 */

import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setArtifactKept } from '$lib/api/artifactKeep';
import { toasts } from '$lib/stores/toast';
import { keepArtifact } from './artifactPaneKeep';

vi.mock('$lib/api/artifactKeep', () => ({
	setArtifactKept: vi.fn(),
}));

function clearToasts() {
	for (const toast of get(toasts)) toasts.dismiss(toast.id);
}

beforeEach(() => {
	clearToasts();
	vi.mocked(setArtifactKept).mockReset().mockResolvedValue({} as never);
});

afterEach(clearToasts);

describe('keepArtifact', () => {
	it('keeps through the API and reloads the pane', async () => {
		const reload = vi.fn().mockResolvedValue(undefined);

		await keepArtifact('artifact-1', 'thread-1', reload);

		expect(setArtifactKept).toHaveBeenCalledWith('artifact-1', 'thread-1');
		expect(reload).toHaveBeenCalledTimes(1);
	});

	it('says nothing on success — the row losing its leave date is the confirmation', async () => {
		await keepArtifact('artifact-1', 'thread-1', vi.fn());

		expect(get(toasts)).toHaveLength(0);
	});

	it('logs a failed save and still re-reads, so the row shows the server answer', async () => {
		const failure = new Error('keep failed');
		vi.mocked(setArtifactKept).mockRejectedValueOnce(failure);
		const logged = vi.spyOn(console, 'error').mockImplementation(() => {});
		const reload = vi.fn();

		await keepArtifact('artifact-1', 'thread-1', reload);

		expect(get(toasts)).toHaveLength(0);
		expect(logged).toHaveBeenCalledWith('Keep failed', failure);
		expect(reload).toHaveBeenCalledTimes(1);
		logged.mockRestore();
	});
});
