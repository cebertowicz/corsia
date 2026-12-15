/** The one wording of the API key field for oMLX on another computer: the add form and the gear both read it. */
export const OMLX_KEY_LABEL = 'API key';
export const OMLX_KEY_HINT = 'Kept by CORSIA on this computer. Never shown again.';
export const OMLX_KEY_PLACEHOLDER = '(leave empty when oMLX needs no key)';
export const OMLX_KEY_SAVED_PLACEHOLDER = 'Saved. Type to replace.';

/** The row's line when the server's last status read was refused for its key. */
export const OMLX_KEY_ROW_LINE = {
	needed: { text: 'oMLX needs an API key.', action: 'Add key' },
	refused: { text: 'Couldn’t sign in with the saved API key.', action: 'Replace key' },
} as const;

/** Deleting the saved key: the button, and the confirmation that names the server and what follows. */
export const OMLX_KEY_DELETE = {
	action: 'Delete key',
	title: (server: string) => `Delete the saved API key for ${server}?`,
	description: 'CORSIA deletes the key it keeps on this computer. If that oMLX needs a key, its models stay out of the picker until you add one again.',
	done: 'API key deleted.',
	saved: 'API key saved.',
} as const;
