<script lang="ts">
	import { Button, Field } from '$lib/components/ui';
	import HostAccessBlockedLine from './HostAccessBlockedLine.svelte';
	import HostAccessDrawerHead from './HostAccessDrawerHead.svelte';
	import HostAccessOwnerLine from './HostAccessOwnerLine.svelte';
	import {
		approvalReady, casReady, duration, fillDurations, fillKindLabel, fillStartingChoice, owner, titleBreaks, UNTIL_TURNED_OFF_LABEL,
	} from '$lib/hostAccess/leaseFormat';
	import type { FillChoice, HostAccessFill } from '$lib/api/hostAccess';

	/**
	 * A pending request to fill a saved login or a saved item: which agent, which site, which username (a login)
	 * or item (by its label), and for how long. Only the head label, the first line and that row differ.
	 * HostAccessPendingRequestDrawer renders it and owns the shared sheet layout (.pending-drawer,
	 * .decision-*); like the script sheet it draws the §0.1 roles: sentence-case section labels, status
	 * as coloured text, no boxes. The duration is the person's pick, never the agent's: the agent's asked-for
	 * time is only where the choice starts. The choice is one select (DESIGN-SYSTEM §3.4, Field `nested`), in time
	 * order, with "Until I turn it off" last: offered here only (never on the host-access lease sheet) and never
	 * where the choice starts. The sheet says nothing about revoking: no screen ends a standing grant yet, so the
	 * line would be untrue under "Until I turn it off"; a timed grant's chip carries its own revoke.
	 */
	let {
		request,
		deciding,
		rejectDisabled,
		approveDisabled,
		notice = null,
		onApprove,
		onReject,
		inPane = false,
	}: {
		request: HostAccessFill;
		deciding: boolean;
		rejectDisabled: boolean;
		approveDisabled: boolean;
		notice?: string | null;
		onApprove: (event: MouseEvent, durationSeconds?: FillChoice) => void;
		onReject: (event: MouseEvent) => void;
		/**
		 * Whether this sheet opens as the body of Activity's pane instead of in a drawer. In a drawer,
		 * AdaptiveDrawer's own head carries the kind and Done, so the sheet draws no head and opens on
		 * the agent's name. In the pane it closes by its own list, so the sheet draws its own head.
		 */
		inPane?: boolean;
	} = $props();

	const ready = $derived(approvalReady(request));
	const STANDING = 'until_revoked' as const;
	const choices = $derived(fillDurations(request.max_duration_seconds, request.requested_duration_seconds));
	const options = $derived<FillChoice[]>(choices.length ? [...choices, STANDING] : []);
	let picked = $state<FillChoice | null>(null);
	const seconds = $derived<FillChoice | null>(
		picked !== null && options.includes(picked) ? picked : fillStartingChoice(choices, request.requested_duration_seconds),
	);

	const fieldId = $derived(`fill-duration-${request.id}`);
	const hint = $derived(seconds === STANDING ? [
		request.thread_id !== request.root_thread_id && request.root_agent
			? `Approving also lets ${request.root_agent} use this ${request.fill_kind === 'item' ? 'saved item' : 'login'}.` : '',
		request.choice_unset ? `Other agents ask you each time; their scripts and commands can’t use this ${request.fill_kind === 'item' ? 'saved item' : 'login'} until you add them in Credentials.` : '',
	].filter(Boolean).join(' ') : '');

	function pick(event: Event): void {
		const value = (event.currentTarget as HTMLSelectElement).value;
		picked = options.find((choice) => String(choice) === value) ?? null;
	}
</script>

{#snippet value(shown: string | null)}
	<p class="value">{#each titleBreaks(shown ?? '') as part, at (at)}{#if at}<wbr />{/if}{part}{/each}</p>
{/snippet}

<div class="pending-drawer" class:in-drawer={!inPane}>
	<!-- In a drawer, AdaptiveDrawer's own head carries the kind and Done, and the sheet opens on the agent's
	     name, as the host-access sheet's body does; in the Activity pane the sheet's own head carries the
	     kind, the name and the status. -->
	{#if inPane}
		<HostAccessDrawerHead label={fillKindLabel(request)} title={owner(request)} status="Needs approval" />
	{/if}
	<div class="decision-body fill-body">
		{#if !inPane}
			<HostAccessOwnerLine name={owner(request)} />
		{/if}
		<p class="explainer">{request.fill_kind === 'item' ? 'CORSIA fills it in on this site for the agent. The agent never sees it.' : 'CORSIA fills in the password on this site for the agent. The agent never sees it.'}</p>
		<section><span class="section-label">Site</span>{@render value(request.site)}</section>
		{#if request.fill_kind === 'item'}
			<section><span class="section-label">Saved item</span>{@render value(request.item_label)}</section>
		{:else}
			<section><span class="section-label">Username</span>{@render value(request.username)}</section>
		{/if}
		{#if options.length}
			<section>
				<!-- The sheet's own section label, like Site and Username; Field keeps the select's accessible name. -->
				<span class="section-label" aria-hidden="true">Duration</span>
				<div class="duration">
					<Field variant="nested" layout="stacked" hideLabel label="Duration" labelFor={fieldId} {hint}>
						<select id={fieldId} aria-describedby={hint ? `${fieldId}-hint` : undefined} value={seconds === null ? '' : String(seconds)} onchange={pick}>
							{#each options as choice (choice)}
								<option value={String(choice)}>{choice === STANDING ? UNTIL_TURNED_OFF_LABEL : duration(choice)}</option>
							{/each}
						</select>
					</Field>
				</div>
			</section>
		{/if}
	</div>
	<footer class="decision-actions">
		<HostAccessBlockedLine incomplete={!ready} kind="fill" rejectable={casReady(request)} {notice} />
		<div class="decision-buttons">
			<span class="decision-spacer"></span>
			<Button variant="secondary" loading={deciding} disabled={rejectDisabled} onclick={onReject}>Reject</Button>
			<Button variant="primary" loading={deciding} disabled={approveDisabled || !ready}
				onclick={(event: MouseEvent) => onApprove(event, seconds ?? undefined)}>Approve</Button>
		</div>
	</footer>
</div>

<style>
	.section-label {
		display: block;
		color: var(--text-tertiary);
		font-size: var(--text-footnote);
		font-weight: var(--fw-semibold);
	}
	/* The last control clears the footer by the same step at every width. */
	.fill-body { padding-bottom: var(--space-4); }
	/* In a drawer the decision follows the fields instead of pinning over them: on a screen too short for the
	   whole sheet, Approve comes after the username and the duration it grants. Where everything fits, nothing
	   moves. Activity's pane keeps its pinned footer. */
	.in-drawer .decision-actions { position: static; }
	.explainer { margin: 0; }
	/* A long site, username or item breaks only before a dot or after the at-sign (titleBreaks); the sheet's anywhere
	   stays on its other text, and break-word here is only the fallback for a run with no such place. */
	.fill-body p.value { overflow-wrap: break-word; }
	.duration { margin-top: var(--space-2); }
	.duration :global(.field) { min-width: 0; grid-template-columns: minmax(0, 1fr); }
	.duration :global(.field.nested .hint) { min-width: 0; padding-left: 0; overflow-wrap: anywhere; }
</style>
