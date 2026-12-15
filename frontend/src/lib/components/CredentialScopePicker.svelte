<script lang="ts">
	import { onMount } from 'svelte';
	import { Button, Modal } from '$lib/components/ui';
	import ProjectReachChoice from './ProjectReachChoice.svelte';
	import { loadCredentialChoice, loadScopeOptions, saveCredentialChoice, type CredentialChoice, type CredentialKind, type CredentialSelection, type ScopeAgent, type ScopeOptions, type ScopeProject } from '$lib/api/credentialScope';

	let { kind, id, name, site = '', provisional, onClose, onSaved }: { kind: CredentialKind; id: string; name: string; site?: string; provisional?: { selection: CredentialSelection; options: ScopeOptions; expandProject?: string }; onClose: () => void; onSaved: (choice: CredentialChoice, options: ScopeOptions) => void } = $props();
	let choice = $state<CredentialChoice | null>(null);
	let options = $state<ScopeOptions>({ projects: [], agents: [], hidden_matched_agents: [] });
	let everyone = $state(false);
	let selectedProjects = $state(new Set<string>());
	let selectedAgents = $state(new Set<string>());
	let outside = $state(false);
	let expanded = $state(new Set<string>());
	let search = $state('');
	let loading = $state(true);
	let saving = $state(false);
	let error = $state('');

	async function load() {
		loading = true;
		error = '';
		try {
			const current = provisional ? { selection: provisional.selection, revision: 0 } : await loadCredentialChoice(kind, id);
			const catalog = provisional ? provisional.options : await loadScopeOptions(kind, id);
			if (provisional?.expandProject) expanded = new Set([provisional.expandProject]);
			choice = current;
			options = catalog;
			everyone = current.selection?.everyone ?? false;
			selectedProjects = new Set(current.selection?.projects ?? []);
			selectedAgents = new Set(current.selection?.agents ?? []);
			outside = current.selection?.outside ?? false;
			return true;
		} catch (cause) {
			choice = null;
			error = cause instanceof Error ? cause.message : 'Couldn’t load this choice. Try again.';
			return false;
		} finally { loading = false; }
	}
	onMount(load);

	const selection = $derived<CredentialSelection>(everyone
		? { everyone: true, projects: [], outside: false, agents: [] }
		: { everyone: false, projects: [...selectedProjects], outside, agents: [...selectedAgents] });
	const query = $derived(search.trim().toLocaleLowerCase());
	const activeProjects = $derived(options.projects.filter((project) => project.status === 'active'));
	const inactiveProjects = $derived(options.projects.filter((project) => project.status !== 'active'));
	function agentsFor(projectId: string | null): ScopeAgent[] {
		return options.agents.filter((agent) => agent.project_id === projectId);
	}
	function visibleProject(project: ScopeProject): boolean {
		return !query || project.name.toLocaleLowerCase().includes(query) || agentsFor(project.id).some((agent) => agent.title.toLocaleLowerCase().includes(query));
	}
	function visibleAgent(agent: ScopeAgent, projectName: string): boolean {
		return !query || projectName.toLocaleLowerCase().includes(query) || agent.title.toLocaleLowerCase().includes(query);
	}
	function toggle(set: Set<string>, id: string): Set<string> {
		const next = new Set(set);
		if (next.has(id)) next.delete(id); else next.add(id);
		return next;
	}
	function matches(value: CredentialSelection | null, agent: Pick<ScopeAgent, 'id' | 'project_id'>): boolean {
		return !!value && (value.everyone || value.agents.includes(agent.id) ||
			(agent.project_id === null ? value.outside : value.projects.includes(agent.project_id)));
	}
	const losses = $derived.by(() => {
		if (provisional || !choice?.selection) return [];
		const names = options.agents.filter((agent) => matches(choice!.selection, agent) && !matches(selection, agent)).map((agent) => agent.title);
		if (!selection.everyone) {
			for (const project of options.projects) {
				if ((choice.selection.everyone || choice.selection.projects.includes(project.id)) && !selection.projects.includes(project.id)) {
					names.push(`future agents in ${project.name}`);
				}
			}
			if ((choice.selection.everyone || choice.selection.outside) && !selection.outside) names.push('future agents outside projects');
			if (choice.selection.everyone) names.push('new projects');
		}
		return names;
	});
	const removesAgent = $derived(!provisional && !!choice?.selection && ((choice.selection.everyone && !selection.everyone) ||
		[...options.agents, ...options.hidden_matched_agents].some((agent) => matches(choice!.selection, agent) && !matches(selection, agent))));
	const summary = $derived.by(() => {
		if (everyone) return 'Everyone';
		const names = [
			...options.projects.filter((project) => selectedProjects.has(project.id)).map((project) => project.name),
			...(outside ? ['Workspace chats'] : []),
			...options.agents.filter((agent) => selectedAgents.has(agent.id) && !(agent.project_id ? selectedProjects.has(agent.project_id) : outside)).map((agent) => agent.title),
		];
		if (!names.length) return choice?.selection === null ? 'Not chosen: agents ask you for approval to fill each time.' : "No one: agents ask you for approval to fill each time; scripts and commands can’t use it.";
		return names.length <= 3 ? names.join(', ') : `${names.length} selected`;
	});
	function close() { if (!saving) onClose(); }
	async function save() {
		if (!choice || saving) return;
		saving = true;
		error = '';
		try {
			const result = provisional ? { selection, revision: 0 } : await saveCredentialChoice(kind, id, { selection, revision: choice.revision, signs_out: kind === 'login' && removesAgent });
			onSaved(result, options);
		}
		catch (cause) {
			error = cause instanceof Error ? cause.message : 'Couldn’t save this choice. Try again.';
		}
		finally { saving = false; }
	}
