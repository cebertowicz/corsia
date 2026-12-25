<script lang="ts">
	import { fade } from 'svelte/transition';
	import { backOut } from 'svelte/easing';
	import { onMount, tick } from 'svelte';
	import type { Snippet } from 'svelte';
	import { focusStillOurs } from '$lib/actions/focusTrap';
	import { portal } from '$lib/actions/portal';
	import { updateScreenVisible } from '$lib/update/screenStore';
	import { prefersReducedMotion } from '$lib/stores/viewport';
	import IconButton from './IconButton.svelte';

	interface Options {
		title?: string;
		size?: 'sm' | 'md' | 'lg';
		/** A solid sheet in place of glass, for a task sheet read over busy content (as AdaptiveDrawer's `opaque`). */
		opaque?: boolean;
		role?: 'dialog' | 'alertdialog';
		closeOnEscape?: boolean;
		closeOnBackdrop?: boolean;
		ariaLabel?: string;
		ariaLabelledBy?: string;
		/** A selector inside the dialog that takes focus when it opens, in place of the first control (a dialog opened to fill one field). */
		initialFocus?: string;
		onClose: () => void;
		head?: Snippet;
		foot?: Snippet;
		children: Snippet;
	}
	/** A screen reader announces the dialog by name, so every caller gives one. The title is the name unless a label is passed. */
	type Props = Options & ({ title: string } | { ariaLabel: string } | { ariaLabelledBy: string });

	const {
		title, size = 'md', opaque = false, role = 'dialog',
		closeOnEscape = true, closeOnBackdrop = true,
		ariaLabel, ariaLabelledBy, initialFocus,
		onClose, head, foot, children,
	}: Props = $props();

	let modalElement: HTMLElement;
	let scrimElement: HTMLElement;

	function focusableElements(root: HTMLElement | undefined = modalElement): HTMLElement[] {
		if (!root) return [];
		return Array.from(root.querySelectorAll<HTMLElement>(
			'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), '
			+ 'textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
		));
	}

	function onKeydown(e: KeyboardEvent) {
		if ($updateScreenVisible) return;
		// The dialog is the top layer: the page's own Escape (pane, navigation) skips a prevented one.
		if (closeOnEscape && e.key === 'Escape') { e.preventDefault(); onClose(); }
		if (e.key !== 'Tab') return;

		const focusable = focusableElements();
		if (!focusable.length) {
			e.preventDefault();
			modalElement.focus();
			return;
		}

		const first = focusable[0];
		const last = focusable.at(-1)!;
		const current = document.activeElement;
		if (e.shiftKey && (current === first || !modalElement.contains(current))) {
			e.preventDefault();
			last.focus();
		} else if (!e.shiftKey && (current === last || !modalElement.contains(current))) {
			e.preventDefault();
			first.focus();
		}
	}

	// Escape with focus outside the dialog (on the page behind it, or the body after a press on the scrim) never reaches the dialog's own handler.
	// Captured first so the page's own Escape (pane, navigation) skips it; only the topmost dialog answers.
	// Only an Escape that lands on the page itself or this dialog's scrim is ours: a Menu or Popover portaled to <body> handles its own.
	function onWindowKeydown(e: KeyboardEvent) {
		if (!closeOnEscape || e.key !== 'Escape' || e.defaultPrevented || $updateScreenVisible) return;
		if (!modalElement) return;
		const target = e.target;
		if (target !== document.body && target !== document.documentElement && target !== scrimElement) return;
		const layers = document.querySelectorAll('.modal-layer');
		if (layers[layers.length - 1] !== modalElement.closest('.modal-layer')) return;
		e.preventDefault();
		onClose();
	}

	function onBackdropClick(e: MouseEvent) {
		if ($updateScreenVisible || !closeOnBackdrop) return;
		if (e.target === e.currentTarget) onClose();
	}

	// `fly` is a rise plus a fade. The blur has to sit on an element with no faded or
	// filtered ancestor, or the browser makes that ancestor a backdrop root and the blur
	// samples nothing. `fly` writes opacity into its animation even with `opacity: 1`, so it
	// can't sit above the blur. So the rise is on `.modal-frame` (transform only), and `fade` is on `.modal`
	// and, separately, on the glass layer beside it. One timing keeps the three in step.
	const motion = { duration: 380, easing: backOut };
	function modalRise(_node: Element, { y = 12, duration, easing }: { y?: number; duration: number; easing: (t: number) => number }) {
		return {
			duration,
			easing,
			css: (_t: number, u: number) => `transform: translateY(${u * y}px)`,
		};
	}

	onMount(() => {
		const previousFocus = document.activeElement instanceof HTMLElement
			? document.activeElement
			: null;
		const element = modalElement;
		let mounted = true;
		void tick().then(() => {
			if (!mounted || !element.isConnected || $updateScreenVisible) return;
			((initialFocus ? element.querySelector<HTMLElement>(initialFocus) : null) ?? focusableElements(element)[0] ?? element).focus();
		});

		return () => {
			mounted = false;
			if (previousFocus?.isConnected && focusStillOurs(element, document.activeElement)) previousFocus.focus();
		};
	});
</script>

<!--
	Portaled to `document.body`, like AdaptiveDrawer and Menu. Mounted inside the chat
	column or the open document, the scrim and card were clipped to that column in a
	WebKit webview and sat behind the other panes.
-->
<svelte:window onkeydowncapture={onWindowKeydown} />

