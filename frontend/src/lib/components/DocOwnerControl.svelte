<script lang="ts">
	import Popover from '$lib/components/ui/Popover.svelte';
	import AgentOptions from '$lib/components/reviews/AgentOptions.svelte';
	import MiddleName from '$lib/components/MiddleName.svelte';
	import { tick, untrack } from 'svelte';
	import { blockSlot, popoverArriving } from '$lib/slotMotion';
	import { agentOptionIndex } from '$lib/components/reviews/agentOptionKeys';
	import { changeOwnership, readOwnership, OwnershipChangeError, type DocOwnership } from '$lib/api/docOwnership';

	type Role = 'owner' | 'supervisor';
	/** `inert`: the row is a remembered one drawn before the load answered; the server takes a pick with no check against what is shown, so no pick is offered yet. */
	let { artifactId, ownership, inert = false, onChange }: { artifactId: string; ownership: DocOwnership; inert?: boolean; onChange: (value: DocOwnership) => void } = $props();

	// Owner and Supervisor are two controls, each with its own picker; one picker is open at a time.
	let picker = $state<Role | null>(null);
	let anchor = $state<HTMLButtonElement | null>(null);
	let anchorRole: Role = 'owner';
	let search = $state('');
	let active = $state(0);
	// The press is the commitment and each item holds its own last press until it lands or fails, whether a read or a send is on its way.
	// It keeps the row's settler as it was when pressed: a pick sent after another document is opened hands its answer to its own document.
	type Wanted = { id: string; name: string; settle: (value: DocOwnership) => void };
	let wanted = $state.raw<Record<Role, Wanted | null>>({ owner: null, supervisor: null });
	let sending = $state.raw<Record<Role, boolean>>({ owner: false, supervisor: false });
	let failed = $state.raw<Record<Role, { message: string; list: string } | null>>({ owner: null, supervisor: null });
	const want = (role: Role, value: Wanted | null) => { wanted = { ...wanted, [role]: value }; };
	const fail = (role: Role, value: { message: string; list: string } | null) => { failed = { ...failed, [role]: value }; };
	const anySending = () => sending.owner || sending.supervisor;
	// Rows move only for a list the read redrew; opening and typing are cuts, as in the mention and review pickers.
	let rowMotion = $state(false);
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

	const ownerName = $derived(wanted.owner ? wanted.owner.name : ownership.owner.label);
	const ownerId = $derived(wanted.owner ? wanted.owner.id : ownership.owner.kind === 'person' ? 'user' : ownership.owner.id);
	// A paused supervisor keeps its name with the list's Paused mark; one that is gone reads "Not set".
	const supervisorId = $derived(wanted.supervisor ? wanted.supervisor.id : ownership.supervisor?.id ?? null);
	const supervisorStatus = $derived(supervisorId ? (ownership.supervisor?.id === supervisorId ? ownership.supervisor.status : ownership.choices.find((choice) => choice.id === supervisorId)?.status) : undefined);
	const supervisorPaused = $derived(supervisorStatus === 'paused');
	const supervisorShown = $derived(!!supervisorId && (!!wanted.supervisor || ownership.can_act || supervisorPaused));
	const supervisorName = $derived(wanted.supervisor ? wanted.supervisor.name : supervisorShown ? ownership.supervisor?.name ?? 'Not set' : 'Not set');
	/** Who a role's list offers in a given answer, as the picker draws it: what a pick is judged against when it is sent. */
	// Every person may take ownership, including when another person is recorded. A document agents follow as instructions offers only the agents who may own it.
	function pickable(value: DocOwnership, role: Role) {
		const agents = value.choices.map((choice) => ({ id: choice.id, name: choice.name, responsibility: choice.responsibility ?? '', paused: choice.status === 'paused' }));
		if (role === 'supervisor') return agents;
		return [{ id: 'user', name: 'You', responsibility: '', paused: false }, ...(value.multi_person_refusal ? [] : value.owner_choices ? agents.filter((choice) => value.owner_choices?.includes(choice.id)) : agents)];
	}
	/** The choices a role's list shows, as one string: what a failure's sentence was told against. */
	const shownList = (value: DocOwnership, role: Role) => pickable(value, role).map((choice) => choice.id).join(' ');
	/** What a document's ownership has for a role, without any pick in flight. */
	const savedId = (role: Role, value: DocOwnership) => role === 'owner' ? (value.owner.kind === 'person' ? 'user' : value.owner.id) : value.supervisor?.id ?? null;
	// Picking You still sends when no person is recorded as owner, so the viewer is recorded.
	const isSaved = (role: Role, id: string, value: DocOwnership) => id === savedId(role, value) && !(role === 'owner' && id === 'user' && !value.owner.recorded_viewer);
	// The latest the server has said of this document: a pick is judged against it. It follows the row while the row is on screen.
	// Once another document replaces the row it stops following, and a pick still on its way is judged against what this row last learned.
	let known: DocOwnership | null = null;
	$effect.pre(() => { known = ownership; });
	// One agent holding both roles reads as one item; its Owner picker can still hand the supervisor role to another agent.
	const merged = $derived(supervisorShown && !wanted.owner && !wanted.supervisor && !failed.owner && !failed.supervisor && ownership.owner.kind === 'agent' && ownerId === supervisorId);

	const agents = $derived(pickable(ownership, 'supervisor'));
	const ownerChoices = $derived(pickable(ownership, 'owner'));
	const options = $derived(picker === 'owner' ? ownerChoices : agents);
	const matches = $derived(options.filter((choice) => choice.name.toLowerCase().includes(search.trim().toLowerCase())));

	function open(role: Role, button: HTMLButtonElement) {
		if (picker === role) { picker = null; return; }
		anchor = button; anchorRole = role; picker = role; search = ''; rowMotion = false;
		const list = role === 'owner' ? ownerChoices : agents;
		active = Math.max(0, list.findIndex((choice) => choice.id === (role === 'owner' ? ownerId : supervisorId)));
		const read = refresh(role, ++opened);
		reading = read;
		void read.finally(() => { if (reading === read) reading = null; });
	}
	// The open-time read still on its way; a pick made before it lands waits for it, so it is judged against the list the server sees.
	let reading: Promise<void> | null = null;
	// Each role has one loop that sends its last press; a press while the loop runs only replaces what it sends next.
	const draining: Record<Role, boolean> = { owner: false, supervisor: false };
	// The list is drawn from the load; the scope's lead or its agents may have changed since, so the server is asked again as the picker opens and the row and list redraw from its answer.
	let opened = 0;
	// Each role's change still out, released once its answer is applied. A read waits for them, so it never predates a change
	// it would overwrite, and a list drawn while the other role saves is still the server's current one.
	const outgoing: Record<Role, Promise<void> | null> = { owner: null, supervisor: null };
	async function refresh(role: Role, seq: number) {
		const id = artifactId;
		const settle = onChange; // the parent's props follow the document now shown, so the read keeps the settler of the one it asks about
		let value: DocOwnership;
		for (;;) {
			const out = [outgoing.owner, outgoing.supervisor].filter((each): each is Promise<void> => !!each);
			if (out.length) { await Promise.all(out); if (seq !== opened) return; continue; }
			try { value = await readOwnership(id); } catch { return; }
			// A change sent while this read was on its way may postdate it: read again once that change is answered.
			if (!anySending()) break;
		}
		if (seq === opened) known = value;
		// The answer is for this open's picker, or for the pick it holds. A newer open, a row turned inert or another document
		// shown: it is for something no longer on screen.
		const forPick = !!wanted[role];
		if (seq !== opened || inert || id !== artifactId || (picker !== role && !forPick)) return;
		const highlighted = matches[Math.min(active, matches.length - 1)]?.id;
		// Other choices (the scope's lead or its agents changed) make a failure's sentence untrue: it is cleared, so a later read can't bring it back.
		for (const each of ['owner', 'supervisor'] as const) { const was = failed[each]; if (was && was.list !== shownList(value, each)) fail(each, null); }
		rowMotion = picker === role;
		settle(value);
		await tick();
		if (seq !== opened || picker !== role) return;
		active = Math.max(0, matches.findIndex((choice) => choice.id === highlighted));
	}
	function close() { picker = null; }
	// A row turns inert whenever it waits on a load, a switch to another document or a reload of this one: a picker left open
	// would offer a pick nobody can save, so it closes. A pick already pressed is kept and sent, as Escape and closing Details send it.
	$effect(() => { if (inert) untrack(() => { picker = null; }); });
	function focusItem(role: Role) {
		const items = [...(group?.querySelectorAll<HTMLButtonElement>('button.item') ?? [])];
		(items.find((item) => item.dataset.role === role) ?? items[0])?.focus();
	}
	// A pick shows at once, so the item the picker opened from can split in two (or two can merge): focus then goes to the item for that role.
	function restoreFocus() {
		const role = anchorRole;
		void tick().then(() => { if (anchor?.isConnected) anchor.focus(); else focusItem(role); });
	}
	// A save's answer can merge the two items or split one, replacing the focused item: focus then goes to the item for that role.
	const holdsFocus = () => !!group?.contains(document.activeElement);
	function settleKeepingFocus(settle: (value: DocOwnership) => void, value: DocOwnership, role: Role) {
		known = value;
		const had = holdsFocus();
		settle(value);
		if (had) void tick().then(() => { if (!holdsFocus()) focusItem(role); });
	}
	/** The sentence for a pick the open-time read no longer offers. On a file agents follow as instructions the cause is known,
	 * so it is the server's sentence for the same refusal (registry/document_supervisor.py, PERSON_OWNER_REFUSAL and PERSON_ONLY_OWNER_REFUSAL). */
	function goneMessage(role: Role, value: DocOwnership) {
		if (role === 'supervisor') return 'Couldn’t change the supervisor. The agent you picked can’t supervise this document. Pick one of the agents listed.';
		if (!value.owner_choices) return 'Couldn’t change the owner. The agent you picked can’t own this document. Pick someone listed.';
		const names = value.choices.filter((choice) => value.owner_choices?.includes(choice.id)).map((choice) => choice.name);
		return names.length
			? `Couldn’t change the owner. Agents follow this document as instructions, so pick ${['yourself', ...names].slice(0, -1).join(', ')} or ${names[names.length - 1]}.`
			: 'Couldn’t change the owner. Agents follow this document as instructions, so only you can own it.';
	}
	function keys(event: KeyboardEvent) {
		if (event.key === 'Enter' && matches.length) { event.preventDefault(); void choose(matches[Math.min(active, matches.length - 1)]); return; }
		const index = agentOptionIndex(event.key, active, matches.length);
		if (index !== undefined && index !== null) { event.preventDefault(); active = index; }
	}
	function choose(picked: { id: string; name: string }) {
		const role = picker;
		if (!role || inert) return;
		picker = null;
		restoreFocus();
		// Pressing what is already saved sends nothing, and drops a pick of this role not yet sent (the last press wins).
		// While a change is out, what is saved is about to change, so the press is kept and judged once that change settles.
		if (!draining[role] && isSaved(role, picked.id, known ?? ownership)) { want(role, null); return; }
		want(role, { id: picked.id, name: picked.name, settle: onChange });
		fail(role, null);
		void drain(role);
	}
	// Sends a role's last press: behind Saving…, after the open-time read (and a newer one if the picker was opened again), and after
	// any change of that role already out. A press made meanwhile replaces what is sent next; a press is never dropped without a word.
	async function drain(role: Role) {
		if (draining[role]) return;
		draining[role] = true;
		const id = artifactId;
		try {
			while (wanted[role]) {
				const mine = wanted[role]!;
				while (reading) { const read = reading; await read; if (reading === read) break; }
				if (wanted[role] !== mine) continue;
				// The press is the commitment: a pick still waiting when the row turns inert or another document replaces it is sent
				// all the same, to the document it was made on, judged against what the server last said of that document.
				const current = known ?? ownership;
				const choice = pickable(current, role).find((item) => item.id === mine.id);
				if (!choice) {
					// Not on the list the server answered with: nothing is sent, the item goes back as it was and says so. The picker
					// stays closed and focus stays where the person is; reopening it shows the list and the reason.
					want(role, null);
					fail(role, { list: shownList(current, role), message: goneMessage(role, current) });
					return;
				}
				if (isSaved(role, choice.id, current)) { if (wanted[role] === mine) want(role, null); continue; }
				const settle = mine.settle;
				let release!: () => void;
				outgoing[role] = new Promise<void>((resolve) => { release = resolve; });
				sending = { ...sending, [role]: true };
				try {
					// Each pick sends only its own field; the server keeps the other as it is.
					settleKeepingFocus(settle, await changeOwnership(id, role === 'owner' ? { owner: choice.id } : { supervisor: choice.id }), role);
				} catch (error) {
					// A newer press is sent next instead of reporting this one.
					if (wanted[role] === mine) {
						const detail = error instanceof OwnershipChangeError && error.status < 500 ? error.detail : null;
						const now = error instanceof OwnershipChangeError && error.ownership ? error.ownership : known ?? ownership;
						fail(role, { list: shownList(now, role), message: !navigator.onLine ? `Couldn’t change the ${role} because you’re offline. Reconnect and try again.` : detail ?? `Couldn’t change the ${role}. Try again.` });
					}
					// A refusal carries the document's ownership as it is now, so the list matches the sentence instead of offering the refused pick again.
					if (error instanceof OwnershipChangeError && error.ownership) settleKeepingFocus(settle, error.ownership, role);
				} finally { sending = { ...sending, [role]: false }; outgoing[role] = null; release(); }
				if (wanted[role] === mine) want(role, null);
				await tick(); // the row takes the answer before the next press is judged against what is saved
			}
		} finally { draining[role] = false; }
	}
	function saveNote(role: Role) { return wanted[role] ? ', saving' : failed[role] ? ', couldn’t change' : ''; }
	// The sentence moves like the rows: a cut while the picker is still arriving, so the entrance stays the one movement.
	function failureMotion(node: HTMLElement, _params: undefined, options: { direction: 'in' | 'out' | 'both' }) { return blockSlot(node, { off: popoverArriving(node) }, options); }
	// The second Owner picker route: when one agent holds both roles, the merged item's picker offers the supervisor role separately.
	function pickSupervisor() { const button = anchor; picker = null; if (button) void tick().then(() => open('supervisor', button)); }
