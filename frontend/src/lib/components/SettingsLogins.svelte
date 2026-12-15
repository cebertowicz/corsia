<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { Button, Field } from '$lib/components/ui';
	import SettingsGroup from './SettingsGroup.svelte';
	import SettingsRow from './SettingsRow.svelte';
	import CredentialScopePicker from './CredentialScopePicker.svelte';
	import { scopeSummary, type CredentialChoice, type ScopeNames, type ScopeOptions } from '$lib/api/credentialScope';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import { SAVE_OFFER_TEXT } from '$lib/browserSaveOfferText';
	import { KeyWriteError } from '$lib/stores/keys';
	import {
		listSavedLogins,
		NeverSiteServerError,
		listNeverSites,
		removeNeverSite,
		removeSavedLogin,
		siteHost,
		splitEnd,
		splitUsername,
		usedAgo,
		type SavedLogin,
	} from '$lib/stores/savedLogins';

	// Settings › Credentials › Logins: the logins agents may ask to fill. A row reads like a Keys row and Remove opens
	// the same inline form (the CORSIA password, a line naming what changes, Remove, Cancel).
	let logins = $state<SavedLogin[]>([]);
	let { choices, names, choicesLoading, onChoiceSaved }: { choices: Record<string, CredentialChoice>; names: ScopeNames; choicesLoading: boolean; onChoiceSaved: (id: string, choice: CredentialChoice, options: ScopeOptions) => void } = $props();
	let editing = $state<SavedLogin | null>(null);
	let loading = $state(true);
	let failed = $state(false);
	let neverSites = $state<string[]>([]);
	let neverLoading = $state(true);
	let neverError = $state('');
	let neverBusy = $state<string | null>(null);
	let removing = $state<string | null>(null);
	let password = $state('');
	let formError = $state('');
	let busy = $state(false);
	let group: HTMLElement;

	// Rows sort by site, as Chrome Password Manager's list does; no filter in this slice.
	const sorted = $derived([...logins].sort((a, b) => siteHost(a.site).localeCompare(siteHost(b.site))));

	async function load() {
		failed = false;
		try {
			logins = await listSavedLogins();
		} catch {
			failed = true;
		} finally {
			loading = false;
		}
	}

	async function loadNever() {
		neverLoading = true;
		neverError = '';
		try { neverSites = await listNeverSites(); }
		catch { neverError = 'Couldn’t load these sites.'; }
		finally { neverLoading = false; }
	}

	async function removeNever(site: string) {
		if (neverBusy) return;
		neverBusy = site;
		neverError = '';
		try { await removeNeverSite(site); neverSites = neverSites.filter((value) => value !== site); }
		catch (error) { neverError = error instanceof NeverSiteServerError ? SAVE_OFFER_TEXT.neverRemoveFailed : SAVE_OFFER_TEXT.neverNoAnswer; }
		finally { neverBusy = null; }
	}

	onMount(() => { void load(); void loadNever(); });

	/** Marks the line `data-wrapped` once the last use has dropped to a line of its own, so the separator before it can hide. */
	function watchWrap(node: HTMLElement) {
		if (typeof ResizeObserver === 'undefined') return {};
		const first = node.querySelector<HTMLElement>('.who-user');
		const rest = node.querySelector<HTMLElement>('.rest');
		const check = () => {
			if (!first || !rest) return;
			node.toggleAttribute('data-wrapped', rest.offsetTop >= first.offsetTop + first.offsetHeight - 1);
		};
		const observer = new ResizeObserver(check);
		for (const el of [node, first, rest]) if (el) observer.observe(el);
		check();
		void document.fonts?.ready.then(check);
		return { destroy() { observer.disconnect(); } };
	}

	/** Brings the whole form (effect line, error, Remove, Cancel) on screen and puts the cursor in the password field. */
	function showForm(node: HTMLElement) {
		node.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true });
		const reduced = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
		node.scrollIntoView?.({ block: 'nearest', behavior: reduced ? 'auto' : 'smooth' });
	}

	function showError(node: HTMLElement) {
		let active = true;
		void tick().then(() => {
			const form = node.closest('form');
			if (active && form) showForm(form);
		});
		return { destroy() { active = false; } };
	}

	function openRemove(id: string) {
		removing = id;
		password = '';
		formError = '';
	}

	async function focusRow(id: string | undefined) {
		await tick();
		const row = [...group.querySelectorAll<HTMLElement>('[data-login]')].find((el) => el.dataset.login === id);
		(row?.querySelector<HTMLButtonElement>('button') ?? group.querySelector<HTMLElement>('h3'))?.focus();
	}

	function closeRemove() {
		const id = removing ?? undefined;
		removing = null;
		password = '';
		formError = '';
		void focusRow(id);
	}

	async function submit(event: SubmitEvent, id: string) {
		event.preventDefault();
		if (busy) return;
		if (!password) {
			formError = 'Enter your CORSIA password.';
			return;
		}
		const typed = password;
		password = '';
		busy = true;
		formError = '';
		try {
			await removeSavedLogin(id, typed);
		} catch (error) {
			// Not found means it is already gone: nothing left to remove, so no error line.
			if (!(error instanceof KeyWriteError && error.status === 404)) {
				const host = siteHost(logins.find((login) => login.id === id)?.site ?? '');
				formError = error instanceof KeyWriteError && error.status < 500
					? error.message : `Couldn’t remove the ${host} login. Nothing was changed. Try again.`;
				busy = false;
				return;
			}
		}
		// Choose the adjacent row before removing this one from the sorted list.
		const index = sorted.findIndex((login) => login.id === id);
		const nextId = sorted[index + 1]?.id ?? sorted[index - 1]?.id;
		// The login is gone for agents now; drop it at once so a failed reload can never list it again.
		logins = logins.filter((login) => login.id !== id);
		removing = null;
		await focusRow(nextId);
		try {
			await load();
		} finally {
			busy = false;
		}
	}
