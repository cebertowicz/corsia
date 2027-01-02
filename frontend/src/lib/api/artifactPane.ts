/**
 * The artifact pane DTO contract: `GET /api/threads/{id}/artifacts`.
 *
 * Split out of `docs.ts` so that module stays inside its code-health budget.
 * The pane's HTTP calls stay in `docs.ts` alongside the register/hide/reconcile
 * surface they share request helpers with; this module is the shape those calls
 * and the pane components agree on. Mirrors `backend/registry/view.py`.
 */

export type ArtifactCapability = 'leaf-package' | 'external-link' | 'download' | 'unsupported';

export interface ArtifactAction {
	capability: ArtifactCapability;
	disabled: boolean;
	disabled_reason: string | null;
}
export interface ArtifactPresentation {
	label: string;
	icon: string;
	capability: ArtifactCapability;
}
export interface ArtifactNode {
	kind: 'artifact';
	id: string;
	integration: string;
	type: string;
	external_id: string;
	title: string | null;
	name: string;
	path: string | null;
	retention: 'ephemeral' | 'durable';
	surfacing: 'visible' | 'quiet';
	/** Owner-pinned: kept in the pane after the originating plan task settles. */
	pinned: boolean;
	/** False for a subscriber-only row: pinning is an owner-registration override. */
	pin_eligible: boolean;
	/** Shared document, user-commented document or open pull request: never task-retired, pin affects order only. */
	retirement_exempt: boolean;
	state: string;
	updated_at: string | null;
	/** Keep mark; null when the answer could not be read without walking a folder. */
	kept: boolean | null;
	/** The day cleanup takes this file, or null while it is kept and not lapsing. */
	leave_date: string | null;
	description: string | null;
	/** A non-user reply needs the user's attention when the document opens. */
	reply_waiting?: boolean;
	metadata: Record<string, unknown>;
	presentation: ArtifactPresentation;
	action: ArtifactAction;
}
/** A row cleanup removed from this pane within the last 30 days: no artifact identity left. */
export interface RemovedNode {
	kind: 'removed';
	/** Path plus the moment it left: the same path can be written and removed twice. */
	id: string;
	name: string;
	path: string;
	is_folder: boolean;
	/** The row shows only the day, in the disabled row style, with "Deleted" in its name. */
	removed_at: string;
}
/** What a list row or a group child can be. */
export type PaneRow = ArtifactNode | RemovedNode;
/** Derived presentation group (e.g. a live Git worktree) — never a stored artifact. */
export interface WorktreeGroupNode {
	kind: 'worktree-group';
	key: string;
	label: string;
	branch: string;
	file_count: number;
	/** True when any child is in ``needs_attention``. */
	attention: boolean;
	children: PaneRow[];
}
export type PaneNode = ArtifactNode | WorktreeGroupNode;
export interface NeedsAttentionItem {
	kind: 'repair-failure';
	artifact_id: string;
	reason: string;
	retryable: boolean;
}
export interface PaneData {
	nodes: PaneNode[];
	needs_attention: NeedsAttentionItem[];
}
