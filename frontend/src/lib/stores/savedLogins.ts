import { apiFetch } from '$lib/api/request';
import { SAVE_OFFER_TEXT } from '$lib/browserSaveOfferText';
import { write } from '$lib/stores/keys';

/** A saved website login as `GET /api/saved-logins` lists it. The API never returns the password. */
export interface SavedLogin {
	id: string;
	site: string;
	username: string;
	/** `ok`, or `out_of_date` once a fill with it failed. */
	status: string;
	last_used_at: string | null;
}

/** Thrown when the list could not be read; the group shows its own fixed line. */
export class SavedLoginsLoadError extends Error {}

export async function listSavedLogins(): Promise<SavedLogin[]> {
	const res = await apiFetch('/api/saved-logins');
	if (!res.ok) throw new SavedLoginsLoadError('saved logins');
	const body = await res.json();
	return (body.logins ?? []) as SavedLogin[];
}

export async function listNeverSites(): Promise<string[]> {
	const response = await apiFetch('/api/saved-logins/never-sites');
	if (!response.ok) throw new SavedLoginsLoadError('never sites');
	const body = await response.json() as { sites?: unknown };
	if (!Array.isArray(body.sites) || !body.sites.every((site) => typeof site === 'string')) throw new SavedLoginsLoadError('never sites');
	return body.sites;
}

export class NeverSiteServerError extends Error {}

export async function removeNeverSite(site: string): Promise<void> {
	const response = await apiFetch('/api/saved-logins/never-sites', {
		method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ site }),
	});
	if (!response.ok) throw new NeverSiteServerError(SAVE_OFFER_TEXT.neverRemoveFailed);
}

/** Removal is the person's alone and needs the CORSIA password, as a key's does. Throws `KeyWriteError`. */
export function removeSavedLogin(id: string, password: string): Promise<void> {
	return write(`/api/saved-logins/${encodeURIComponent(id)}`, 'DELETE', { password });
}

/** The site as the person reads it: the host, without `https://`. */
export function siteHost(site: string): string {
	return site.replace(/^https?:\/\//i, '').replace(/\/$/, '');
}

/** "Used 2 hours ago", or "Not used yet". */
export function usedAgo(iso: string | null, now = Date.now()): string {
	if (!iso) return 'Not used yet';
	const minutes = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60_000));
	if (minutes < 1) return 'Used just now';
	if (minutes < 60) return `Used ${minutes} ${minutes === 1 ? 'minute' : 'minutes'} ago`;
	const hours = Math.floor(minutes / 60);
	if (hours < 24) return `Used ${hours} ${hours === 1 ? 'hour' : 'hours'} ago`;
	const days = Math.floor(hours / 24);
	return `Used ${days} ${days === 1 ? 'day' : 'days'} ago`;
}

// The approved middle-shortened phone-width list retains the last 14 characters (re-approved 2026-12-01).
const KEPT_NAME_END = 14;

/** Splits a name so its start can shorten in the middle and the retained end stays. */
export function splitEnd(text: string): { head: string; tail: string } {
	return text.length <= KEPT_NAME_END ? { head: text, tail: '' } : { head: text.slice(0, -KEPT_NAME_END), tail: text.slice(-KEPT_NAME_END) };
}

/** The approved address design retains its domain. */
export function splitUsername(username: string): { head: string; tail: string } {
	const at = username.lastIndexOf('@');
	if (at <= 0) return splitEnd(username);
	return { head: username.slice(0, at), tail: username.slice(at) };
}