</script>

<SettingsGroup bind:el={group} headingFocusable label="Logins" hint="Agents can fill in these logins but never see the passwords. To add one, sign in to the site yourself in the shared browser.">
	{#if loading}
		<p class="note" role="status">Loading logins…</p>
	{/if}
	{#if failed}
		<p class="note failed" role="alert">Couldn’t load your logins.</p>
		<div class="retry"><Button variant="ghost" size="sm" onclick={load}>Retry</Button></div>
	{/if}
	{#each sorted as login (login.id)}
		{@const host = siteHost(login.site)}
		{@const parts = splitEnd(host)}
		{@const who = splitUsername(login.username)}
		<div class="entry" class:stale={login.status === 'out_of_date'} data-login={login.id}>
			<SettingsRow name={siteName} sub={detail} ariaLabel={host} stackActions note={login.status === 'out_of_date' ? 'Out of date. It updates the next time you sign in there.' : ''}>
				{#snippet actions()}
					{#if removing !== login.id}
						<Button variant="ghost" size="sm" ariaLabel={`Access for ${host}`} onclick={() => editing = login}>Access</Button>
						<Button variant="ghost" size="sm" ariaLabel={`Remove ${host} login`} onclick={() => openRemove(login.id)}>Remove</Button>
					{/if}
				{/snippet}
			</SettingsRow>
			{#snippet siteName()}
				<span class="site" title={host}><span class="start" use:fitMiddleEllipsis={parts.head}>{parts.head}</span>{#if parts.tail}<span class="end">{parts.tail}</span>{/if}</span>
			{/snippet}
			{#snippet detail()}
				<span class="line who" use:watchWrap><span class="who-user"><span class="user" title={login.username}><span class="ustart" use:fitMiddleEllipsis={who.head}>{who.head}</span>{#if who.tail}<span class="uend">{who.tail}</span>{/if}</span><span class="sep">{' · '}</span></span><span class="rest">{`${scopeSummary(choices[login.id], names, choicesLoading)} · ${usedAgo(login.last_used_at)}`}</span></span>
			{/snippet}
			{#if removing === login.id}
				<form class="key-form" use:showForm onsubmit={(event) => submit(event, login.id)}>
					<Field label="CORSIA password">
						<input type="password" aria-label="CORSIA password" autocomplete="current-password" bind:value={password} />
					</Field>
					<p class="note effect">Agents won’t be able to use the {host} login.</p>
					{#if formError}
						<p class="note failed" role="alert" use:showError>{formError}</p>
					{/if}
					<div class="form-actions">
						<span class="danger-text"><Button type="submit" variant="ghost" loading={busy} ariaLabel={`Remove ${host} login`}>Remove</Button></span>
						<Button variant="ghost" disabled={busy} ariaLabel={`Cancel removing ${host} login`} onclick={closeRemove}>Cancel</Button>
					</div>
				</form>
			{/if}
		</div>
	{/each}
	{#if neverLoading}<p class="note" role="status">Loading sites…</p>{/if}
	{#if neverError}<p class="note failed" role="alert">{neverError}</p><div class="retry"><Button variant="ghost" size="sm" onclick={loadNever}>Retry</Button></div>{/if}
	{#if neverSites.length}
		<p class="note">Never offer to save</p>
		{#each neverSites as site (site)}
			<SettingsRow name={siteHost(site)} ariaLabel={siteHost(site)}>
				{#snippet actions()}<Button variant="ghost" size="sm" ariaLabel={`Remove ${siteHost(site)}, so saving is offered again`} disabled={!!neverBusy} onclick={() => removeNever(site)}>Remove</Button>{/snippet}
			</SettingsRow>
		{/each}
	{/if}
</SettingsGroup>

{#if editing}
	<CredentialScopePicker kind="login" id={editing.id} name={`the ${siteHost(editing.site)} login`} site={siteHost(editing.site)} onClose={() => editing = null} onSaved={(choice, options) => { onChoiceSaved(editing!.id, choice, options); editing = null; }} />
{/if}

<style>
	.entry { display: flex; flex-direction: column; }
	/* Results and forms sit under a row at its inset, as in Keys (§0.1). */
	.note { margin: 0 0 var(--space-1); padding: 0 var(--space-2); font-size: var(--text-caption); line-height: 1.45; color: var(--text-tertiary); overflow-wrap: anywhere; }
	.note.failed { color: var(--red-text); }
	.retry { padding: 0 var(--space-2); }
	/* The ghost Button carries its own horizontal padding; pull it back so the word starts where the line above it does. */
	.retry > :global(.btn.ghost) { margin-left: calc(-1 * var(--button-pad-x-sm)); }
	.line { display: block; }
	.stale :global([data-row-note]) { color: var(--amber-text); }
	/* One item shortened per line, in the middle, so an address keeps its domain. */
	.site { display: flex; min-width: 0; }
	.start { min-width: 0; overflow: hidden; white-space: nowrap; }
	.end { flex: none; white-space: nowrap; }
	/* Username, place and last use on one line while they fit; else place and last use move together to a line of their own. The separator keeps its width when hidden, so wrapping never changes what fits. */
	.who { display: flex; flex-wrap: wrap; min-width: 0; white-space: nowrap; }
	.who-user { display: flex; flex: 0 1 auto; min-width: 0; }
	.user { display: grid; grid-template-columns: minmax(0, max-content) auto; flex: 0 1 auto; min-width: 0; }
	.ustart { min-width: 0; overflow: hidden; white-space: nowrap; }
	.uend { flex: none; white-space: nowrap; }
	.sep { flex: none; white-space: pre; }
	.who:global([data-wrapped]) .sep { visibility: hidden; }
	.rest { flex: 0 1 auto; min-width: 0; white-space: normal; overflow-wrap: anywhere; }
	.key-form { padding: 0 var(--space-2) var(--space-2); }
	.key-form .note { padding-left: 0; padding-right: 0; }
	.effect { padding-top: var(--space-2); }
	/* The password field is not the form's last child (the effect line follows), so Field's row divider would show under it. */
	.key-form :global(.field) { border-bottom: 0; }
	.danger-text :global(.btn.ghost), .danger-text :global(.btn.ghost:hover:not(:disabled)) { color: var(--red-text); }
	/* The medium Button pads its text by its own token; pull Remove back by it so the field label, the effect line and the word start on one left edge. */
	.danger-text > :global(.btn.ghost) { margin-left: calc(-1 * var(--button-text-inset-md)); }
	.form-actions { display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap; margin-top: var(--space-3); }
	/* At the Button's touch breakpoint a whole target separates two actions with different effects. */
	@media (max-width: 48em) {
		.form-actions { gap: var(--touch-target); }
	}
</style>
