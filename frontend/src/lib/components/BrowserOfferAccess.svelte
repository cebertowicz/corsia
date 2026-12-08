<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { Button } from '$lib/components/ui';
	import CredentialScopePicker from './CredentialScopePicker.svelte';
	import { loadOfferOptions, type OfferOptions } from '$lib/api/savedLoginOffer';
	import { scopeSummary, type CredentialSelection, type ScopeOptions } from '$lib/api/credentialScope';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import { splitEnd } from '$lib/stores/savedLogins';
	import { isMobile } from '$lib/stores/viewport';

	let { threadId, domain, onChange }: { threadId: string; domain: string; onChange: (selection: CredentialSelection | null, options: ScopeOptions | null) => void } = $props();
	let data = $state<OfferOptions | null>(null);
	let selection = $state<CredentialSelection | null>(null);
	let error = $state('');
	let loading = $state(true);
	let picker = $state(false);
	let moreButton = $state<HTMLButtonElement | undefined>();
	let alive = true;

	async function load() {
		loading = true;
		error = '';
		onChange(null, null);
		try {
			const result = await loadOfferOptions(threadId);
			if (!alive) return;
			data = result;
			choose(result.selection);
		} catch {
			if (alive) error = 'Couldn’t load this choice. Try again.';
		} finally { if (alive) loading = false; }
	}
	onMount(() => { void load(); return () => { alive = false; }; });

	function choose(value: CredentialSelection) {
		selection = value;
		onChange(value, data?.options ?? null);
	}
	function closePicker() { picker = false; void tick().then(() => moreButton?.focus()); }
	const empty = (): CredentialSelection => ({ everyone: false, projects: [], outside: false, agents: [] });
	const only = $derived(!!data?.agent && !!selection && !selection.everyone && !selection.outside && !selection.projects.length && selection.agents.length === 1 && selection.agents[0] === data.agent.id);
	const local = $derived(!!data?.agent && !!selection && !selection.everyone && !selection.agents.length && (data.agent.project_id === null ? selection.outside && !selection.projects.length : !selection.outside && selection.projects.length === 1 && selection.projects[0] === data.agent.project_id));
	const project = $derived(data?.options.projects.find((item) => item.id === data?.agent?.project_id));
	const names = $derived({ project_names: Object.fromEntries((data?.options.projects ?? []).map((item) => [item.id, item.name])), agent_names: Object.fromEntries((data?.options.agents ?? []).map((item) => [item.id, item.title])) });
	const summary = $derived(selection ? scopeSummary({ selection, revision: 0 }, names) : '');
	const customCount = $derived(selection ? selection.projects.length + selection.agents.length + Number(selection.outside) : 0);
	const custom = $derived(!!selection && !only && !local && !selection.everyone && customCount > 0);
	const effect = $derived(!selection || summary === 'No one' ? 'Not chosen: agents ask you each time.' : only ? `Only ${data?.agent?.title} and the workers it starts.` : local ? (data?.agent?.project_id === null ? 'Agents and chats outside projects.' : `Agents and chats in ${project?.name}.`) : selection.everyone ? 'Every agent and every chat.' : summary);
</script>

{#if loading}
	<p class="note" role="status">Loading…</p>
{:else if error}
	<p class="error" role="alert">{error}</p>
	<Button variant="ghost" size="sm" onclick={load}>Retry</Button>
{:else if data && selection}
	<div class="choices" class:touch={$isMobile} aria-label="Access">
		{#if data.agent?.active}
			{@const agentParts = splitEnd(data.agent.title)}
			{@const projectName = project?.name ?? 'Outside projects'}
			{@const projectParts = splitEnd(projectName)}
			<button type="button" aria-label={`Only ${data.agent.title}`} title={`Only ${data.agent.title}`} aria-pressed={only} onclick={() => choose({ ...empty(), agents: [data!.agent!.id] })}><span>Only&nbsp;</span><span class="short"><span class="start" use:fitMiddleEllipsis={agentParts.head}>{agentParts.head}</span><span>{agentParts.tail}</span></span></button>
			<button type="button" aria-label={projectName} title={projectName} aria-pressed={local} onclick={() => choose(data!.agent!.project_id === null ? { ...empty(), outside: true } : { ...empty(), projects: [data!.agent!.project_id!] })}><span class="short"><span class="start" use:fitMiddleEllipsis={projectParts.head}>{projectParts.head}</span><span>{projectParts.tail}</span></span></button>
		{/if}
		<button type="button" aria-pressed={selection.everyone} onclick={() => choose({ ...empty(), everyone: true })}>Everyone</button>
		<button type="button" bind:this={moreButton} onclick={() => picker = true}>{custom ? `${customCount} chosen` : 'More…'}</button>
	</div>
	<p class="note">{effect}</p>
	{#if picker}
		<CredentialScopePicker kind="login" id="" name={`the ${domain} login`} provisional={{ selection, options: data.options, expandProject: data.agent?.project_id ?? undefined }} onClose={closePicker} onSaved={(choice) => { if (choice.selection) choose(choice.selection); closePicker(); }} />
	{/if}
{/if}

<style>
	.choices { display: flex; flex-wrap: wrap; gap: var(--space-1); margin-top: var(--space-2); }
	/* Frames 60-62/69: borderless text pills with a secondary label. The compact height is ui/Button's small-control height, 28px, written in the spacing tokens because this file carries no raw px. */
	.choices button { min-height: calc(var(--space-3) * 2 + var(--space-1)); max-width: 100%; padding: 0 var(--space-3); border: 0; border-radius: var(--radius-sm); color: var(--text-secondary); background: transparent; font: inherit; font-size: var(--text-subhead); overflow-wrap: anywhere; cursor: pointer; }
	/* The frame's touch height, var(--touch-target): the app's phone breakpoint through its own isMobile store,
	   because a px literal here would be token debt, and any touch pointer, so an iPad in landscape taps 44px too. */
	.choices.touch button { min-height: var(--touch-target); }
	@media (pointer: coarse) { .choices button { min-height: var(--touch-target); } }
	.choices button { display: inline-flex; align-items: center; min-width: 0; }
	.short { display: flex; min-width: 0; white-space: nowrap; }
	.start { min-width: 0; overflow: hidden; }
	/* The chosen answer is the accent wash alone, not a ring around a filled box. */
	.choices button[aria-pressed='true'] { background: var(--accent-wash); color: var(--accent-text); }
	.note, .error { margin: var(--space-1) 0 0; font-size: var(--text-footnote); color: var(--text-secondary); }
	.error { color: var(--red-text); }
</style>
