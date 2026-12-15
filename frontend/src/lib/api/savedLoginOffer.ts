import { apiFetch } from './request';
import type { CredentialSelection, ScopeOptions } from './credentialScope';

/** What the server holds for a sign-in the person just made in this pane. It never carries a password. */
export interface SaveOffer {
	site: string;
	domain: string;
	username: string;
	update: boolean;
	/** The offer's opaque id. Save posts it back, so the server stores exactly the offer the person was shown. */
	offer_id: string;
}

const post = (path: string, body: object) => apiFetch(`/api/saved-logins/offer/${path}`, {
	method: 'POST',
	headers: { 'Content-Type': 'application/json' },
	body: JSON.stringify(body),
});

export interface OfferOptions {
	agent: { id: string; title: string; project_id: string | null; active: boolean } | null;
	selection: CredentialSelection;
	options: ScopeOptions;
}

export async function loadOfferOptions(threadId: string): Promise<OfferOptions> {
	const response = await apiFetch(`/api/saved-logins/offer/options?thread_id=${encodeURIComponent(threadId)}`);
	if (!response.ok) throw new Error('Couldn’t load this choice. Try again.');
	return await response.json() as OfferOptions;
}

export async function neverOffer(threadId: string, site: string): Promise<'saved' | 'rejected' | 'no-answer'> {
	try {
		const response = await apiFetch('/api/saved-logins/offer/never', {
			method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ thread_id: threadId, site }),
		});
		return response.ok ? 'saved' : 'rejected';
	} catch { return 'no-answer'; }
}

/**
 * The pending offer for this thread, or null when there is none. The offer is optional, so a failed
 * read shows the person nothing; it is reported to the console like the app's other background reads.
 */
export async function fetchSaveOffer(threadId: string): Promise<SaveOffer | null> {
	try {
		const response = await apiFetch(`/api/saved-logins/offer?thread_id=${encodeURIComponent(threadId)}`);
		if (!response.ok) {
			console.error('[saved login offer] read rejected', threadId, response.status);
			return null;
		}
		const offer = ((await response.json()) as { offer?: Partial<SaveOffer> | null }).offer;
		if (!offer) return null;
		if (typeof offer.domain !== 'string' || typeof offer.username !== 'string' || typeof offer.offer_id !== 'string') {
			console.error('[saved login offer] malformed response', threadId);
			return null;
		}
		return { site: String(offer.site ?? ''), domain: offer.domain, username: offer.username, update: offer.update === true, offer_id: offer.offer_id };
	} catch (error) {
		console.error('[saved login offer] read failed', threadId, error);
		return null;
	}
}

/**
 * Saved, or refused. Only a 404 or a 409 carries the server's own sentence in the body's `detail`, which is what the
 * person reads. Any other failure (400, 401, 403, 422, a 5xx, a network one)
 * has no message here, since its text is written for agents or the session, not for the pane, and the pane says its
 * own line. Every failure is also reported to the console. The failure's `status` is the response's status, or 0 when
 * the request never got an answer, so the caller can tell a replaced offer from the other refusals.
 */
export type SaveResult = { saved: true; place: CredentialSelection | null } | { saved: false; message: string | null; status: number };

export async function saveOffer(threadId: string, offerId: string, selection?: CredentialSelection): Promise<SaveResult> {
	try {
		const response = await post('save', { thread_id: threadId, offer_id: offerId, ...(selection === undefined ? {} : { selection }) });
		if (response.ok) return { saved: true, place: ((await response.json()) as { place: CredentialSelection | null }).place };
		console.error('[saved login offer] save rejected', threadId, response.status);
		if (response.status !== 404 && response.status !== 409) return { saved: false, message: null, status: response.status };
		return { saved: false, message: await serverText(response), status: response.status };
	} catch (error) {
		console.error('[saved login offer] save failed', threadId, error);
		return { saved: false, message: null, status: 0 };
	}
}

async function serverText(response: Response): Promise<string | null> {
	try {
		const { detail } = (await response.json()) as { detail?: unknown };
		return typeof detail === 'string' && detail.trim() ? detail : null;
	} catch {
		return null;
	}
}

/** The person said Not now, so the dock closes whatever the server answers; a failure is reported, not shown. */
export async function declineOffer(threadId: string): Promise<void> {
	try {
		const response = await post('not-now', { thread_id: threadId });
		if (!response.ok) console.error('[saved login offer] not-now rejected', threadId, response.status);
	} catch (error) {
		console.error('[saved login offer] not-now failed', threadId, error);
	}
}
