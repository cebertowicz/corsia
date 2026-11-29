<script lang="ts">
	import { Button } from '$lib/components/ui';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import HostAccessBlockedLine from './HostAccessBlockedLine.svelte';
	import { cadence, approvalReady, casReady, ruleEvent, ruleGroups, ruleTests, text } from '$lib/hostAccess/leaseFormat';
	import type { HostAccessScript } from '$lib/api/hostAccess';

	/**
	 * The pending script request's sheet. HostAccessPendingRequestDrawer renders it and owns the shared
	 * sheet layout (.pending-drawer, .decision-*). It draws the §0.1 roles: sentence-case section labels,
	 * status as coloured text, no boxes.
	 */
	let {
		request,
		stale,
		deciding,
		rejectDisabled,
		approveDisabled,
		notice = null,
		onApprove,
		onReject,
		onRetry,
	}: {
		request: HostAccessScript;
		stale: boolean;
		deciding: boolean;
		rejectDisabled: boolean;
		approveDisabled: boolean;
		notice?: string | null;
		onApprove: (event: MouseEvent) => void;
		onReject: (event: MouseEvent) => void;
		onRetry: () => void;
	} = $props();

	const uid = $props.id();
	const ready = $derived(approvalReady(request));
	const groups = $derived(ruleGroups(request.rules ?? []));
	const matchingCaption = $derived(groups.some(group => group.writers.some(writer => writer.chat === request.script_chat && !!writer.chat)));
	/** What can start a script by trigger when none is listed: true after approval too. */
	function noRules(script: HostAccessScript): string {
		const later = script.trigger?.cadence_seconds != null
			? 'None. The chat that set it up can add one without asking you'
			: 'None, so it doesn’t run until one is added. The chat that set it up can add one without asking you';
		return script.saved_items?.length ? `${later}. Runs started by a trigger added later don’t get the saved items.` : `${later}.`;
	}
</script>

