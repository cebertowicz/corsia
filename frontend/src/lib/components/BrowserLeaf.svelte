<script lang="ts">
	import { browser } from '$app/environment';
	import { openBrowserUrl } from '$lib/api/browser';
	import { token } from '$lib/stores/auth';
	import { theme } from '$lib/stores/theme';
	import { drawFrame, FrameScrollShift } from '$lib/browserPane';
	import { pageBoxOnScreen, paneCoordinates, panePlacement } from '$lib/browserPaneGeometry';
	import { PaneAppearance } from '$lib/browserPaneAppearance';
	import { agentColor } from '$lib/docPresence';
	import { BrowserPaneInput, isPersonText, keyMessage, wheelPixels } from '$lib/browserPaneInput';
	import { BrowserPaneTouch } from '$lib/browserPaneTouch';
	import './BrowserPaneLift.css';
	import { BrowserPaneStats } from '$lib/browserPaneStats';
	import { BrowserPaneFrames } from '$lib/browserPaneFrames';
	import { BrowserPaneReturn } from '$lib/browserPaneReturn';
	import { BrowserPaneClipboard, clipboardKey, clipboardReply, isPasteKey } from '$lib/browserPaneClipboard';
	import { BrowserPaneErrors } from '$lib/browserPaneErrors.svelte';
	import { browserTabLabel } from '$lib/browserAddress';
	import { BrowserAgentPresence, markerPlace, type MarkerPlace } from '$lib/browserAgentPresence.svelte';
	import { setBrowserPaneLabel } from '$lib/stores/artifactWorkspace';
	import Avatar from '$lib/components/ui/Avatar.svelte';
	import BrowserToolbar from '$lib/components/BrowserToolbar.svelte';
	import BrowserPageStatus, { type StreamEnd } from '$lib/components/BrowserPageStatus.svelte';
	import BrowserSaveOffer from '$lib/components/BrowserSaveOffer.svelte';
	import BrowserPasswordNotice from '$lib/components/BrowserPasswordNotice.svelte';
	import BrowserFileChooser, { ChooserAsker, type FileChooser } from '$lib/components/BrowserFileChooser.svelte';
	import { threads } from '$lib/stores/threads';
	import { on } from '$lib/ws/events';
	import { get } from 'svelte/store';
	import { untrack } from 'svelte';

	let { threadId }: { threadId: string } = $props();
	let canvas: HTMLCanvasElement;
	// An editable key target lets the platform paste run natively; after a finger or pen press the canvas keeps focus, so no on-screen keyboard opens.
	let keyTarget: HTMLTextAreaElement;
	let touchFocus = false;
	let socket: WebSocket | null = null;
	let passwordPage = $state(false);
	let keyboardOpen = $state(false);
	let fieldFocused = $state(false);
	let status = $state('');
	const paneErrors = new BrowserPaneErrors();
	let ended = $state<StreamEnd>(false);
	let streaming = $state(false);
	const streamEnded = $derived(ended === 'ended');
	let announcement = $state('');
	const agent = new BrowserAgentPresence();
	// Kept after the mark clears, so the marker fades out where it was.
	let marker = $state<MarkerPlace | null>(null);
	// A refused agent is not in a password page, so its marks go however recently it acted.
	const agentPresent = $derived(agent.active && !passwordPage);
	const pageStatus = $derived(streaming ? paneErrors.current || status : status);
	// One notice at the bottom edge: a stream or paste status (with Reconnect, Retry or Undo) comes first (#3579).
	const passwordNotice = $derived(passwordPage && streaming && !pageStatus);
	const markerShown = $derived(agentPresent && agent.mark !== null);
	const agentName = $derived($threads.find((thread) => thread.id === threadId)?.title?.trim() || 'Agent');
	const presence = $derived([{ id: threadId, name: agentName, color: agentColor(threadId), detail: 'In this page' }]);
	let url = $state('');
	// The page's registrable domain, named by the backend from the Public Suffix List.
	let domain = $state<string | null>(null);
	let width = $state(0);
	let height = $state(0);
	let image = $state<HTMLImageElement | null>(null);
	let opening = false;
	let saveOffer: BrowserSaveOffer | undefined;
	let chooser = $state<FileChooser | null>(null), asker = new ChooserAsker();
	let fitTimer: ReturnType<typeof setTimeout> | undefined;
	let activePointer: number | null = null;
	let clipboard: BrowserPaneClipboard<ClipboardItem> | null = null;
	const appearance = new PaneAppearance(() => canvas, () => socket, () => get(theme));
	const frameScroll = new FrameScrollShift(() => redraw());
	const stats = new BrowserPaneStats(() => socket?.bufferedAmount ?? 0);
	const frames = new BrowserPaneFrames(stats, (next, frameWidth, frameHeight, metadata) => touchInput.frame(() => {
		frameScroll.replace(metadata);
		width = frameWidth;
		height = frameHeight;
		image = next;
		redraw();
	}));
	const paneReturn = new BrowserPaneReturn(() => streamEnded, connect);
	const send = (message: object) => {
		if (socket?.readyState !== WebSocket.OPEN) return;
		if (isPersonText(message)) saveOffer?.typed();
		socket.send(JSON.stringify(stats.stamp(message)));
	};
	const touchInput = new BrowserPaneTouch(send, event => sendMouse(event, true), focused => { fieldFocused = focused; });
	const paneInput = new BrowserPaneInput(send, delta => {
		touchInput.close();
		frameScroll.shift(delta);
		redraw();
	});

	function resetInput() {
		saveOffer?.reset();
		stats.stop();
		clipboard?.dispose();
		paneErrors.resetUndo();
		paneInput.reset();
		touchInput.clear();
		if (activePointer !== null && canvas?.hasPointerCapture(activePointer)) canvas.releasePointerCapture(activePointer);
		activePointer = null;
	}

	function connect() {
		// Until the server answers, this connection is the pane's reconnect of an ended stream.
		let resuming = streamEnded;
		resetInput();
		socket?.close();
		ended = false;
		if (status.startsWith('Browser stream')) status = '';
		// The server tells a new stream how recently the agent acted.
		agent.reset();
		const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
		const next = new WebSocket(`${protocol}//${location.host}/api/browser/${threadId}/stream`);
		appearance.forget();
		socket = next;
		// A stream is usable only after the server confirms an existing browser page.
		streaming = false;
		next.onopen = () => {
			next.send(JSON.stringify({ token: get(token) ?? '' }));
			stats.start(send);
			appearance.send();
			// A newly opened socket can beat the canvas's first layout; send again once it is laid out.
			requestAnimationFrame(() => appearance.send());
		};
		next.onmessage = (event) => {
			if (socket !== next) return;
			resuming = false;
			paneReturn.heard();
			drawMessage(event.data);
		};
		next.onclose = () => {
			if (socket !== next) return;
			// Input and navigation travel only over this connection, so an ended one, or a reconnect closed before the server answered, leaves the pane offering a reconnect.
			const dropped = streaming;
			if (dropped || resuming) {
				status = 'Browser stream ended';
				ended = 'ended';
			}
			streaming = false;
			resetInput();
			if (dropped) paneReturn.closed();
		};
	}

	// A stream that reported no browser, or an HTTP open, has no navigate_result to say the page is ready.
	function pageConfirmed() {
		if (!streaming || status === 'Opening') status = '';
		streaming = true;
	}

	function applyPageMetadata(nextUrl: unknown, nextTitle: unknown, nextDomain: unknown) {
		// A marked field belongs to the page it was written in.
		if (typeof nextUrl === 'string' && nextUrl !== url) { agent.clearMark(); chooser = null; }
		if (typeof nextUrl === 'string') {
			url = nextUrl;
			domain = typeof nextDomain === 'string' ? nextDomain : null;
			saveOffer?.navigated(domain);
		}
		if (url) setBrowserPaneLabel(threadId, browserTabLabel(typeof nextTitle === 'string' ? nextTitle : null, url, domain));
	}

	function drawMessage(raw: string) {
		let message: Record<string, unknown>;
		try {
			message = JSON.parse(raw) as Record<string, unknown>;
		} catch {
			return;
		}
		if (paneErrors.handle(message)) return;
		if (clipboardReply(message, clipboard)) return;
		if (message.type === 'file_chooser') { chooser = asker.admit(message) ?? chooser; return; }
		if (touchInput.handle(message)) return;
		if (message.type === 'browser_target_changed') {
			chooser = null;
			appearance.forget();
			appearance.send();
			return;
		}
		if (message.type === 'browser_password_page' && typeof message.visible === 'boolean') {
			passwordPage = message.visible;
			// Emptied on each password page, so the next one announces again. Reads stay refused for the rest of the visit.
			announcement = passwordPage ? '' : 'The password step is over';
			if (passwordPage) agent.clearMark();
			return;
		}
		if (message.type === 'browser_agent') {
			agent.acted(message); asker.agentActed();
			placeMarker();
			return;
		}
		if (message.type === 'browser_metadata') {
			pageConfirmed();
			applyPageMetadata(message.url, message.title, message.domain);
			return;
		}
		if (message.type === 'navigate_result') {
			streaming = true;
			if (typeof message.error === 'string') status = `Browser could not open this URL: ${message.error}`;
			else {
				applyPageMetadata(message.url, message.title, message.domain);
				status = '';
			}
			return;
		}
		if (message.type === 'browser_state') {
			streaming = false;
			if (message.state === 'no_browser_yet') status = 'No browser yet';
			else if (message.state === 'error') {
				status = `Browser stream unavailable: ${message.reason ?? 'unknown error'}`;
				ended = 'failed';
			}
			return;
		}
		if (message.type !== 'frame' || !message.metadata || typeof message.data !== 'string') return;
		pageConfirmed();
		frames.decode({ ...message, metadata: message.metadata as Record<string, unknown>, data: message.data });
	}

	// The marker maps the field's page pixels with the same placement as drawing and input.
	function placeMarker() {
		if (!agent.mark || !canvas || !width || !height) return;
		const { bounds, scale, left, top } = placement();
		marker = markerPlace(agent.mark, { left: canvas.offsetLeft + left, top: canvas.offsetTop + top, scale, right: canvas.offsetLeft + bounds.width });
	}

	function placement() { return panePlacement(canvas, width, height); }

	function redraw() {
		if (!canvas || !image || !width || !height) return;
		if (drawFrame(canvas, image, width, height, placement(), frameScroll.translation)) placeMarker();
	}

	function sendMouse(event: PointerEvent, overlay = false) {
		if (socket?.readyState !== WebSocket.OPEN || !width || !height) return;
		if (!event.isPrimary) return;
		const point = paneCoordinates(event, canvas, width, height, event.type !== 'pointerdown' && (event.type !== 'pointermove' || activePointer !== null));
		if (!point) return;
		if (event.pointerType === 'touch' && !overlay) event.preventDefault();
		if (event.type === 'pointerdown') {
			if (!overlay) { touchFocus = event.pointerType === 'touch' || event.pointerType === 'pen'; if (!touchInput.focused) canvas.focus(); }
			activePointer = event.pointerId;
			if (!overlay) canvas.setPointerCapture(event.pointerId);
			// Move before pressing because Chrome may use the last cursor position for a press.
			paneInput.press(event, point); asker.pressed();
		} else if (event.type === 'pointermove') {
			// A touch drag scrolls the page, and the marker cannot follow its field there.
			if (event.pointerType === 'touch' && activePointer !== null) agent.clearMark();
			paneInput.move(event, point, placement().scale);
		} else {
			const tapped = paneInput.release(event, point, event.type === 'pointercancel');
			if (tapped && event.pointerType === 'touch' && !overlay) touchInput.tap(point, canvas, placement());
			if (!overlay && !touchInput.focused && document.activeElement !== canvas) canvas.focus();
			if (!overlay && canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
			activePointer = null;
		}
	}

	function sendWheel(event: WheelEvent) {
		if (socket?.readyState !== WebSocket.OPEN) return;
		event.preventDefault();
		const point = paneCoordinates(event, canvas, width, height);
		if (!point) return;
		// The person's scroll moves the agent's field, and the marker cannot follow it there.
		agent.clearMark();
		// CDP takes wheel deltas in CSS pixels, so a line or page wheel is converted first.
		paneInput.wheel(point, wheelPixels(event, height));
	}

	/** `editable` is true for the key target, where the native paste that follows fires pastePage with the text. */
	function sendKey(event: KeyboardEvent, editable = false) {
		if (socket?.readyState !== WebSocket.OPEN) return;
		paneInput.flush();
		if (editable && isPasteKey(event)) return;
		event.preventDefault();
		if (clipboardKey(event, () => clipboard ??= new BrowserPaneClipboard(
			send,
			navigator.clipboard, data => new ClipboardItem(data)
		), (error, cut) => paneErrors.set('clipboard', error, cut), () => paneErrors.set('clipboard', null))) return;
		send(keyMessage(event)); if (event.type === 'keydown') asker.pressed();
	}

	function pastePage(event: ClipboardEvent) {
		event.preventDefault();
		const text = event.clipboardData?.getData('text/plain');
		if (text && socket?.readyState === WebSocket.OPEN) { paneErrors.set('clipboard', null); send({ type: 'clipboard_paste', text }); }
	}

	/**
	 * Text the system wrote into the key box with no key press: a filled-in code from Messages, a keyboard or AutoFill
	 * suggestion. Keys are sent as keys and their default is stopped, so any text in the box got there another way, and
	 * goes to the page as one insertion. An input method's composition is left as it was.
	 */
	function insertedText(event: Event) {
		const text = keyTarget.value;
		keyTarget.value = '';
		const edit = event as InputEvent;
		if (!text || edit.isComposing || edit.inputType?.includes('Composition')) return;
		if (socket?.readyState === WebSocket.OPEN) send({ type: 'clipboard_paste', text });
	}

	async function go(targetUrl = url) {
		// An open browser navigates through the pane's stream, the same page target the agent acts on.
		if (streaming && socket?.readyState === WebSocket.OPEN) {
			status = 'Opening';
			socket.send(JSON.stringify({ type: 'navigate', url: targetUrl }));
			return;
		}
		opening = true;
		// The last frame stays dimmed, but the person's own open replaces the ended stream's Reconnect.
		if (ended) ended = 'replaced';
		status = 'Opening';
		try {
			await openBrowserUrl(threadId, targetUrl);
			connect();
		} catch (error) {
			status = `Browser could not open this URL: ${error instanceof Error ? error.message : 'request failed'}`;
		} finally {
			opening = false;
		}
	}

	function history(action: 'back' | 'forward' | 'reload') {
		if (socket?.readyState !== WebSocket.OPEN) return;
		socket.send(JSON.stringify({ type: 'navigate', action }));
	}

	function navigate(targetUrl: string) {
		url = targetUrl;
		// The typed address has no backend-named domain until its page reports one.
		domain = null;
		void go(targetUrl);
	}

	$effect(() => {
		if (!canvas) return;
		const observer = new ResizeObserver(() => {
			redraw();
			clearTimeout(fitTimer);
			fitTimer = setTimeout(() => appearance.send(), 150);
		});
		const unsubscribeTheme = theme.subscribe(() => appearance.send());
		observer.observe(canvas);
		// Untracked, so a new frame does not rebuild the observer and cancel a pending fit or pointer move.
		untrack(redraw);
		return () => {
			observer.disconnect();
			unsubscribeTheme();
			clearTimeout(fitTimer);
			agent.reset();
			paneInput.dispose();
			frameScroll.dispose();
		};
	});

	// The host passes threadId from its active tab, so reading the prop tracks that tab object;
	// any tab change (this pane relabelling itself included) would otherwise reconnect the stream.
	const streamThreadId = $derived(threadId);

	$effect(() => {
		if (!browser || !streamThreadId) return;
		const unwatchKeyboard = touchInput.watchKeyboard(open => { keyboardOpen = open; });
		untrack(connect);
		const unlisten = paneReturn.listen();
		const unsubscribe = on('browser_opened', (data: { thread_id?: string }) => {
			if (data?.thread_id === threadId && !streaming && !opening && (!socket || socket.readyState === WebSocket.CLOSED)) connect();
		});
		return () => {
			unsubscribe();
			unlisten();
			unwatchKeyboard();
			// The torn-down pane has no stream, so its connection's close, reported afterwards, neither ends nor reconnects one.
			socket?.close();
			socket = null;
			resetInput();
		};
	});
</script>

<div class="browser-leaf">
	<BrowserToolbar {url} {domain} {streaming} {announcement} people={presence} {agentPresent}
		onnavigate={navigate} onhistory={history} />
	<div class:agent-present={agentPresent} class:keyboard-open={keyboardOpen} class:ended class="browser-page" style:--presence-color={agentColor(threadId)}>
		{#if marker}
			<span class="agent-field-marker" class:shown={markerShown} class:above={marker.above} style:left="{marker.left}px" style:top="{marker.top}px"
				role="img" aria-label="{agentName} is filling this field" aria-hidden={!markerShown} title="{agentName} is filling this field">
				<Avatar name={agentName} color={agentColor(threadId)} hidden />
			</span>
		{/if}
		<!-- The host's own menu would swallow the right button's release and leave it held on the page. -->
		<textarea bind:this={keyTarget} class="pane-keys" aria-label="Type into the shared browser" autocomplete="off" autocapitalize="off" spellcheck="false" onkeydown={event => sendKey(event, true)} onkeyup={event => sendKey(event, true)} onpaste={pastePage} oninput={insertedText}></textarea>
		<canvas bind:this={canvas} tabindex="-1" aria-label="Shared browser" onfocus={() => { if (!touchFocus) keyTarget.focus({ preventScroll: true }); }} onpointerdown={sendMouse} onpointerup={sendMouse} onpointercancel={sendMouse} onpointermove={sendMouse} oncontextmenu={event => event.preventDefault()} onwheel={sendWheel} onkeydown={event => sendKey(event)} onkeyup={event => sendKey(event)}></canvas>
		<BrowserPageStatus status={pageStatus} {streaming} {ended} onreconnect={connect} onretry={() => void go()} onundo={paneErrors.canUndoCut ? () => { socket?.send(JSON.stringify({ type: 'clipboard_undo' })); paneErrors.resetUndo(); } : undefined} />
		<!-- Once the person is typing into a page field, the field itself is what the notice asked for; on a short phone the notice would cover it. -->
		{#if passwordNotice && !(keyboardOpen && fieldFocused)}<BrowserPasswordNotice top={keyboardOpen} />{/if}
		<BrowserSaveOffer bind:this={saveOffer} {threadId} {passwordPage} onrestorefocus={() => canvas.focus()} />
		{#if chooser}{#key chooser.id}<BrowserFileChooser {threadId} {chooser} anchor={() => pageBoxOnScreen(canvas, width, height, chooser?.field)} onclose={() => { chooser = null; }} onrestorefocus={() => canvas.focus()} />{/key}{/if}
	</div>
</div>

<style>
	.browser-leaf { flex: 1; min-height: 0; display: flex; flex-direction: column; background: var(--bg-primary); }
	.browser-page { position: relative; display: flex; flex: 1; min-height: 0; overflow: hidden; }
	.browser-page::after { content: ''; position: absolute; inset: 0; border: 2px solid var(--presence-color, var(--accent)); opacity: 0; pointer-events: none; transition: opacity 160ms ease; }
	.browser-page.agent-present::after { opacity: 1; }
	.agent-field-marker { position: absolute; z-index: 1; display: inline-flex; transform: translateY(-50%); translate: 0 calc(-1 * var(--pane-lift, 0px)); opacity: 0; visibility: hidden; transition: opacity 160ms ease, visibility 0s linear 160ms, var(--lift-move); }
	.agent-field-marker.above { transform: translate(-100%, -100%); }
	.agent-field-marker.shown { opacity: 1; visibility: visible; transition: opacity 160ms ease, var(--lift-move); }
	.agent-field-marker :global(.avatar) { box-shadow: 0 0 0 2px var(--bg-primary); }
	.pane-keys { position: absolute; top: 0; left: 0; width: 1px; height: 1px; padding: 0; border: 0; opacity: 0; resize: none; overflow: hidden; pointer-events: none; color: transparent; caret-color: transparent; }
	canvas { flex: 1; min-height: 0; width: 100%; outline: none; touch-action: none; transition: opacity 160ms ease, var(--lift-move); translate: 0 calc(-1 * var(--pane-lift, 0px)); }
	.browser-page.ended canvas { opacity: 0.4; }
</style>
