import { plainErrorText } from '$lib/plainError';
import { resizeTextInputToContent } from '$lib/textInputResize';
import { apiFetch } from '$lib/api/request';

/** Which composer sheet is open above the input bar; null when none is. */
export type SheetView = 'attachments' | 'model' | 'thinking' | 'context' | null;

export interface Attachment {
	file_id: string;
	filename: string;
	mime_type: string;
	url: string;
	is_image: boolean;
	preview_url?: string;
}

/** Upload ceilings owned by the server; never hardcoded in the client. */
export interface UploadLimits {
	max_bytes: number;
	max_image_bytes: number;
	max_video_bytes: number;
}

let uploadLimits: UploadLimits | null = null;

/**
 * Fetch and cache the server's upload ceilings for this session.
 * The session rides in the Authorization header: the Devices listener refuses an unsigned `/api` read.
 */
export async function loadUploadLimits(): Promise<UploadLimits | null> {
	if (uploadLimits) return uploadLimits;
	try {
		const res = await apiFetch('/api/upload/limits');
		if (!res.ok) return null;
		uploadLimits = (await res.json()) as UploadLimits;
	} catch {
		return null;
	}
	return uploadLimits;
}

/** Drop the cached ceilings so the next upload re-reads them from the server. */
export function resetUploadLimits() {
	uploadLimits = null;
}

function limitFor(file: File): { bytes: number; label: string } | null {
	if (!uploadLimits) return null;
	const bytes = file.type.startsWith('image/')
		? uploadLimits.max_image_bytes
		: file.type.startsWith('video/')
			? uploadLimits.max_video_bytes
			: uploadLimits.max_bytes;
	return { bytes, label: `${Math.round(bytes / (1024 * 1024))}MB` };
}

export async function uploadInputFile(
	file: File,
	threadId: string,
): Promise<{ attachment: Attachment | null; error: string }> {
	await loadUploadLimits();
	const limit = limitFor(file);
	if (limit && file.size > limit.bytes) {
		return { attachment: null, error: `${file.name} is too large (max ${limit.label})` };
	}
	const form = new FormData();
	form.append('file', file);
	try {
		const res = await apiFetch(
			`/api/upload?thread_id=${encodeURIComponent(threadId)}`,
			{
				sessionInAddress: true,
				method: 'POST',
				body: form,
			},
		);
		if (!res.ok) {
			const err = await res.json().catch(() => null);
			if (err?.detail !== undefined) console.error('[upload] rejected', err.detail);
			return {
				attachment: null,
				error: plainErrorText(err?.detail, 'Couldn’t upload this file. Try again.'),
			};
		}
		const data = await res.json();
		const attachment: Attachment = {
			file_id: data.file_id,
			filename: data.filename,
			mime_type: data.mime_type,
			url: data.url,
			is_image: data.is_image,
		};
		if (data.is_image) attachment.preview_url = URL.createObjectURL(file);
		return { attachment, error: '' };
	} catch {
		return { attachment: null, error: 'Upload failed' };
	}
}

export async function uploadThreadAttachment(
	file: File,
	getThreadId: () => string | null,
	ensureThread: () => Promise<void>,
): Promise<{ attachment: Attachment | null; error: string }> {
	let threadId = getThreadId();
	if (!threadId) {
		await ensureThread();
		threadId = getThreadId();
	}
	if (!threadId) {
		return {
			attachment: null,
			error: 'Couldn’t create a conversation for this attachment',
		};
	}
	return uploadInputFile(file, threadId);
}

export function insertTextAtCaret(inputEl: HTMLDivElement | undefined, text: string) {
	const sel = window.getSelection();
	if (!sel || sel.rangeCount === 0) {
		inputEl?.append(text);
		return;
	}
	const range = sel.getRangeAt(0);
	range.deleteContents();
	const node = document.createTextNode(text);
	range.insertNode(node);
	range.setStartAfter(node);
	sel.removeAllRanges();
	sel.addRange(range);
}

/**
 * Deleting everything makes a browser leave one line break, as a <br> or a newline, so the box is not `:empty` (#4890).
 * Marks the box while that is all it holds, however its content changed. The break itself stays: undo needs it.
 */
export function markLeftoverBreak(el: HTMLElement) {
	const mark = () => {
		const held = el.textContent + '\n'.repeat(el.querySelectorAll('br').length);
		el.toggleAttribute('data-leftover-break', held === '\n');
	};
	const observer = new MutationObserver(mark);
	observer.observe(el, { childList: true, characterData: true, subtree: true });
	mark();
	return { destroy: () => observer.disconnect() };
}

export function placeCaretAtEnd(el: HTMLElement) {
	el.focus();
	const range = document.createRange();
	range.selectNodeContents(el);
	range.collapse(false);
	const sel = window.getSelection();
	sel?.removeAllRanges();
	sel?.addRange(range);
}

/**
 * Publish the composer's height as `--input-bar-height` on its own container,
 * so only that composer's surrounding layout reads it — two mounted composers
 * (the chat and a subagent leaf, #1949) never overwrite each other.
 */
export function updateInputBarHeight(inputAreaEl: HTMLElement | undefined) {
	inputAreaEl?.parentElement?.style.setProperty('--input-bar-height', `${inputAreaEl.offsetHeight}px`);
}

/**
 * Publish the height the next layout gives the composer. What comes and goes inside one frame (sent text, a queued row)
 * leaves a watching observer nothing to report; a new observer always reports once.
 */
export function publishSettledHeight(inputAreaEl: HTMLElement | undefined) {
	if (!inputAreaEl || typeof ResizeObserver === 'undefined') return updateInputBarHeight(inputAreaEl);
	const once = new ResizeObserver(() => {
		once.disconnect();
		updateInputBarHeight(inputAreaEl);
	});
	once.observe(inputAreaEl);
}

/**
 * Grow the composer and publish its height; never touch the transcript.
 *
 * The reserved band under the transcript is `--input-bar-height`, and the
 * transcript re-pins its own live edge when that band changes height.
 */
export function resizeInputBar(
    el: HTMLElement,
    inputAreaEl: HTMLElement | undefined,
    setMultiLine: (value: boolean) => void,
) {
    const newHeight = resizeTextInputToContent(el, 150);
    setMultiLine(newHeight > 40);
    updateInputBarHeight(inputAreaEl);
}

export function watchInputBarHeight(
	getInputAreaEl: () => HTMLElement | undefined,
	schedule: (fn: () => void) => void,
) {
	const update = () => updateInputBarHeight(getInputAreaEl());
	schedule(update);
	window.addEventListener('resize', update);
	window.visualViewport?.addEventListener('resize', update);
	let ro: ResizeObserver | null = null;
	const updateUnlessSliding = () => {
		if (document.documentElement.dataset.drawerAnimating !== '1') update();
	};
	const attachObserver = () => {
		const el = getInputAreaEl();
		if (typeof ResizeObserver === 'undefined' || !el) return;
		ro?.disconnect();
		ro = new ResizeObserver(updateUnlessSliding);
		ro.observe(el);
	};
	attachObserver();
	schedule(attachObserver);
	// A height that changed during a drawer slide is published when the slide ends: nothing else would, since the
	// observer reports each size only once.
	const slideEnd = new MutationObserver(updateUnlessSliding);
	slideEnd.observe(document.documentElement, { attributes: true, attributeFilter: ['data-drawer-animating'] });
	return () => {
		slideEnd.disconnect();
		window.removeEventListener('resize', update);
		window.visualViewport?.removeEventListener('resize', update);
		ro?.disconnect();
	};
}