{#snippet breakable(value: string, separators: RegExp)}
	{#each value.split(separators) as part, index}{part}{#if index % 2 === 1}<wbr />{/if}{/each}
{/snippet}

<div class="pending-drawer">
	<div class="decision-body">
		<div class="script-heading"><div class="script-name">{@render breakable(request.script_name, /([/_.-])/)}</div>{#if stale}<div class="script-stale">Couldn’t check</div>{/if}</div>
		<!-- What every approved run gets (script_clients): its agent's tool channel, and GitHub through the sign-in agent
		     shells use (the agents' account, or the computer's own login when there is none). Then what it does, what it
		     uses and what starts it; the details the agent and review gave last. -->
		<p class="explainer">{#if text(request.script_chat)}<span class="sr-only">Each time it runs, it acts as the agent in the chat “{request.script_chat}”, where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.</span><span aria-hidden="true">Each time it runs, it acts as the agent in the chat <span class="quoted-chat">“<span class="explainer-chat" title={request.script_chat} use:fitMiddleEllipsis={{ text: request.script_chat!, wholeWords: true, measureAs: matchingCaption ? { prefix: 'Set up in the chat “', suffix: '”' } : { prefix: '“', suffix: '”,' }, measureAgainst: '.decision-body' }}></span>”,</span> where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.</span>{:else}Each time it runs, it acts as the agent in the unnamed chat where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.{/if}</p>
		<section aria-labelledby="{uid}-file"><span id="{uid}-file" class="section-label">File</span><p class="file-path">{@render breakable(request.script_path, /([/_])/)}</p></section>
		{#if request.trigger?.cadence_seconds != null || request.rules?.length}
			<section aria-labelledby="{uid}-cadence"><span id="{uid}-cadence" class="section-label">When it runs</span><p>{cadence(request.trigger?.cadence_seconds ?? null)}{request.trigger?.cadence_seconds != null && request.rules?.length ? ', and when a matching event arrives' : ''}</p></section>
		{/if}
		{#if request.saved_items?.length}
			<section aria-labelledby="{uid}-items"><span id="{uid}-items" class="section-label">Saved items it uses</span>{#each request.saved_items as item, index (index)}<p>{item.place ? `${item.label}, sent only to ${item.place}` : `${item.label}: the script gets its value and can send it to any site`}</p>{/each}</section>
		{/if}
		{#if request.rules?.length}
			<!-- Every rule stays listed, however many: each one can start the script with its saved items. -->
			<section aria-labelledby="{uid}-triggers"><span id="{uid}-triggers" class="section-label">Triggers</span>
				{#each groups as group, groupIndex (group.connector)}
					<div class="trigger-group" role="group" aria-labelledby="{uid}-source-{groupIndex}">
						<strong id="{uid}-source-{groupIndex}">{group.source}</strong>
						{#each group.writers as writer}
							<div class="trigger-writer">
								{#if writer.chat}
									<p class="trigger-caption named-chat" title={writer.chat}><span class="sr-only">Set up in the chat “{writer.chat}”</span><span class="chat-name" aria-hidden="true" use:fitMiddleEllipsis={{ text: writer.chat, wholeWords: true, prefix: 'Set up in the chat “', suffix: '”' }}></span></p>
								{:else}
									<p class="trigger-caption">Set up in an unnamed chat</p>
								{/if}
								<ul class="rules">{#each writer.rules as rule, index (index)}
									{@const tests = ruleTests(rule)}
									<li><span>{@render breakable(ruleEvent(rule), /([/_-])/)}{tests.length ? ',' : ''}</span>
										{#each tests as test, testIndex}<div class="trigger-test">{testIndex === 0 ? 'when' : 'and'} {@render breakable(test, /([/_-])/)}</div>{/each}
									</li>
								{/each}</ul>
							</div>
						{/each}
					</div>
				{/each}
			</section>
		{:else}
			<!-- Its chat writes rules with no approval step; a rule the approval doesn't name starts a run without the items. -->
			<section aria-labelledby="{uid}-triggers"><span id="{uid}-triggers" class="section-label">Triggers</span><p>{noRules(request)}</p></section>
		{/if}
		{#if text(request.purpose)}
			<section class="purpose" aria-labelledby="{uid}-purpose"><span id="{uid}-purpose" class="section-label">Purpose</span><p>{request.purpose}</p></section>
		{/if}
		<section aria-labelledby="{uid}-request"><span id="{uid}-request" class="section-label">Request (as the agent quoted it)</span><p>{request.user_request}</p></section>
		<section aria-labelledby="{uid}-reason"><span id="{uid}-reason" class="section-label">Reviewer’s reason</span><p>{request.reviewer_reason}</p></section>
	</div>
	<footer class="decision-actions">
		<HostAccessBlockedLine {stale} incomplete={!ready} kind="script" rejectable={casReady(request)} {notice} {onRetry} />
		<div class="decision-buttons">
			<span class="decision-spacer"></span>
			<Button variant="secondary" loading={deciding} disabled={rejectDisabled} onclick={onReject}>Deny</Button>
			<Button variant="primary" loading={deciding} disabled={approveDisabled || !ready} onclick={onApprove}>Approve</Button>
		</div>
	</footer>
</div>

<style>
	.decision-body { padding-bottom: var(--space-4); }
	.script-name { color: var(--text-primary); font-size: var(--text-title3); font-weight: var(--fw-semibold); letter-spacing: -0.02em; overflow-wrap: normal; }
	.script-stale { margin-top: var(--space-1); color: var(--red-text); font-size: var(--text-footnote); font-weight: var(--fw-medium); }
	.explainer { margin: 0; }
	.quoted-chat { display: inline-block; white-space: nowrap; }
	.explainer-chat { white-space: pre; }
	.section-label {
		color: var(--text-tertiary);
		font-size: var(--text-footnote);
		font-weight: var(--fw-semibold);
	}
	:global(.pending-drawer .decision-body p.file-path) { overflow-wrap: normal; }
	.trigger-group { margin-top: var(--space-3); }
	.section-label + .trigger-group { margin-top: var(--space-1); }
	.trigger-group strong { color: var(--text-primary); font-size: var(--text-body); font-weight: var(--fw-semibold); }
	.trigger-writer { margin-top: var(--space-3); }
	.trigger-group strong + .trigger-writer { margin-top: var(--space-1); }
	:global(.pending-drawer .decision-body p.trigger-caption) { margin: 0; color: var(--text-primary); }
	:global(.pending-drawer .decision-body p.named-chat) { display: flex; min-width: 0; white-space: nowrap; }
	.chat-name { min-width: 0; white-space: pre; }
	.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; user-select: none; }
	.trigger-test { color: var(--text-secondary); }
	.trigger-test { margin-left: var(--space-3); padding-left: var(--space-3); text-indent: calc(-1 * var(--space-3)); }
	.rules {
		margin: var(--space-1) 0 0;
		padding-left: var(--space-5);
		display: grid;
		gap: var(--space-2);
		color: var(--text-secondary);
		line-height: 1.45;
		overflow-wrap: normal;
	}
</style>
