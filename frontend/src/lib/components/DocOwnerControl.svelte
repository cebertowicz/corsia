<script lang="ts">
	import Popover from '$lib/components/ui/Popover.svelte';
	import AgentOptions from '$lib/components/reviews/AgentOptions.svelte';
	import MiddleName from '$lib/components/MiddleName.svelte';
	import { tick } from 'svelte';
	import { blockSlot } from '$lib/slotMotion';
	import { agentOptionIndex } from '$lib/components/reviews/agentOptionKeys';
	import { changeOwnership, readOwnership, OwnershipChangeError, type DocOwnership } from '$lib/api/docOwnership';

	type Role = 'owner' | 'supervisor';
	/** `inert`: the row is a remembered one drawn before the load answered; the server takes a pick with no check against what is shown, so no pick is offered yet. */
	let { artifactId, ownership, inert = false, onChange }: { artifactId: string; ownership: DocOwnership; inert?: boolean; onChange: (value: DocOwnership) => void } = $props();

	// Owner and Supervisor are two controls, each with its own picker; one picker is open at a time.
	let picker = $state<Role | null>(null);
	let anchor = $state<HTMLButtonElement | null>(null);
	let search = $state('');
	let active = $state(0);
	let saving = $state(false);
	let pending = $state<{ role: Role; id: string; name: string } | null>(null);
	let failed = $state<{ role: Role; message: string; list: string } | null>(null);
	let group = $state<HTMLElement>();
	let rowWidth = $state(0);
	// The picker spans the Details content row, and opens below both items even when they wrap.
	const rowRect = () => group?.parentElement?.getBoundingClientRect() ?? null;
	const bothItems = () => group?.getBoundingClientRect() ?? null;
	$effect(() => {
		const row = group?.parentElement;
		if (!row) return;
		const measure = () => { rowWidth = row.getBoundingClientRect().width; };
		measure();
		const observer = new ResizeObserver(measure);
		observer.observe(row);
		return () => observer.disconnect();
	});

	const ownerName = $derived(pending?.role === 'owner' ? pending.name : ownership.owner.label);
	const ownerId = $derived(pending?.role === 'owner' ? pending.id : ownership.owner.kind === 'person' ? 'user' : ownership.owner.id);
	// A paused supervisor keeps its name with the list's Paused mark; one that is gone reads "Not set".
	const supervisorId = $derived(pending?.role === 'supervisor' ? pending.id : ownership.supervisor?.id ?? null);
	const supervisorStatus = $derived(supervisorId ? (ownership.supervisor?.id === supervisorId ? ownership.supervisor.status : ownership.choices.find((choice) => choice.id === supervisorId)?.status) : undefined);
	const supervisorPaused = $derived(supervisorStatus === 'paused');
	const supervisorShown = $derived(!!supervisorId && (pending?.role === 'supervisor' || ownership.can_act || supervisorPaused));
	const supervisorName = $derived(pending?.role === 'supervisor' ? pending.name : supervisorShown ? ownership.supervisor?.name ?? 'Not set' : 'Not set');
	/** The choices a role's list shows, as one string: a failure is told only while the list still shows what it was drawn from. */
	function shownList(value: DocOwnership, role: Role) {
		const ids = value.choices.map((choice) => choice.id);
		if (role === 'supervisor') return ids.join(' ');
		return value.multi_person_refusal ? 'user' : ['user', ...(value.owner_choices ? ids.filter((id) => value.owner_choices?.includes(id)) : ids)].join(' ');
	}
	// A read that lands with other choices (the scope's lead or its agents changed) makes the failure's sentence untrue, so the row and the list stop telling it.
	const shownFailure = $derived(failed && failed.list === shownList(ownership, failed.role) ? failed : null);
	// One agent holding both roles reads as one item; its Owner picker can still hand the supervisor role to another agent.
	const merged = $derived(supervisorShown && !pending && !shownFailure && ownership.owner.kind === 'agent' && ownerId === supervisorId);

	const agents = $derived(ownership.choices.map((choice) => ({ id: choice.id, name: choice.name, responsibility: choice.responsibility ?? '', paused: choice.status === 'paused' })));
	// Every person may take ownership, including when another person is recorded. A document agents follow as instructions offers only the agents who may own it.
	const ownerAgents = $derived(ownership.owner_choices ? agents.filter((choice) => ownership.owner_choices?.includes(choice.id)) : agents);
	const ownerChoices = $derived([{ id: 'user', name: 'You', responsibility: '', paused: false }, ...(ownership.multi_person_refusal ? [] : ownerAgents)]);
	const options = $derived(picker === 'owner' ? ownerChoices : agents);
	const matches = $derived(options.filter((choice) => choice.name.toLowerCase().includes(search.trim().toLowerCase())));

	function open(role: Role, button: HTMLButtonElement) {
		if (picker === role) { picker = null; return; }
		anchor = button; picker = role; search = '';
		const list = role === 'owner' ? ownerChoices : agents;
		active = Math.max(0, list.findIndex((choice) => choice.id === (role === 'owner' ? ownerId : supervisorId)));
		const read = refresh(role, ++opened);
		reading = read;
		void read.finally(() => { if (reading === read) reading = null; });
	}
	// The open-time read still on its way; a pick made before it lands waits for it, so it is judged against the list the server sees.
	let reading: Promise<void> | null = null;
	let waiting = false;
	// The list is drawn from the load; the scope's lead or its agents may have changed since, so the server is asked again as the picker opens and the row and list redraw from its answer.
	let opened = 0;
	async function refresh(role: Role, seq: number) {
		const id = artifactId;
		let value: DocOwnership;
		try { value = await readOwnership(id); } catch { return; }
		// A picker closed or reopened, a pick begun, a row turned inert or another document shown since: the answer is for something no longer on screen.
		if (seq !== opened || picker !== role || saving || pending || inert || id !== artifactId) return;
		const highlighted = matches[Math.min(active, matches.length - 1)]?.id;
		onChange(value);
		await tick();
		if (seq !== opened || picker !== role) return;
		active = Math.max(0, matches.findIndex((choice) => choice.id === highlighted));
	}
	function close() { picker = null; }
	// A row turns inert whenever it waits on a load, a switch to another document or a reload of this one; a picker left open would offer a pick that choose() drops without a word.
	$effect(() => { if (inert) picker = null; });
	function restoreFocus() { void tick().then(() => (anchor?.isConnected ? anchor : null)?.focus()); }
	function keys(event: KeyboardEvent) {
		if (event.key === 'Enter' && matches.length) { event.preventDefault(); void choose(matches[Math.min(active, matches.length - 1)]); return; }
		const index = agentOptionIndex(event.key, active, matches.length);
		if (index !== undefined && index !== null) { event.preventDefault(); active = index; }
	}
	async function choose(picked: { id: string; name: string }) {
		const role = picker;
		if (!role || saving || inert || waiting) return;
		let choice = picked;
		if (reading) {
			const seq = opened;
			active = Math.max(0, matches.findIndex((item) => item.id === picked.id));
			waiting = true;
			try { await reading; } finally { waiting = false; }
			if (seq !== opened || picker !== role || saving || inert) return;
			// Gone from the redrawn list: the picker stays open on it, with nothing refused.
			const current = options.find((item) => item.id === picked.id);
			if (!current) return;
			choice = current;
		}
		picker = null;
		restoreFocus();
		if (choice.id === (role === 'owner' ? ownerId : supervisorId)
			&& !(role === 'owner' && choice.id === 'user' && !ownership.owner.recorded_viewer)) return;
		const settle = onChange; // what the row on screen does with the answer is fixed when the pick starts
		pending = { role, id: choice.id, name: choice.name };
		saving = true; failed = null;
		try {
			// Each pick sends only its own field; the server keeps the other as it is.
			settle(await changeOwnership(artifactId, role === 'owner' ? { owner: choice.id } : { supervisor: choice.id }));
		} catch (error) {
			const detail = error instanceof OwnershipChangeError && error.status < 500 ? error.detail : null;
			const now = error instanceof OwnershipChangeError && error.ownership ? error.ownership : ownership;
			failed = { role, list: shownList(now, role), message: !navigator.onLine ? `Couldn’t change the ${role} because you’re offline. Reconnect and try again.` : detail ?? `Couldn’t change the ${role}. Try again.` };
			// A refusal carries the document's ownership as it is now, so the list matches the sentence instead of offering the refused pick again.
			if (error instanceof OwnershipChangeError && error.ownership) settle(error.ownership);
		} finally { pending = null; saving = false; }
	}
	function saveNote(role: Role) { return pending?.role === role ? ', saving' : shownFailure?.role === role ? ', couldn’t change' : ''; }
	// The second Owner picker route: when one agent holds both roles, the merged item's picker offers the supervisor role separately.
	function pickSupervisor() { const button = anchor; picker = null; if (button) void tick().then(() => open('supervisor', button)); }
