<script lang="ts">
	import { onMount } from 'svelte';
	import { Button, Modal } from '$lib/components/ui';
	import ProjectReachChoice from './ProjectReachChoice.svelte';
	import { loadCredentialChoice, loadScopeOptions, saveCredentialChoice, type AppKeyReach, type CredentialChoice, type CredentialKind, type CredentialSelection, type ScopeAgent, type ScopeOptions, type ScopeProject } from '$lib/api/credentialScope';

	let { kind, id, name, appReach = null, appProjects = [], onClose, onSaved }: { kind: CredentialKind; id: string; name: string; appReach?: AppKeyReach | null; appProjects?: ScopeProject[]; onClose: () => void; onSaved: (choice: CredentialChoice, options: ScopeOptions) => void } = $props();
	let choice = $state<CredentialChoice | null>(null);
	let options = $state<ScopeOptions>({ projects: [], agents: [] });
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
			if (appReach) {
				const selection = { everyone: appReach.reach.mode === 'all', projects: appReach.reach.project_ids, outside: appReach.reach.outside_projects, agents: [] };
				choice = { selection, revision: appReach.revision };
				options = { projects: appProjects.filter((project) => project.status === 'active' || selection.projects.includes(project.id)), agents: [] };
				everyone = selection.everyone;
				selectedProjects = new Set(selection.projects);
				outside = selection.outside;
				return;
			}
			const current = await loadCredentialChoice(kind, id);
			const catalog = await loadScopeOptions(kind, id);
			choice = current;
			options = catalog;
			everyone = current.selection?.everyone ?? false;
			selectedProjects = new Set(current.selection?.projects ?? []);
			selectedAgents = new Set(current.selection?.agents ?? []);
			outside = current.selection?.outside ?? false;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : 'Couldn’t load this choice. Try again.';
		} finally { loading = false; }
	}
	onMount(load);

	const selection = $derived<CredentialSelection>(everyone
		? { everyone: true, projects: [], outside: false, agents: [] }
		: { everyone: false, projects: [...selectedProjects], outside, agents: [...selectedAgents] });
	const query = $derived(search.trim().toLocaleLowerCase());
	const unknownProjects = $derived([...selectedProjects].filter((id) => !options.projects.some((project) => project.id === id)).length);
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
	function matches(value: CredentialSelection | null, agent: ScopeAgent): boolean {
		return !!value && (value.everyone || value.agents.includes(agent.id) ||
			(agent.project_id === null ? value.outside : value.projects.includes(agent.project_id)));
	}
	const losses = $derived.by(() => {
		if (!choice?.selection) return [];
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
	const summary = $derived.by(() => {
		if (everyone) return 'Everyone';
		const names = [
			...options.projects.filter((project) => selectedProjects.has(project.id)).map((project) => project.name),
			...(outside ? ['Outside projects'] : []),
			...options.agents.filter((agent) => selectedAgents.has(agent.id) && !(agent.project_id ? selectedProjects.has(agent.project_id) : outside)).map((agent) => agent.title),
		];
		if (appReach && unknownProjects) names.push(`${unknownProjects} more`);
		if (!names.length) return choice?.selection === null ? 'Not chosen: agents ask you each time.' : 'No one can use it.';
		return names.length <= 3 ? names.join(', ') : `${names.length} selected`;
	});
	function close() { if (!saving) onClose(); }
	async function save() {
		if (appReach || !choice || saving) return;
		saving = true;
		error = '';
		try { onSaved(await saveCredentialChoice(kind, id, { selection, revision: choice.revision }), options); }
		catch (cause) { error = cause instanceof Error ? cause.message : 'Couldn’t save this choice. Try again.'; }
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
			{#if appReach}<p class="note">Change where it works in Connected apps.</p>{/if}
			<input class="search" type="search" aria-label={appReach ? 'Search projects' : 'Search agents and projects'} placeholder={appReach ? 'Search projects' : 'Search agents and projects'} bind:value={search} />
			<label class="row"><input type="checkbox" checked={everyone} disabled={!!appReach} onchange={() => everyone = !everyone} /><span>Everyone</span></label>
			{#if inactiveProjects.some(visibleProject)}
				<p class="heading">Not active</p>
				{#each inactiveProjects.filter(visibleProject) as project (project.id)}
					<ProjectReachChoice name={project.name} archived checked={everyone || selectedProjects.has(project.id)} disabled={!!appReach || everyone || !choice.selection?.projects.includes(project.id)} onchange={() => selectedProjects = toggle(selectedProjects, project.id)} />
					{#each agentsFor(project.id).filter((agent) => choice?.selection?.agents.includes(agent.id) && visibleAgent(agent, project.name)) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || selectedProjects.has(project.id) || selectedAgents.has(agent.id)} disabled={everyone || selectedProjects.has(project.id)} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/each}
			{/if}
			{#if inactiveProjects.length}<p class="heading">Projects</p>{/if}
			{#each activeProjects.filter(visibleProject) as project (project.id)}
				<div class="group-row">
					<ProjectReachChoice name={project.name} checked={everyone || selectedProjects.has(project.id)} disabled={!!appReach || everyone} onchange={() => selectedProjects = toggle(selectedProjects, project.id)} />
					{#if !appReach}<button class="expand" type="button" aria-label={`${expanded.has(project.id) ? 'Collapse' : 'Expand'} ${project.name}`} aria-expanded={expanded.has(project.id) || !!query} onclick={() => expanded = toggle(expanded, project.id)}>{expanded.has(project.id) || query ? '⌄' : '›'}</button>{/if}
				</div>
				{#if expanded.has(project.id) || query}
					{#each agentsFor(project.id).filter((agent) => visibleAgent(agent, project.name)) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || selectedProjects.has(project.id) || selectedAgents.has(agent.id)} disabled={everyone || selectedProjects.has(project.id) || (!agent.active && !choice.selection?.agents.includes(agent.id))} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/if}
			{/each}
			{#if !query || 'outside projects'.includes(query) || agentsFor(null).some((agent) => agent.title.toLocaleLowerCase().includes(query))}
				<div class="group-row">
					<label class="row"><input type="checkbox" checked={everyone || outside} disabled={!!appReach || everyone} onchange={() => outside = !outside} /><span>Outside projects</span></label>
					{#if !appReach}<button class="expand" type="button" aria-label={`${expanded.has('outside') ? 'Collapse' : 'Expand'} Outside projects`} aria-expanded={expanded.has('outside') || !!query} onclick={() => expanded = toggle(expanded, 'outside')}>{expanded.has('outside') || query ? '⌄' : '›'}</button>{/if}
				</div>
				{#if expanded.has('outside') || query}
					{#each agentsFor(null).filter((agent) => visibleAgent(agent, 'Outside projects')) as agent (agent.id)}
						<label class="row child"><input type="checkbox" checked={everyone || outside || selectedAgents.has(agent.id)} disabled={everyone || outside || (!agent.active && !choice.selection?.agents.includes(agent.id))} onchange={() => selectedAgents = toggle(selectedAgents, agent.id)} /><span>{agent.title}</span></label>
					{/each}
				{/if}
			{/if}
			{#if appReach && unknownProjects}<p class="note">{unknownProjects} more</p>{/if}
			{#if losses.length}<p class="note" role="status">Access will be removed from {losses.join(', ')}.</p>{/if}
			{#if error}<p class="error" role="alert">{error}</p>{/if}
		</div>
	{/if}
	{#snippet foot()}
		<div class="foot"><span class="note">{choice ? summary : ''}</span><div class="actions">{#if appReach}<Button variant="ghost" onclick={close}>Close</Button>{:else}<Button variant="ghost" onclick={close} disabled={saving}>Cancel</Button><Button variant="primary" onclick={save} disabled={!choice || loading} loading={saving}>Save</Button>{/if}</div></div>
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
	.foot { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); }
	.actions { display: flex; align-items: center; gap: var(--space-2); flex: none; }
</style>
