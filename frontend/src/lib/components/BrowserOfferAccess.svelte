<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { Button, Field } from '$lib/components/ui';
	import CredentialScopePicker from './CredentialScopePicker.svelte';
	import { loadOfferOptions, type OfferOptions } from '$lib/api/savedLoginOffer';
	import { scopeSummary, type CredentialSelection, type ScopeOptions } from '$lib/api/credentialScope';
	import { shortenMiddle } from '$lib/browserSaveOfferText';

	let { threadId, domain, onChange }: { threadId: string; domain: string; onChange: (selection: CredentialSelection | null, options: ScopeOptions | null) => void } = $props();
	let data = $state<OfferOptions | null>(null);
	let selection = $state<CredentialSelection | null>(null);
	let error = $state('');
	let loading = $state(true);
	let picker = $state(false);
	let select = $state<HTMLSelectElement | undefined>();
	let alive = true;
	const instanceId = $props.id();
	const fieldId = `offer-access-${instanceId}`;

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
	function closePicker() { picker = false; void tick().then(() => select?.focus()); }
	const empty = (): CredentialSelection => ({ everyone: false, projects: [], outside: false, agents: [] });
	const only = $derived(!!data?.agent && !!selection && !selection.everyone && !selection.outside && !selection.projects.length && selection.agents.length === 1 && selection.agents[0] === data.agent.id);
	const local = $derived(!!data?.agent && !!selection && !selection.everyone && !selection.agents.length && (data.agent.project_id === null ? selection.outside && !selection.projects.length : !selection.outside && selection.projects.length === 1 && selection.projects[0] === data.agent.project_id));
	const project = $derived(data?.options.projects.find((item) => item.id === data?.agent?.project_id));
	const names = $derived({ project_names: Object.fromEntries((data?.options.projects ?? []).map((item) => [item.id, item.name])), agent_names: Object.fromEntries((data?.options.agents ?? []).map((item) => [item.id, item.title])) });
	const summary = $derived(selection ? scopeSummary({ selection, revision: 0 }, names) : '');
	const customCount = $derived(selection ? selection.projects.length + selection.agents.length + Number(selection.outside) : 0);
	const custom = $derived(!!selection && !only && !local && !selection.everyone && customCount > 0);
	const value = $derived(only ? 'only' : local ? 'local' : selection?.everyone ? 'everyone' : custom ? 'custom' : '');
	const effect = $derived(!selection || summary === 'No one' ? 'Not chosen: agents ask you for approval to fill each time.' : only ? `Only ${data?.agent?.title} and the workers it starts.` : local ? (data?.agent?.project_id === null ? 'Chats in Workspace, not in a project.' : `Agents and chats in ${project?.name}.`) : selection.everyone ? 'Every agent and every chat.' : summary);

	function pick(event: Event) {
		const input = event.currentTarget as HTMLSelectElement;
		if (input.value === 'choose') { input.value = value; picker = true; return; }
		if (input.value === 'only' && data?.agent) choose({ ...empty(), agents: [data.agent.id] });
		if (input.value === 'local' && data?.agent) choose(data.agent.project_id === null ? { ...empty(), outside: true } : { ...empty(), projects: [data.agent.project_id] });
		if (input.value === 'everyone') choose({ ...empty(), everyone: true });
	}
</script>

{#if loading}
	<p class="note" role="status">Loading…</p>
{:else if error}
	<p class="error" role="alert">{error}</p>
	<Button variant="ghost" size="sm" onclick={load}>Retry</Button>
{:else if data && selection}
	<div class="access-row">
		<span aria-hidden="true">Who can use it</span>
		<Field variant="nested" layout="stacked" hideLabel label="Who can use it" labelFor={fieldId}>
			<select id={fieldId} bind:this={select} value={value} onchange={pick}>
				{#if value === ''}<option value="" disabled>Not chosen</option>{/if}
				{#if data.agent?.active}
					<option value="only" title={`Only ${data.agent.title}`} aria-label={`Only ${data.agent.title}`}>Only {shortenMiddle(data.agent.title, 20)}</option>
				{/if}
				{#if project}
					<option value="local" title={`Agents in ${project.name}`} aria-label={`Agents in ${project.name}`}>Agents in {shortenMiddle(project.name, 16)}</option>
				{:else if data.agent?.active && data.agent.project_id === null}
					<option value="local">Workspace chats</option>
				{/if}
				<option value="everyone">Everyone</option>
				{#if custom}<option value="custom">{customCount} chosen</option>{/if}
				<option value="choose">Choose…</option>
			</select>
		</Field>
	</div>
	<p class="note">{effect}</p>
	{#if picker}
		<CredentialScopePicker kind="login" id="" name={`the ${domain} login`} provisional={{ selection, options: data.options, expandProject: data.agent?.project_id ?? undefined }} onClose={closePicker} onSaved={(choice) => { if (choice.selection) choose(choice.selection); closePicker(); }} />
	{/if}
{/if}

<style>
	.access-row { display: grid; grid-template-columns: max-content minmax(0, 1fr); align-items: center; gap: var(--space-3); margin-top: var(--space-2); font-size: var(--text-subhead); color: var(--text-secondary); }
	.access-row :global(.field) { min-width: 0; }
	.access-row select { text-overflow: ellipsis; white-space: nowrap; }
	.note, .error { margin: var(--space-1) 0 0; font-size: var(--text-footnote); color: var(--text-secondary); }
	.error { color: var(--red-text); }
</style>
