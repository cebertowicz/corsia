import { apiFetch } from '$lib/api/request';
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

/** Splits a long name so its start can shorten in the middle and the last `keep` characters always stay. */
export function splitEnd(text: string, keep = 14): { head: string; tail: string } {
	return text.length <= keep + 4 ? { head: text, tail: '' } : { head: text.slice(0, text.length - keep), tail: text.slice(text.length - keep) };
}

/** Splits a username so an address keeps its domain (the last 24 characters at most). */
export function splitUsername(username: string): { head: string; tail: string } {
	const at = username.lastIndexOf('@');
	if (at <= 0) return splitEnd(username, 8);
	const tail = username.length - at > 24 ? username.slice(-24) : username.slice(at);
	return { head: username.slice(0, username.length - tail.length), tail };
}
