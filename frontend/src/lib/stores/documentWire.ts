import type { FailureObservation } from './documentFailures';
import type { EmailDraftInfo } from '$lib/emailDraft';
import { sha256HexWithoutSubtle } from '$lib/sha256Software';

export interface HeldDocument {
	corsia_text: string;
	file_text: string;
	candidate_text: string;
	choice_pending: boolean;
}

/**
 * The capture's selection, its text, and the browser's state. The server tracks it under the comment's id when that
 * state is the live one or a recent one, and the selection, mapped to now, still holds exactly that text.
 */
export interface PositionReservation {
	client_id: string;
	from_off: number;
	to_off: number;
	vector: string;
	digest: string;
	text_length_utf16: number;
	quote: string;
}

export interface DocumentFrame extends FailureObservation {
	type: string;
	live?: boolean;
	live_unavailable?: string;
	writable?: boolean;
	artifact_id?: string;
	store_id?: string;
	request_id?: string;
	update?: string;
	author?: { thread_id: string; name: string; call_id?: string };
	vector?: string;
	digest?: string;
	message_ids?: string[];
	server_saved?: boolean;
	held?: HeldDocument | null;
	pending?: boolean;
	/** The open live document's file, once a write of it recorded a version. */
	version_path?: string | null;
	blocking?: boolean | FailureObservation[];
	failure_clears?: FailureObservation[];
	kind?: string;
	code?: string;
	title?: string;
	message?: string;
	seq?: number;
	reserved?: boolean;
	ranges?: { id: string; from_off: number; to_off: number }[];
	states?: { id: string; orphaned: boolean; text_changed: boolean }[];
	/** On an email draft's open, receipt and update frames: the header as the server read it from the live text. */
	email_draft?: EmailDraftInfo;
}

/** A comment's own id, minted at capture so the live range and the posted comment share it. */
export function newClientId(): string {
	if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID();
	return `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function encodeUpdate(bytes: Uint8Array): string {
	const chunks: string[] = [];
	for (let i = 0; i < bytes.length; i += 16384) chunks.push(String.fromCharCode(...bytes.subarray(i, i + 16384)));
	return btoa(chunks.join(''));
}

export function decodeUpdate(value: string): Uint8Array {
	return Uint8Array.from(atob(value), c => c.charCodeAt(0));
}

/** The server's wire digest: the first 16 lowercase hex characters of SHA-256 over UTF-8. */
export async function textDigest(text: string): Promise<string> {
	return (await textSha256(text)).slice(0, 16);
}

const toHex = (digest: ArrayBuffer): string =>
	Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');

/** Lowercase hex SHA-256 over UTF-8: the hash the server compares a document's text by.
 *
 * WebCrypto is only offered in a secure context, so CORSIA reached over plain HTTP on a
 * LAN address has no `crypto.subtle` at all; the software path is the same function over
 * the same bytes. A digest WebCrypto itself refuses is left to the caller rather than
 * silently recomputed. */
export async function textSha256(text: string): Promise<string> {
	const bytes = new TextEncoder().encode(text);
	const subtle = globalThis.crypto?.subtle;
	if (!subtle) return sha256HexWithoutSubtle(bytes);
	return toHex(await subtle.digest('SHA-256', bytes));
}
