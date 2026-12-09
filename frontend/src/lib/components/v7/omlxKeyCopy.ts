/** The one wording of the API key field for oMLX on another computer: the add form and the gear both read it. */
export const OMLX_KEY_LABEL = 'API key';
export const OMLX_KEY_HINT = 'Stored on this computer only. Never shown again.';
export const OMLX_KEY_PLACEHOLDER = '(leave empty when oMLX needs no key)';
export const OMLX_KEY_SAVED_PLACEHOLDER = '••••••••  (saved; replace)';

/** The row's line when the server's last status read was refused for its key. */
export const OMLX_KEY_ROW_LINE = {
	needed: { text: 'oMLX needs an API key.', action: 'Add key' },
	refused: { text: 'Couldn’t sign in with the saved API key.', action: 'Replace key' },
} as const;
