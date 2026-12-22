import { createSubscriber } from 'svelte/reactivity';
import { releaseDiagramSnapshot } from '$lib/diagramSnapshot';
import type { ImageViewportPlace } from '$lib/artifactTabTypes';
import { remapOccurrence, type MapPos } from '$lib/docImageComments';
import type { DocumentImageRequest } from '$lib/docViewerImages';
import type { TextDocumentPlace } from '$lib/documentImagePlace';
import type { DocumentFreshness } from '$lib/docFreshness';
import type { DocOwnership } from '$lib/api/docOwnership';
import type { DecisionDraft } from '$lib/components/activity/activityItems';

/** What a document's header row shows besides its title: who owns it and how fresh it is. */
export type DocumentHeader = { freshness: DocumentFreshness | null; ownership: DocOwnership | null };

/** An image of a document shown larger over its tab, and the camera the user left it at. */
export type TabDocumentImage = DocumentImageRequest & { camera?: ImageViewportPlace; viewId: object };

export type TabViewState = {
	documentPlace?: TextDocumentPlace;
	/** The header row as the last load answered it: only a first-frame stand-in for the next return; the load replaces it. */
	documentHeader?: DocumentHeader;
	imagePlace?: ImageViewportPlace;
	/** The one record of which document image a tab shows: a tab switch keeps it, Back, collapse and close drop it. */
	documentImage?: TabDocumentImage;
	/** A decision tab's unsent choice or typed reply, until the answer lands or the tab closes. */
	decisionDraft?: DecisionDraft;
};

// Camera, place and an unsent answer are intentionally outside the serialized workspace: each is per tab instance and dies on close/reload.
const tabViewStates = new Map<string, TabViewState>();

// Places and cameras are read once, when their view mounts or its image loads. The open document image is drawn
// from this state directly, so opening, moving or dropping one is announced to the effects reading it.
const imageListeners = new Set<() => void>();
const trackDocumentImages = createSubscriber((update) => {
	imageListeners.add(update);
	return () => imageListeners.delete(update);
});
function announceDocumentImages() {
	for (const update of imageListeners) update();
}

function tabViewKey(threadId: string, instanceId: string): string {
	return `${threadId}\u0000${instanceId}`;
}

export function tabViewState(threadId: string, instanceId: string): TabViewState | null {
	return tabViewStates.get(tabViewKey(threadId, instanceId)) ?? null;
}

function setTabViewState(threadId: string, instanceId: string, change: (current: TabViewState) => TabViewState): void {
	const key = tabViewKey(threadId, instanceId);
	const previous = tabViewStates.get(key);
	const { documentImage, ...rest } = change(previous ?? {});
	const oldSrc = previous?.documentImage?.src;
	if (oldSrc !== documentImage?.src) releaseDiagramSnapshot(oldSrc);
	const next: TabViewState = documentImage ? { ...rest, documentImage } : rest;
	if (Object.keys(next).length) tabViewStates.set(key, next);
	else tabViewStates.delete(key);
}

export function recordTabDocumentPlace(threadId: string, instanceId: string, place: TextDocumentPlace): void {
	setTabViewState(threadId, instanceId, (current) => ({ ...current, documentPlace: { ...place } }));
}

export function recordTabDocumentHeader(threadId: string, instanceId: string, header: DocumentHeader): void {
	setTabViewState(threadId, instanceId, (current) => ({ ...current, documentHeader: { ...header } }));
}

export function recordTabImagePlace(threadId: string, instanceId: string, place: ImageViewportPlace): void {
	setTabViewState(threadId, instanceId, (current) => ({ ...current, imagePlace: { ...place } }));
}

/** The document image a tab shows. Read in an effect or derived, it follows the image opening, moving and closing. */
export function tabDocumentImage(threadId: string, instanceId: string): TabDocumentImage | null {
	trackDocumentImages();
	return tabViewState(threadId, instanceId)?.documentImage ?? null;
}

/** Shows an image of the tab's document over it, at Fit: only where it is and what it opens on are kept, never the comments. */
export function openTabDocumentImage(threadId: string, instanceId: string, request: DocumentImageRequest): void {
	const { src, alt, from, to, scrollTop, top, focus, readableScale, diagramElements, diagramSource } = request;
	setTabViewState(threadId, instanceId, (current) => ({ ...current, documentImage: { src, alt, from, to, scrollTop, top, focus, readableScale, diagramElements, diagramSource, viewId: {} } }));
	announceDocumentImages();
}

/** Replace a snapshot only while the same image view is still open. */
export function refreshTabDocumentImage(threadId: string, instanceId: string, opened: TabDocumentImage, snapshot: DocumentImageRequest): boolean {
	const current = tabViewState(threadId, instanceId)?.documentImage;
	if (!current || current.viewId !== opened.viewId) { releaseDiagramSnapshot(snapshot.src); return false; }
	setTabViewState(threadId, instanceId, (state) => ({ ...state, documentImage: { ...current, ...snapshot, from: current.from, to: current.to } }));
	announceDocumentImages();
	return true;
}

export function recordTabDocumentImageCamera(threadId: string, instanceId: string, camera: ImageViewportPlace): void {
	setTabViewState(threadId, instanceId, (current) => (
		current.documentImage ? { ...current, documentImage: { ...current.documentImage, camera: { ...camera } } } : current
	));
}

/** The tab's document changed under its image: the image keeps to its markdown, so its comments and Back stay with it. */
export function remapTabDocumentImage(threadId: string, instanceId: string, mapPos: MapPos): void {
	const image = tabViewState(threadId, instanceId)?.documentImage;
	if (!image) return;
	const moved = remapOccurrence(image, mapPos);
	if (moved === image) return;
	setTabViewState(threadId, instanceId, (current) => ({ ...current, documentImage: moved }));
	announceDocumentImages();
}

export function clearTabDocumentImage(threadId: string, instanceId: string): void {
	if (!tabViewState(threadId, instanceId)?.documentImage) return;
	setTabViewState(threadId, instanceId, (current) => ({ ...current, documentImage: undefined }));
	announceDocumentImages();
}

export function recordTabDecisionDraft(threadId: string, instanceId: string, decisionDraft: DecisionDraft | undefined): void {
	setTabViewState(threadId, instanceId, ({ decisionDraft: _, ...rest }) => (decisionDraft ? { ...rest, decisionDraft } : rest));
}

/** A closed tab takes its places, its open image and its unsent answer with it. */
export function clearTabViewState(threadId: string, instanceId: string): void {
	const image = tabViewState(threadId, instanceId)?.documentImage;
	const hadImage = !!image;
	releaseDiagramSnapshot(image?.src);
	tabViewStates.delete(tabViewKey(threadId, instanceId));
	if (hadImage) announceDocumentImages();
}