</script>

<Modal title={`Who can use ${name}`} size="sm" opaque onClose={close}>
	{#if loading}<p class="note" role="status">Loading…</p>
	{:else if !choice}
		<p class="error" role="alert">{error}</p>
		<Button variant="ghost" onclick={load}>Retry</Button>
	{:else}
		<div class="picker">
			<input class="search" type="search" aria-label="Search agents and projects" placeholder="Search agents and projects" bind:value={search} />
			<label class="row"><input type="checkbox" checked={everyone} onchange={() => everyone = !everyone} /><span>Everyone</span></label>
			{#if inactiveProjects.some(visibleProject)}
				<p class="heading">Not active</p>
				{#each inactiveProjects.filter(visibleProject) as project (project.id)}
					<ProjectReachChoice name={project.name} archived checked={everyone || selectedProjects.has(project.id)} disabled={everyone || !choice.selection?.projects.includes(project.id)} onchange={() => selectedProjects = toggle(selectedProjects, project.id)} />
					{#each agentsFor(project.id).filter((agent) => choice?.selection?.agents.includes(agent.id) && visibleAgent(agent, project.name)) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || selectedProjects.has(project.id) || selectedAgents.has(agent.id)} disabled={everyone || selectedProjects.has(project.id)} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/each}
			{/if}
			{#if inactiveProjects.length}<p class="heading">Projects</p>{/if}
			{#each activeProjects.filter(visibleProject) as project (project.id)}
				<div class="group-row">
					<ProjectReachChoice name={project.name} checked={everyone || selectedProjects.has(project.id)} disabled={everyone} onchange={() => selectedProjects = toggle(selectedProjects, project.id)} />
					<button class="expand" type="button" aria-label={`${expanded.has(project.id) ? 'Collapse' : 'Expand'} ${project.name}`} aria-expanded={expanded.has(project.id) || !!query} onclick={() => expanded = toggle(expanded, project.id)}>{expanded.has(project.id) || query ? '⌄' : '›'}</button>
				</div>
				{#if expanded.has(project.id) || query}
					{#each agentsFor(project.id).filter((agent) => visibleAgent(agent, project.name)) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || selectedProjects.has(project.id) || selectedAgents.has(agent.id)} disabled={everyone || selectedProjects.has(project.id) || (!agent.active && !choice.selection?.agents.includes(agent.id))} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/if}
			{/each}
			{#if !query || 'outside projects'.includes(query) || agentsFor(null).some((agent) => agent.title.toLocaleLowerCase().includes(query))}
				<div class="group-row">
					<label class="row"><input type="checkbox" checked={everyone || outside} disabled={everyone} onchange={() => outside = !outside} /><span>Workspace chats</span></label>
					<button class="expand" type="button" aria-label={`${expanded.has('outside') ? 'Collapse' : 'Expand'} Workspace chats`} aria-expanded={expanded.has('outside') || !!query} onclick={() => expanded = toggle(expanded, 'outside')}>{expanded.has('outside') || query ? '⌄' : '›'}</button>
				</div>
				{#if expanded.has('outside') || query}
					{#each agentsFor(null).filter((agent) => visibleAgent(agent, 'Workspace chats')) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || outside || selectedAgents.has(agent.id)} disabled={everyone || outside || (!agent.active && !choice.selection?.agents.includes(agent.id))} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/if}
			{/if}
		</div>
	{/if}
	{#snippet foot()}
		<div class="foot-content">
			{#if choice && error}<p class="error" role="alert">{error}</p>{/if}
			{#if losses.length}<p class="note" role="status">Access will be removed from {losses.join(', ')}.</p>{/if}
			{#if kind === 'login' && removesAgent}<p class="note" role="status">Saving signs the shared browser out of {site}.</p>{/if}
			<div class="foot"><span class="note">{choice ? summary : ''}</span><div class="actions"><Button variant="ghost" onclick={close} disabled={saving}>Cancel</Button><Button variant="primary" onclick={save} disabled={!choice || loading} loading={saving}>{provisional ? 'Done' : 'Save'}</Button></div></div>
		</div>
	{/snippet}
</Modal>

<style>
	.picker { display: grid; gap: var(--space-2); }
	.search { width: 100%; box-sizing: border-box; padding: var(--space-2); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); color: var(--text-primary); background: var(--bg-primary); font: inherit; }
	.row { display: flex; align-items: center; gap: var(--space-3); min-width: 0; min-height: var(--touch-target); color: var(--text-primary); }
	.row input { accent-color: var(--accent); flex: none; }
	.row span { overflow-wrap: anywhere; }
	.row:has(input:disabled) { color: var(--text-tertiary); }
	.child { padding-left: var(--space-6); }
	.group-row { display: flex; justify-content: space-between; align-items: center; }
	.group-row .row { flex: 1; }
	.expand { border: 0; background: transparent; color: var(--text-secondary); min-width: var(--touch-target); min-height: var(--touch-target); cursor: pointer; }
	.heading, .note { margin: 0; color: var(--text-tertiary); font-size: var(--text-caption); }
	.error { margin: 0; color: var(--red-text); font-size: var(--text-footnote); }
	.foot-content { display: grid; width: 100%; gap: var(--space-2); }
	.foot { display: flex; width: 100%; align-items: center; justify-content: space-between; gap: var(--space-3); }
	.actions { display: flex; align-items: center; gap: var(--space-2); flex: none; }
</style>