<div class="modal-layer" use:portal inert={$updateScreenVisible} aria-hidden={$updateScreenVisible}>
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="bg" bind:this={scrimElement} onclick={onBackdropClick} transition:fade={{ duration: 120 }}></div>
	<!-- Svelte runs transitions as Web Animations, which app.css's reduced-motion rule can't reach: with reduced motion the card only fades (DESIGN-SYSTEM 2.7.5). -->
	<div class="modal-frame {size}" class:opaque transition:modalRise={{ ...motion, y: $prefersReducedMotion ? 0 : 12 }}>
		<div class="modal-glass-clip">
			<div class="modal-glass" transition:fade={motion}></div>
		</div>
		<div
			bind:this={modalElement}
			class="modal"
			transition:fade={motion}
			{role}
			aria-modal="true"
			aria-label={ariaLabel ?? (ariaLabelledBy ? undefined : title)}
			aria-labelledby={ariaLabelledBy}
			tabindex="-1"
			onkeydown={onKeydown}
		>
			{#if head}
				{@render head()}
			{:else if title}
				<header class="head">
					<div class="title">{title}</div>
					<IconButton ariaLabel="Close" onclick={onClose}>
						<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6 18 18M18 6 6 18"/></svg>
					</IconButton>
				</header>
			{/if}

			<div class="body">
				{@render children()}
			</div>

			{#if foot}
				<footer class="foot">
					{@render foot()}
				</footer>
			{/if}
		</div>
	</div>
</div>

<style>
	/*
		A size container, so the glass can measure its room to the viewport edge in `cq`
		units. The padding lives in custom properties because that measurement needs it too.
	*/
	.modal-layer {
		--modal-pad-top:    max(32px, var(--safe-top) + 8px);
		--modal-pad-bottom: max(32px, env(safe-area-inset-bottom, 0px) + 8px);
		--modal-pad-x: 32px;
		position: fixed; inset: 0;
		z-index: 100;
		container-type: size;
		display: flex; align-items: center; justify-content: center;
		padding: var(--modal-pad-top) var(--modal-pad-x) var(--modal-pad-bottom);
		pointer-events: none;
	}
	.bg {
		position: absolute; inset: 0;
		background: var(--glass-scrim);
		pointer-events: auto;
	}
	/* Sizes and rises the card. Carries only a transform animation, never opacity. */
	.modal-frame {
		position: relative;
		z-index: 1;
		pointer-events: auto;
		display: flex; flex-direction: column;
		width: 100%;
		max-height: 86vh;
		max-height: 86dvh;
	}
	.modal-frame.sm { max-width: 480px; }
	.modal-frame.md { max-width: 640px; }
	.modal-frame.lg { max-width: 800px; }
	.modal-frame.opaque .modal-glass { background: var(--bg-secondary); backdrop-filter: none; -webkit-backdrop-filter: none; }
	/*
		Trims the glass back to the card's rounded box. `overflow: clip` rather than a
		clip-path on the glass: a clip-path there makes the glass hang past the screen edge
		when the card nearly fills it, and Chromium's software compositor then misplaces
		the blur, leaving page text sharp under the card. `overflow` is no backdrop root.
	*/
	.modal-glass-clip {
		position: absolute; inset: 0;
		overflow: clip;
		border-radius: var(--radius);
		pointer-events: none;
	}
	/*
		The glass: tint plus blur, on its own element beside the card, so no ancestor of it
		carries opacity, filter or mask (the frame animates transform only). It reaches up to
		three sigma past the card so the blur's sampling edge is hidden, but never past the
		layer's edge: each side stops at the room between the card and the screen edge.
		Its own opacity fades it with the card.
	*/
	.modal-glass {
		--room-x: max(0px, var(--modal-pad-x) + (100cqw - 100%) / 2);
		--room-top: max(0px, var(--modal-pad-top) + (100cqh - 100%) / 2);
		--room-bottom: max(0px, var(--modal-pad-bottom) + (100cqh - 100%) / 2);
		position: absolute;
		inset-inline: calc(-1 * min(var(--glass-blur-reach), var(--room-x)));
		top: calc(-1 * min(var(--glass-blur-reach), var(--room-top)));
		bottom: calc(-1 * min(var(--glass-blur-reach), var(--room-bottom)));
		pointer-events: none;
		background: var(--glass-regular-thick);
		backdrop-filter: var(--glass-blur);
		-webkit-backdrop-filter: var(--glass-blur);
	}
	.modal {
		position: relative;
		border: 1px solid color-mix(in srgb, var(--border) 60%, transparent);
		border-radius: var(--radius);
		box-shadow: var(--glass-elevation-3);
		display: flex; flex-direction: column; overflow: hidden;
		min-height: 0;
		width: 100%;
	}

	.head {
		display: flex; align-items: center; gap: 12px;
		padding: 18px 22px;
	}
	.title {
		font-size: var(--text-body); font-weight: 600; flex: 1;
		display: flex; align-items: center; gap: 10px;
		letter-spacing: -0.01em;
		color: var(--text-primary);
	}

	.body { padding: 18px 22px; overflow-y: auto; flex: 1; }

	.foot {
		display: flex; align-items: center; justify-content: flex-end; gap: 8px;
		padding: 14px 22px;
	}

	@media (max-width: 720px) {
		.modal-layer {
			--modal-pad-top:    max(12px, var(--safe-top) + 4px);
			--modal-pad-bottom: max(12px, env(safe-area-inset-bottom, 0px) + 4px);
			--modal-pad-x: 12px;
		}
		/* Fill only the room inside the safe-area padding, so the footer clears the home indicator. */
		.modal-frame { max-height: 100%; }
	}
	@media (max-width: 480px) {
		.modal-layer {
			--modal-pad-top:    max(8px, var(--safe-top));
			--modal-pad-bottom: max(8px, env(safe-area-inset-bottom, 0px));
			--modal-pad-x: 8px;
		}
		.head { padding: 14px 16px; }
		.body { padding: 14px 16px; }
		.foot { padding: 12px 16px; }
	}
</style>
