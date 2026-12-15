import type { SaveOffer } from '$lib/api/savedLoginOffer';

const question = (offer: SaveOffer, domain: string) => offer.update ? `Update the saved ${domain} login with this password?` : `Save the ${domain} login for agents?`;

/** Every string of the save-login offer the pane itself words; a refusal's sentence comes from the server. */
export const SAVE_OFFER_TEXT = {
	save: 'Save',
	update: 'Update',
	notNow: 'Not now',
	close: 'Close',
	saved: 'Saved',
	updated: 'Updated',
	error: 'Couldn’t save the login. Try again.',
	/** The offer's third action: stop asking about this site for this person, on every chat and every agent. */
	never: 'Never for this site',
	/** The confirmation when the saved login ends up with no place named: it says what happens instead. */
	askEachTime: 'Saved. Agents ask you for approval to fill each time.',
	/** Removing a site from the Never list failed. SettingsLogins and the logins store say the same sentence. */
	neverRemoveFailed: 'Nothing changed. Try again.',
	/** The offer's own Never failed, so the dock stays and the choice can be made again; it is not the undo above. */
	neverSaveFailed: 'Nothing changed. Try again.',
	neverNoAnswer: 'CORSIA didn’t answer. Try again.',
	question,
	/** What the screen reader hears as the dock appears: the question with the site, then the username, as the screen shows them. */
	announce: (offer: SaveOffer) => `${question(offer, offer.domain)} ${offer.username}`,
} as const;

/** The username is cut in the middle, keeping both ends, only when the pane measures that it would not fit. The domain is never cut. */
export function shortenMiddle(text: string, max: number): string {
	if (text.length <= max) return text;
	const keep = max - 1;
	const head = Math.ceil(keep / 2);
	return `${text.slice(0, head)}…${text.slice(text.length - (keep - head))}`;
}
