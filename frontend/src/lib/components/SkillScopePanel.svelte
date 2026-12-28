<script lang="ts">
	import { keepTyped } from '$lib/actions/keepTyped';
	import { openArtifactAndShowThread } from '$lib/openArtifactInThread';
	import { Button } from '$lib/components/ui';
	import SettingsRow from './SettingsRow.svelte';
	import { createSkill, fetchSkills, type SkillRow, type SkillScope } from '$lib/api/skills';
	import { createScopeDocumentHome } from '$lib/scopeDocumentHome.svelte';

	let {
		scope,
		scopeLabel,
		inheritanceHint,
		projectId = null,
		threadId = null,
		onBrowseSkills,
		onOpenSkill,
		heading = true,
	}: {
		scope: SkillScope;
		scopeLabel: string;
		inheritanceHint: string;
		projectId?: string | null;
		threadId?: string | null;
		onBrowseSkills?: () => void;
		onOpenSkill?: () => void;
		/** Settings names the level in its own section label. */
		heading?: boolean;
	} = $props();

	/** Null until a load answers: the panel doesn't know yet, so it states no count and no "none". */
	let rows = $state<SkillRow[] | null>(null);
	let loading = $state(false);
	let error = $state('');
	let loadedKey = $state('');
	/** The running read of each chat's or project's list: one at a time, joined by whoever comes back to it. `made` holds skills saved meanwhile. */
	const reads = new Map<string, { answer: Promise<SkillRow[]>; made: SkillRow[] }>();
	let createOpen = $state(false);
	let newName = $state('');
	let newDescription = $state('');
	let creating = $state(false);

	// With no thread on screen (Settings opened from Activity) a skill opens beside its scope's own thread.
	const home = createScopeDocumentHome(() => (scope === 'project' ? projectId : null), () => threadId);

	const known = $derived(rows ?? []);
	const invalidRows = $derived(known.filter((row) => row.status === 'error'));
	const validRows = $derived(known.filter((row) => row.status !== 'error'));
	const countLabel = $derived(`${known.length} local ${known.length === 1 ? 'skill' : 'skills'}`);
	const invalidLabel = $derived(
		invalidRows.length ? `${invalidRows.length} invalid` : 'No invalid skills',
	);

	$effect(() => {
		const key = `${scope}:${projectId ?? ''}:${threadId ?? ''}`;
		if (key === loadedKey) return;
		loadedKey = key;
		rows = null;
		error = '';
		loading = false;
		void load();
	});

	/** The list with each saved skill in it once, whether or not the list was read after the save. */
	function withSaved(list: SkillRow[], saved: SkillRow[]): SkillRow[] {
		if (!saved.length) return list;
		const others = list.filter((row) => !saved.some((made) => made.path === row.path));
		return [...others, ...saved].sort((a, b) => a.name.localeCompare(b.name));
	}

	function read(key: string): Promise<SkillRow[]> {
		const running = reads.get(key);
		if (running) return running.answer;
		const made: SkillRow[] = [];
		const ask = async () => {
			try {
				const data = await fetchSkills({ scope, projectId, threadId });
				return withSaved(Array.isArray(data.skills) ? data.skills : [], made);
			} finally {
				reads.delete(key);
			}
		};
		const answer = ask();
		reads.set(key, { answer, made });
		return answer;
	}

	async function load() {
		const key = loadedKey; // an answer for a chat the panel has left changes nothing
		if ((scope === 'project' && !projectId) || (scope === 'thread' && !threadId)) {
			rows = [];
			return;
		}
		loading = true;
		error = '';
		try {
			const skills = await read(key);
			if (key === loadedKey) rows = skills;
		} catch (exc) {
			if (key === loadedKey) error = exc instanceof Error ? exc.message : 'Couldn’t load skills';
		} finally {
			if (key === loadedKey) loading = false;
		}
	}

	function displayName(path: string): string {
		return path.split(/[\\/]/).filter(Boolean).at(-2) ?? path;
	}

	// A skill file is editable and commentable, so it opens as a tab in a thread
	// (this panel's thread when it has one, else the active thread, else its scope's
	// thread) rather than in a standalone editor with nowhere for its comments to go.
	function openSkill(row: SkillRow) {
		const opened = openArtifactAndShowThread(
			{ path: row.path, title: row.name || displayName(row.path) },
			threadId,
			home.thread,
		);
		if (opened) onOpenSkill?.();
	}

	async function create() {
		if (creating || !newName.trim() || !newDescription.trim()) return;
		creating = true;
		error = '';
		const key = loadedKey;
		try {
			const row = await createSkill({
				scope,
				name: newName.trim(),
				description: newDescription.trim(),
				projectId,
				threadId,
			});
			// The skill joins the list of the chat it was made in: the rows on screen, and a read still on its way.
			reads.get(key)?.made.push(row);
			if (key === loadedKey && rows) rows = withSaved(rows, [row]);
			else if (key === loadedKey) void load(); // the rest isn't known: this one alone would miscount it
			newName = '';
			newDescription = '';
			createOpen = false;
			openSkill(row);
		} catch (exc) {
			error = exc instanceof Error ? exc.message : 'Couldn’t create skill';
		} finally {
			creating = false;
		}
	}