</script>

{#snippet status(role: Role)}
	{#if wanted[role]}<span class="note-inline">Saving…</span>{:else if failed[role]}<span class="failure">Couldn’t change</span>{/if}
{/snippet}
{#snippet chevron()}
	<svg class="chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
{/snippet}

<span bind:this={group} class="ownership" role="group" aria-label="Owner and supervisor">
	{#if merged}
		<button type="button" class="item" data-role="owner" aria-label={`Owner and supervisor: ${ownerName}${supervisorPaused ? ', paused' : ''}`} aria-haspopup="dialog" aria-expanded={picker !== null} disabled={inert} onclick={(event) => open('owner', event.currentTarget)}>
			<span class="label">Owner and supervisor:</span><span class="name"><MiddleName name={ownerName} tail={ownerName.slice(-4)} /></span>{#if supervisorPaused}<span class="mark">Paused</span>{/if}{@render chevron()}
		</button>
	{:else}
		<button type="button" class="item" data-role="owner" aria-label={`Owner: ${ownerName}${saveNote('owner')}`} aria-haspopup="dialog" aria-expanded={picker === 'owner'} disabled={inert} onclick={(event) => open('owner', event.currentTarget)}>
			<span class="label">Owner:</span><span class="name" class:pending={!!wanted.owner}><MiddleName name={ownerName} tail={ownerName.slice(-4)} refit={saveNote('owner')} /></span>{@render status('owner')}{@render chevron()}
		</button>
		<button type="button" class="item" data-role="supervisor" aria-label={`Supervisor: ${supervisorName}${supervisorPaused ? ', paused' : ''}${saveNote('supervisor')}`} aria-haspopup="dialog" aria-expanded={picker === 'supervisor'} disabled={inert} onclick={(event) => open('supervisor', event.currentTarget)}>
			<span class="label">Supervisor:</span><span class="name" class:pending={!!wanted.supervisor}><MiddleName name={supervisorName} tail={supervisorName.slice(-4)} refit={saveNote('supervisor')} /></span>{#if supervisorPaused}<span class="mark">Paused</span>{/if}{@render status('supervisor')}{@render chevron()}
		</button>
	{/if}
</span>

<Popover anchor={rowRect} avoidRect={bothItems} open={picker !== null} sideKey={picker} ariaLabel={picker === 'owner' ? 'Owner' : 'Supervisor'} initialFocus=".role-picker input" placement="bottom" width={`${rowWidth}px`} onClose={close} {restoreFocus} keepOpenOnPointer={(target) => target instanceof Node && !!group?.contains(target)}>
	{#if picker}
		{@const role = picker}
		<div class="role-picker" data-role={role}>
			<label for={`${role}-choice`}>{role === 'owner' ? 'Owner' : 'Supervisor'}</label>
			<input id={`${role}-choice`} role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls={`${role}-options`} aria-activedescendant={matches.length ? `${role}-options-option-${matches[Math.min(active, matches.length - 1)].id}` : undefined} aria-describedby={failed[role] ? `${role}-error` : undefined} placeholder={role === 'owner' ? 'Search' : 'Search agents'} autocomplete="off" value={search} oninput={(event) => { rowMotion = false; search = event.currentTarget.value; active = 0; }} onkeydown={keys} />
			{#if options.length}<AgentOptions id={`${role}-options`} label={role === 'owner' ? 'Owners' : 'Supervisors'} {matches} active={Math.min(active, matches.length - 1)} {choose} compact {rowMotion} />{/if}
			{#if role === 'owner' && ownership.multi_person_refusal}<p class="note">{ownership.multi_person_refusal}</p>{/if}
			{#if ownership.scope === null}<p class="note">Couldn’t load the agents for this document. Reload the page to try again.</p>
			{:else if !options.length}<p class="note">There are no agents in this {ownership.scope} to choose from.</p>{/if}
			{#if failed[role]}<p id={`${role}-error`} class="failure" role="status" in:failureMotion out:failureMotion>{failed[role].message}</p>{/if}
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
	/* The picker's sentences (some are the server's) wrap like the app's other sentences, so no word ends up alone on a last line. */
	p { margin: 0; font-size: var(--text-footnote); text-wrap: pretty; }
	p.note { color: var(--text-secondary); }
	.link { align-self: flex-start; min-height: var(--touch-target); border: 0; padding: 0; background: none; color: var(--accent); font: inherit; font-size: var(--text-footnote); cursor: pointer; }
</style>
