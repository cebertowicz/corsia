import type { DocumentFreshness } from '$lib/docFreshness';
import type { DocOwnership } from '$lib/api/docOwnership';
import type { EmailDraftInfo } from '$lib/emailDraft';

export interface ArtifactRow {
	id: string;
	description: string | null;
	parent_thread_id: string;
	updated_at: string;
	[k: string]: unknown;
}

export interface DocContent {
	text: string;
	size: number;
	mtime: number;
	/** Opaque content revision — changes exactly when the bytes change. */
	revision: string;
	/** False when the doc API would refuse a write here (system bootstrap files). */
	writable: boolean;
	artifact: ArtifactRow | null;
	freshness: DocumentFreshness | null;
	ownership?: DocOwnership | null;
	/** The latest recorded version holds this file, so it has a History. */
	history?: boolean;
	/** CORSIA keeps this file's versions. With `history` false there may be none yet, or only earlier ones: the version list knows. */
	history_path?: string | null;
	/** On a live_open read: false with a reason when the document opens as a non-live file. */
	live?: boolean;
	live_unavailable?: string;
	/** Set when the file's draft record says it is an email draft: the record's id and the header as the server read it. */
	email_draft?: EmailDraftInfo | null;
}

/**
 * Why a document this reader may open has no file at the tab's path: deleted or moved outside CORSIA
 * (`missing`), or moved by CORSIA (`moved`). Null for one retired, not shared with them or unknown.
 */
export type DocGone = 'missing' | 'moved' | null;

export interface DocRevision {
	exists: boolean;
	/** Authoritative current path — differs when the document relocated. */
	path: string | null;
	revision: string | null;
	/** The image media type the backend serves this file as; null for anything else. */
	media_type?: string | null;
	size: number | null;
	writable: boolean;
	artifact_id: string | null;
	artifact: ArtifactRow | null;
	freshness: DocumentFreshness | null;
	gone?: DocGone;
}