</script>

<div class="skills-panel">
	{#if heading}<div class="skills-scope">Managing skills for {scopeLabel}</div>{/if}
	<p class="skills-summary">
		{#if rows}{countLabel}<span class="sep" aria-hidden="true">{' · '}</span><span class:bad={invalidRows.length > 0}>{invalidLabel}</span>{/if}
	</p>
	<p class="skills-hint">{inheritanceHint}</p>

	{#if error}
		<p class="skills-error" role="alert">{error}</p>
	{/if}

	{#if loading}
		<div class="skills-empty">Loading skills...</div>
	{:else if rows?.length === 0}
		<div class="skills-empty">No skills saved yet.</div>
	{:else if rows}
		<div class="skills-list">
			{#each validRows as row (row.path)}
				<SettingsRow name={row.name} sub={row.description ?? ''} onOpen={home.canOpen ? () => openSkill(row) : undefined} />
			{/each}
			{#each invalidRows as row (row.path)}
				<SettingsRow name={row.name} sub={`Omitted: ${row.errors.join(', ')}`} subTone="failed" onOpen={home.canOpen ? () => openSkill(row) : undefined} />
			{/each}
		</div>
		{#if home.unavailable}<p class="skills-empty">Open a chat to view this.</p>{/if}
		{#if home.failed}
			<p class="skills-error" role="alert">Couldn’t find where to open these. <Button size="sm" variant="ghost" onclick={home.retry}>Retry</Button></p>
		{/if}
	{/if}

	<div class="skills-actions">
		<Button size="sm" variant="ghost" disabled={loading} onclick={() => onBrowseSkills?.()}>Browse</Button>
		<Button size="sm" variant="ghost" disabled={loading || creating} onclick={() => (createOpen = !createOpen)}>{createOpen ? 'Cancel' : 'Create skill'}</Button>
		<Button size="sm" variant="ghost" disabled={loading} onclick={load}>Refresh</Button>
	</div>

	{#if createOpen}
		<div class="skill-create">
			<input
				bind:value={newName}
				placeholder="skill-name"
				aria-label="New skill name"
				onkeydown={(event) => { if (event.key === 'Enter') void create(); }}
			/>
			<input use:keepTyped
				bind:value={newDescription}
				placeholder="Use when..."
				aria-label="New skill description"
				onkeydown={(event) => { if (event.key === 'Enter') void create(); }}
			/>
			<Button size="sm" disabled={creating || !newName.trim() || !newDescription.trim()} onclick={create}>
				{creating ? 'Creating...' : 'Create'}
			</Button>
		</div>
	{/if}
</div>

<style>
	.skills-panel { display: flex; flex-direction: column; gap: var(--space-2); }
	/* Text starts where a row's label does. */
	.skills-scope, .skills-summary, .skills-hint, .skills-empty, .skills-error { padding: 0 var(--space-2); }
	.skills-scope { color: var(--text-tertiary); font-size: var(--text-footnote); font-weight: var(--fw-semibold); }
	.skills-summary, .skills-hint, .skills-empty, .skills-error { margin: 0; font-size: var(--text-caption); color: var(--text-tertiary); }
	/* Keeps its line while the count isn't known, so the panels below don't move when it is. */
	.skills-summary { min-height: 1lh; }
	.skills-summary .bad, .skills-error { color: var(--red-text); }
	.skills-list { display: flex; flex-direction: column; }
	/* Settings action labels share the group label's row-text edge without changing Button globally. */
	.skills-actions { display: flex; flex-wrap: wrap; gap: var(--space-1); padding-left: var(--space-2); margin-left: calc(-1 * var(--button-pad-x-sm)); }
	.skill-create { display: grid; grid-template-columns: minmax(0, 0.8fr) minmax(0, 1.4fr) auto; gap: var(--space-2); }
	.skill-create input {
		min-width: 0;
		font: inherit; font-size: var(--text-subhead);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-sm); border: 1px solid var(--border);
		background: var(--bg-primary); color: var(--text-primary);
	}
	@media (max-width: 640px) {
		.skill-create { grid-template-columns: minmax(0, 1fr); }
	}
</style>
