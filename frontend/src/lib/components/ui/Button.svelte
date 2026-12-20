<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		/**
		 * `pill` and `chip` are approved setup-only variants. Their colours use the semantic accent roles.
		 * Do not expand their usage beyond setup without a Product Experience decision. Each remains one
		 * rule block below, so a future decision changes this file alone.
		 */
		variant?: 'primary' | 'secondary' | 'danger' | 'ghost' | 'pill' | 'chip';
		size?: 'sm' | 'md';
		type?: 'button' | 'submit';
		disabled?: boolean;
		loading?: boolean;
		ariaLabel?: string;
		title?: string;
		/** Extra help a screen reader reads after the name (`aria-description`). */
		description?: string;
		/** Looks and reads as unavailable but stays focusable, so a screen reader can reach the reason (`aria-describedby`). */
		ariaDisabled?: boolean;
		describedby?: string;
		/** The rendered button, for a caller that moves focus. */
		el?: HTMLButtonElement;
		onclick?: (e: MouseEvent) => void;
		children: Snippet;
	}

	let {
		variant = 'secondary', size = 'md', type = 'button',
		disabled = false, loading = false,
		ariaLabel, title, description, ariaDisabled = false, describedby, el = $bindable(),
		onclick, children,
	}: Props = $props();

	const isDisabled = $derived(disabled || loading);
</script>

<button
	{type}
	class="btn {variant} {size}"
	class:loading
	disabled={isDisabled}
	aria-busy={loading ? 'true' : undefined}
	aria-label={ariaLabel}
	{...(description ? { 'aria-description': description } : {})}
	aria-disabled={ariaDisabled ? 'true' : undefined}
	aria-describedby={describedby}
	bind:this={el}
	{title}
	{onclick}
>
	{#if loading}
		<span class="spinner" aria-hidden="true"></span>
	{/if}
	{@render children()}
</button>

<style>
	.btn {
		position: relative;
		display: inline-flex; align-items: center; justify-content: center; gap: 6px;
		border-radius: var(--radius-sm);
		font-family: inherit;
		font-weight: 500;
		cursor: pointer;
		transition: all var(--dur-tight) var(--ease-snap);
		white-space: nowrap;
		border: 1px solid;
	}
	.btn:disabled { opacity: 0.5; cursor: not-allowed; }
	/* The aria-disabled test sits in :where() so the rule's specificity stays what consumers' overrides
	   (DocFeedbackControls' Send) were written to beat. */
	.btn:not(:disabled):where(:not([aria-disabled='true'])):active { transform: scale(0.98); }
	.btn.loading { cursor: wait; }
	/* The shared focus mark every other control draws, on the button itself, so no consumer has to
	   repeat the rule for its own buttons (#3957). Instant, like every other focus mark: the button's
	   own transition would otherwise animate the outline in from the browser default. */
	.btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; transition: none; }
	.btn[aria-disabled='true'] { opacity: 0.5; cursor: not-allowed; }
	@media (prefers-reduced-motion: reduce) { .btn:not(:disabled):where(:not([aria-disabled='true'])):active { transform: none; } }
	@media (max-width: 768px), (pointer: coarse) {
		.btn::after { content: ''; position: absolute; border-radius: inherit; }
		/* The inset counts from inside the 1px border, so the area is height - 2 + 2 * inset: sm 28 - 2 + 18 = 44, md 32 - 2 + 14 = 44. */
		.btn.md::after { inset: -7px; }
		.btn.sm::after { inset: -9px; }
	}

	.btn.md { height: 32px; padding: 0 var(--button-pad-x-md); font-size: var(--text-subhead); }
	.btn.sm { height: 28px; padding: 0 var(--button-pad-x-sm); font-size: var(--text-footnote); }

	.btn.secondary {
		background: var(--bg-secondary);
		border-color: var(--border);
		color: var(--text-secondary);
	}
	.btn.secondary:hover:not(:disabled) {
		background: var(--accent-wash);
		border-color: var(--accent-line);
		color: var(--accent-text, var(--accent));
	}

	/* The one solid accent fill per view, inked like every other accent fill (send, compose, your messages). */
	.btn.primary {
		background: var(--accent-fill);
		border-color: var(--accent-fill);
		color: var(--accent-on-fill);
	}
	.btn.primary:hover:not(:disabled) {
		background: color-mix(in srgb, var(--accent-fill) 88%, var(--text-primary));
		border-color: color-mix(in srgb, var(--accent-fill) 88%, var(--text-primary));
	}

	.btn.danger {
		background: var(--red-bg);
		border-color: color-mix(in srgb, var(--red) 30%, transparent);
		color: var(--red-text);
	}
	.btn.danger:hover:not(:disabled) {
		background: color-mix(in srgb, var(--red) 18%, transparent);
		border-color: var(--red);
		color: var(--red-text);
	}

	.btn.ghost {
		background: transparent;
		border-color: transparent;
		color: var(--text-tertiary);
	}
	.btn.ghost:hover:not(:disabled) {
		background: var(--bg-tertiary);
		color: var(--text-primary);
	}

	/* Setup-only primary action: semantic Fill and On-fill roles. */
	.btn.pill {
		height: calc(var(--space-7) + var(--space-2)); padding: 0 var(--space-5);
		border-radius: var(--radius-pill); border-color: transparent;
		background: var(--accent-fill); color: var(--accent-on-fill);
		font-size: var(--text-callout); font-weight: var(--fw-semibold);
	}
	.btn.pill:hover:not(:disabled) { background: color-mix(in srgb, var(--accent-fill) 88%, var(--text-primary)); }
	.btn.pill:disabled { opacity: 0.3; }

	/* Setup-only secondary action: semantic Text role, without a box. */
	.btn.chip {
		background: transparent; border-color: transparent; color: var(--accent-text);
		font-weight: var(--fw-semibold); padding: 0 var(--space-2); border-radius: var(--radius-sm);
	}
	.btn.chip:hover:not(:disabled) { background: var(--accent-wash); }

	.spinner {
		display: inline-block;
		width: 12px; height: 12px;
		border: 2px solid currentColor;
		border-right-color: transparent;
		border-radius: var(--radius-circle);
		animation: spin var(--dur-hero-plus) linear infinite;
	}
	@keyframes spin {
		to { transform: rotate(360deg); }
	}
</style>
