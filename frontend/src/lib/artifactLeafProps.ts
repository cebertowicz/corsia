import type { Snippet } from 'svelte';
import type { ArtifactTab } from '$lib/artifactTabTypes';
import type { OpenLightbox } from '$lib/lightbox';

/** The tabs a host lists in place of its leaf's own chat's, when they come from more than one chat (Activity). */
export interface ArtifactLeafStrip {
	readonly tabs: ArtifactTab[];
	onSelect: (instanceId: string) => void;
	/** `onHeld` runs when the tab stays because its text couldn't be saved. */
	onClose: (instanceId: string, onHeld?: () => void) => void;
}

/** What a host passes to `ArtifactLeaf.svelte`, the pane that shows a workspace's open documents. */
export interface ArtifactLeafProps {
	/** The chat whose tabs this leaf shows. */
	threadId: string | null;
	/** A host's own list of tabs, with what picking and closing one does. */
	strip?: ArtifactLeafStrip;
	/** A host's status line below the tab strip. */
	notice?: Snippet;
	/** A host's bar below the pane's body (Activity's task bar under its browser). It takes its own height; the body keeps the rest. */
	bottom?: Snippet;
	/** Keep a reply landing visible below the host's notice when the comments list opens. */
	protectReplyLanding?: boolean;
	/** False where the leaf is the whole pane, with no chat to collapse back to. */
	collapsible?: boolean;
	mode: 'rail' | 'expanded' | 'compact';
	/** Compact only: Escape hands the canvas back to chat. */
	escapeCloses?: boolean;
	onEscapeClose?: () => void;
	onOpenLightbox?: OpenLightbox;
}