</script>

{#snippet status(role: Role)}
	{#if pending?.role === role}<span class="note-inline">Saving…</span>{:else if shownFailure?.role === role}<span class="failure">Couldn’t change</span>{/if}
{/snippet}
{#snippet chevron()}
	<svg class="chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
{/snippet}

<span bind:this={group} class="ownership" role="group" aria-label="Owner and supervisor">
	{#if merged}
		<button type="button" class="item" data-role="owner" aria-label={`Owner and supervisor: ${ownerName}${supervisorPaused ? ', paused' : ''}`} aria-haspopup="dialog" aria-expanded={picker !== null} disabled={inert} onclick={(event) => open('owner', event.currentTarget)}>
			<span class="label">Owner and supervisor:</span><span class="name"><MiddleName name={ownerName} /></span>{#if supervisorPaused}<span class="mark">Paused</span>{/if}{@render chevron()}
		</button>
	{:else}
		<button type="button" class="item" data-role="owner" aria-label={`Owner: ${ownerName}${saveNote('owner')}`} aria-haspopup="dialog" aria-expanded={picker === 'owner'} disabled={inert} onclick={(event) => open('owner', event.currentTarget)}>
			<span class="label">Owner:</span><span class="name" class:pending={pending?.role === 'owner'}><MiddleName name={ownerName} /></span>{@render status('owner')}{@render chevron()}
		</button>
		<button type="button" class="item" data-role="supervisor" aria-label={`Supervisor: ${supervisorName}${supervisorPaused ? ', paused' : ''}${saveNote('supervisor')}`} aria-haspopup="dialog" aria-expanded={picker === 'supervisor'} disabled={inert} onclick={(event) => open('supervisor', event.currentTarget)}>
			<span class="label">Supervisor:</span><span class="name" class:pending={pending?.role === 'supervisor'}><MiddleName name={supervisorName} /></span>{#if supervisorPaused}<span class="mark">Paused</span>{/if}{@render status('supervisor')}{@render chevron()}
		</button>
	{/if}
</span>

<Popover anchor={rowRect} avoidRect={bothItems} open={picker !== null} sideKey={picker} ariaLabel={picker === 'owner' ? 'Owner' : 'Supervisor'} initialFocus=".role-picker input" placement="bottom" width={`${rowWidth}px`} onClose={close} {restoreFocus} keepOpenOnPointer={(target) => target instanceof Node && !!group?.contains(target)}>
	{#if picker}
		{@const role = picker}
		<div class="role-picker" data-role={role}>
			<label for={`${role}-choice`}>{role === 'owner' ? 'Owner' : 'Supervisor'}</label>
			<input id={`${role}-choice`} role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls={`${role}-options`} aria-activedescendant={matches.length ? `${role}-options-option-${matches[Math.min(active, matches.length - 1)].id}` : undefined} aria-describedby={shownFailure?.role === role ? `${role}-error` : undefined} placeholder={role === 'owner' ? 'Search' : 'Search agents'} autocomplete="off" value={search} oninput={(event) => { search = event.currentTarget.value; active = 0; }} onkeydown={keys} />
			{#if options.length}<AgentOptions id={`${role}-options`} label={role === 'owner' ? 'Owners' : 'Supervisors'} {matches} active={Math.min(active, matches.length - 1)} {choose} compact rowMotion />{/if}
			{#if role === 'owner' && ownership.multi_person_refusal}<p class="note">{ownership.multi_person_refusal}</p>{/if}
			{#if ownership.scope === null}<p class="note">Couldn’t load the agents for this document. Reload the page to try again.</p>
			{:else if !options.length}<p class="note">There are no agents in this {ownership.scope} to choose from.</p>{/if}
			{#if shownFailure?.role === role}<p id={`${role}-error`} class="failure" role="status" in:blockSlot out:blockSlot>{shownFailure.message}</p>{/if}
			{#if role === 'supervisor' && supervisorPaused}<p class="note">This agent is paused. Comments wait until it resumes.</p>
			{:else if role === 'supervisor' && !supervisorShown}<p class="note">No one gets comments on this document.</p>{/if}
			{#if role === 'owner' && merged}<button type="button" class="link" onclick={pickSupervisor}>Choose a different supervisor</button>{/if}
		</div>
	{/if}
</Popover>

<style>
	/* Two items that wrap onto their own lines when the row is too narrow for both, instead of squeezing their names. */
	/* The row, not each item, steps left by the items' padding, so the labels line up with the text above on every wrapped line. */
	.ownership { display: flex; flex-wrap: wrap; align-items: center; column-gap: var(--space-2); row-gap: 0; min-width: 0; max-width: calc(100% + var(--space-2)); margin-left: calc(var(--space-2) * -1); }
	/* Each item is a ghost button like the toolbar's (.doc-tool): quiet at rest, filled on hover, with a chevron that says it opens. */
	.item { display: inline-flex; align-items: center; gap: var(--space-1); min-width: 0; max-width: 100%; border: 0; padding: calc(var(--space-1) / 2) var(--space-2); border-radius: var(--radius-sm); background: transparent; color: var(--text-secondary); font: inherit; text-align: left; cursor: pointer; white-space: nowrap; }
	.item:hover, .item[aria-expanded='true'] { background: var(--bg-tertiary); color: var(--text-primary); }
	.item:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
	.label { flex: none; }
	.name { min-width: 0; display: flex; color: var(--text-primary); }
	.chevron { flex: none; opacity: 0.7; }
	.mark { flex: none; color: var(--text-tertiary); font-size: var(--text-caption); }
	.pending { opacity: 0.65; }
	.note-inline { flex: none; color: var(--text-tertiary); }
	.failure { flex: none; color: var(--red-text); }
	@media (any-pointer: coarse) { .item { min-height: var(--touch-target); } }
	.role-picker { display: flex; flex-direction: column; gap: var(--space-1); padding: var(--space-3); }
	label { color: var(--text-secondary); font-size: var(--text-footnote); }
	input { box-sizing: border-box; width: 100%; min-width: 0; min-height: var(--touch-target); padding: var(--space-2); color: var(--text-primary); background: var(--bg-primary); border: 1px solid var(--border); border-radius: var(--radius-sm); font: inherit; }
	p { margin: 0; font-size: var(--text-footnote); }
	p.note { color: var(--text-secondary); }
	.link { align-self: flex-start; min-height: var(--touch-target); border: 0; padding: 0; background: none; color: var(--accent); font: inherit; font-size: var(--text-footnote); cursor: pointer; }
</style>
