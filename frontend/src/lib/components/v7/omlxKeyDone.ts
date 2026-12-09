import { tick } from 'svelte';
import { loadHostGroups } from '$lib/stores/providersV7';
import { toasts } from '$lib/stores/toast';
import { OMLX_KEY_DELETE } from './omlxKeyCopy';

/**
 * After an oMLX server's key was saved or removed: the row behind says what changed (its key line goes, or comes back), so, as when
 * macOS signs an account in, the sheet closes and a passing notice confirms. Focus goes back to where the person was.
 */
export async function finishOmlxKeyChange(serverId: string, saved: boolean, opener: HTMLElement | null, onClose: () => void): Promise<void> {
	await loadHostGroups();
	toasts.show(saved ? OMLX_KEY_DELETE.saved : OMLX_KEY_DELETE.done, 'success');
	const openerGone = !opener?.isConnected;
	onClose();
	// The row's action that opened this (Add key, Replace key) goes with its line: focus goes to that server's gear instead of the page body.
	if (openerGone) {
		await tick();
		document.querySelector<HTMLElement>(`[data-server-card="${CSS.escape(serverId)}"] button[aria-label="Settings"]`)?.focus();
	}
}
