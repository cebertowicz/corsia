<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { Button, Field } from '$lib/components/ui';
	import SettingsGroup from './SettingsGroup.svelte';
	import SettingsRow from './SettingsRow.svelte';
	import {
		checkKey,
		clearKeyValue,
		KEYS_NOT_SAVED,
		KeyWriteError,
		ignoredEnvironmentFact,
		ignoredEnvironmentNote,
		listKeys,
		removeKey,
		saveKeyValue,
		type CheckResult,
		type KeyEntry,
		type ProviderKeyRow,
		type ServerKeyRow,
	} from '$lib/stores/keys';
	import { requestProviderCard, requestServerCard, settingsAnchor, settingsNavigation } from '$lib/stores/settingsNavigation';
	import { connectedAppStateLine, loadConnectedAppsList, loadMailHostAccount } from '$lib/api/connectedApps';
	import { mailHostStateLine } from '$lib/api/mailHostAccounts';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import {
		listSavedLogins,
		removeSavedLogin,
		siteHost,
		splitEnd,
		splitUsername,
		usedAgo,
		type SavedLogin,
	} from '$lib/stores/savedLogins';

	type Action = 'set' | 'clear' | 'remove';

	let entries = $state<KeyEntry[]>([]);
	let providerRows = $state<ProviderKeyRow[]>([]);
	let serverRows = $state<ServerKeyRow[]>([]);
	let loadError = $state('');
	let logins = $state<SavedLogin[]>([]);
	let loginsLoading = $state(true);
	let loginsFailed = $state(false);
	/** A login's remove form shares Keys' form state; its name carries this prefix and the login's id. */
	const LOGIN_PREFIX = 'login:';
	// Rows sort by site, as Chrome Password Manager's list does; no filter in this slice.
	const sortedLogins = $derived([...logins].sort((a, b) => siteHost(a.site).localeCompare(siteHost(b.site))));
	let open = $state<{ name: string; action: Action } | null>(null);
	const openLogin = $derived(open?.name.startsWith(LOGIN_PREFIX) ? logins.find((login) => LOGIN_PREFIX + login.id === open?.name) ?? null : null);
	/** A mail-host key is the app password the person made on their host; every other key stays "Key". */
	const MAIL_HOST_KEY_PREFIX = 'connected-account--mailhost--';
	const fieldLabel = $derived(open?.name.startsWith(MAIL_HOST_KEY_PREFIX) ? 'App password' : 'Key');
	// Both fields are write-only: emptied after every submit and never restored.
	let keyValue = $state('');
	let password = $state('');
	let busy = $state(false);
	let formError = $state('');
	let checking = $state<string | null>(null);
	let checkResults = $state<Record<string, { ok: boolean; text: string }>>({});
	let reconnectStatus = $state('');
	let arrivedFor: string | null = null;
	const connectedAppKey = $derived($settingsNavigation.connectedAppKey);
	const RECONNECT_TIMEOUT_MS = 30_000;
	const RECONNECT_RETRY_MS = 1_000;

	const FAILURE_REASONS: Record<string, string> = {
		network: "couldn't reach the search service",
		timeout: 'the search service took too long',
		'rate limit or quota': 'this key has hit its usage limit',
		'provider error': 'the search service returned an error',
	};

	async function load() {
		try {
			const listing = await listKeys();
			entries = listing.keys;
			providerRows = listing.providerKeys;
			serverRows = listing.serverKeys;
			loadError = '';
		} catch {
			loadError = KEYS_NOT_SAVED;
		}
	}

	async function loadLogins() {
		loginsFailed = false;
		try {
			logins = await listSavedLogins();
		} catch {
			loginsFailed = true;
		} finally {
			loginsLoading = false;
		}
	}

	onMount(() => {
		void load();
		void loadLogins();
	});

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

	/** Set key on Connected apps lands here with that key's Set form open and its field focused, so the person pastes without hunting through the list. */
	$effect(() => {
		const target = connectedAppKey;
		if (!target) { arrivedFor = null; return; }
		if (!entries.some((entry) => entry.name === target.entry) || arrivedFor === target.entry) return;
		arrivedFor = target.entry;
		void tick().then(async () => {
			openForm(target.entry, 'set');
			await tick();
			[...document.querySelectorAll<HTMLElement>('[data-key-entry]')].find((card) => card.dataset.keyEntry === target.entry)?.querySelector<HTMLInputElement>('.key-form input[type="password"]')?.focus();
		});
	});

	function cardLabel(entry: KeyEntry): string {
		const ref = connectedAppKey?.refs.find((candidate) => candidate.entry === entry.name);
		if (!connectedAppKey || !ref) return entry.label;
		// An account's key names its account (`iCloud key: you@icloud.com`), as its Keys entry does.
		if (connectedAppKey.account) return entry.label;
		return connectedAppKey.refs.length > 1 ? `${connectedAppKey.app} key: ${ref.name}` : `${connectedAppKey.app} key`;
	}

	function status(entry: KeyEntry): string {
		if (!entry.is_set) return 'Not set';
		if (!entry.set_at) return 'Set';
		const date = new Date(entry.set_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
		return `Set ${date}`;
	}

	function entryLine(entry: KeyEntry): string {
		return [
			status(entry),
			entry.description,
			entry.used_by ? `Used by: ${entry.used_by}` : '',
			entry.added_by ? `Added by ${entry.added_by}` : '',
		].filter(Boolean).join(' · ');
	}

	function openForm(name: string, action: Action) {
		open = { name, action };
		keyValue = '';
		password = '';
		formError = '';
	}

	function closeForm() {
		open = null;
		keyValue = '';
		password = '';
		formError = '';
	}

	/** The destination line (H19): every distinct host the typed-in password will go to, in full. */
	function destination(hosts: string[]): string {
		const distinct = [...new Set(hosts)];
		const list = distinct.length < 3 ? distinct.join(' and ') : `${distinct.slice(0, -1).join(', ')}, and ${distinct[distinct.length - 1]}`;
		return `This password goes to ${list}.`;
	}

	/** A mail-host account's check after its app password is set, read from its row until the check ends. */
	async function checkAccountAfterKeySave(entry: string, appName: string) {
		const deadline = Date.now() + RECONNECT_TIMEOUT_MS;
		try {
			while (true) {
				const account = await loadMailHostAccount(entry);
				if (!account) break;
				const problem = account.mailhost?.problem ?? null;
				if (problem === null) { reconnectStatus = `${appName} is connected.`; return; }
				if (problem === 'refused' || problem === 'revoked') {
					reconnectStatus = `${appName} didn’t accept this app password. Make a new one in your ${appName} account settings, then press Replace.`;
					return;
				}
				if (problem !== 'checking' && problem !== 'waiting') { reconnectStatus = mailHostStateLine(account); return; }
				if (Date.now() >= deadline) break;
				await new Promise<void>((resolve) => setTimeout(resolve, RECONNECT_RETRY_MS));
			}
		} catch {
			// The key already saved; do not turn a check lookup failure into a failed save.
		}
		reconnectStatus = 'Saved.';
	}

	async function reconnectAfterKeySave(appName: string) {
		const deadline = Date.now() + RECONNECT_TIMEOUT_MS;
		try {
			while (true) {
				const app = (await loadConnectedAppsList()).servers.find((candidate) => candidate.name === appName);
				if (!app) break;
				if (app.state === 'working') {
					reconnectStatus = `${appName} is connected.`;
					return;
				}
				if (app.state === 'token_rejected') {
					reconnectStatus = `${appName} didn't accept this key. Create a new one in your ${appName} settings, then press Replace.`;
					return;
				}
				if (app.state !== 'connecting' && app.state !== 'awaiting_approval') {
					reconnectStatus = connectedAppStateLine(app);
					return;
				}
				if (Date.now() >= deadline) break;
				await new Promise<void>((resolve) => setTimeout(resolve, RECONNECT_RETRY_MS));
			}
		} catch {
			// The key already saved; do not turn a reconnect lookup failure into a failed save.
		}
		reconnectStatus = 'Saved.';
	}

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		if (!open || busy) return;
		const { name, action } = open;
		if (action === 'set' && !keyValue.trim()) {
			formError = 'Paste the key first.';
			return;
		}
		if (!password) {
			formError = 'Enter your CORSIA password.';
			return;
		}
		const value = keyValue;
		const typed = password;
		keyValue = '';
		password = '';
		busy = true;
		formError = '';
		try {
			if (action === 'set') await saveKeyValue(name, value, typed);
			else if (action === 'clear') await clearKeyValue(name, typed);
			else if (name.startsWith(LOGIN_PREFIX)) await removeSavedLogin(name.slice(LOGIN_PREFIX.length), typed);
			else await removeKey(name, typed);
		} catch (error) {
			formError = error instanceof KeyWriteError ? error.message : KEYS_NOT_SAVED;
			busy = false;
			return;
		}
		open = null;
		delete checkResults[name];
		// A saved key reads Set from this moment, not once the list reloads after any check that follows.
		if (action === 'set') entries = entries.map((entry) => entry.name === name ? { ...entry, is_set: true, set_at: new Date().toISOString() } : entry);
		try {
			if (action === 'set' && connectedAppKey?.entry === name) {
				if (connectedAppKey.account) {
					reconnectStatus = `Saved. Checking ${connectedAppKey.app}…`;
					await tick();
					await checkAccountAfterKeySave(name, connectedAppKey.app);
				} else {
					reconnectStatus = `Saved. Reconnecting ${connectedAppKey.app}…`;
					await tick();
					await reconnectAfterKeySave(connectedAppKey.app);
				}
			}
		} finally {
			await Promise.all([load(), loadLogins()]);
			busy = false;
		}
	}

	function checkText(result: CheckResult): { ok: boolean; text: string } {
		if (result.outcome === 'works') return { ok: true, text: 'Web search works.' };
		if (result.outcome === 'key_refused') {
			return { ok: false, text: 'The key was refused. Check it and save it again.' };
		}
		const reason = FAILURE_REASONS[result.reason ?? ''] ?? FAILURE_REASONS['provider error'];
		return { ok: false, text: `Web search didn't work just now: ${reason}.` };
	}

	async function check(name: string) {
		checking = name;
		try {
			checkResults[name] = checkText(await checkKey(name));
		} catch (error) {
			checkResults[name] = {
				ok: false,
				text: error instanceof KeyWriteError ? error.message : FAILURE_REASONS['provider error'],
			};
		} finally {
			checking = null;
		}
	}
</script>

{#if loadError}
	<p class="note failed" role="alert">{loadError}</p>
{/if}

{#snippet keyForm()}
	{#if open}
	<form class="key-form" class:login-form={openLogin} onsubmit={submit}>
		{#if open.action === 'set'}
			<Field label={fieldLabel}>
				<input
					type="password"
					aria-label={fieldLabel}
					autocomplete="off"
					data-1p-ignore
					data-lpignore="true"
					data-bwignore
					data-form-type="other"
					spellcheck="false"
					bind:value={keyValue}
				/>
			</Field>
		{/if}
		<Field label="CORSIA password">
			<input type="password" aria-label="CORSIA password" autocomplete="current-password" bind:value={password} />
		</Field>
		{#if openLogin}
			<p class="note effect">Agents won’t be able to use the {siteHost(openLogin.site)} login.</p>
		{/if}
		{#if formError}
			<p class="note failed" role="alert">{formError}</p>
		{/if}
		<div class="form-actions">
			{#if openLogin}
				<span class="danger-text"><Button type="submit" variant="ghost" loading={busy}>Remove</Button></span>
			{:else}
			<Button type="submit" variant={open.action === 'set' ? 'primary' : 'danger'} loading={busy}>
				{open.action === 'set' ? 'Save' : open.action === 'clear' ? 'Clear' : 'Remove'}
			</Button>
			{/if}
			<Button variant="ghost" disabled={busy} onclick={closeForm}>Cancel</Button>
		</div>
	</form>
	{/if}
{/snippet}

{#if entries.length}
	<SettingsGroup label="Service keys" hint="Agents can use these keys but can never see them. They’re stored on this computer, and a backup of CORSIA’s state folder includes them.">
		{#each entries as entry (entry.name)}
			<div class="entry" data-key-entry={entry.name} data-settings-anchor={`key-${entry.name}`} use:settingsAnchor={`key-${entry.name}`}>
				<SettingsRow name={cardLabel(entry)} note={entry.ignored_env_var ? ignoredEnvironmentNote(entry.ignored_env_var) : ''} wrap stackActions>
					<!-- The destination line and the check's result belong to this row: inside its text column, so they stay with it when the actions wrap below. -->
					{#snippet sub()}{entryLine(entry)}{#if entry.destination_hosts?.length}<span class="line destination">{destination(entry.destination_hosts)}</span>{/if}{#if connectedAppKey?.entry === entry.name && reconnectStatus}<span class="line" role="status">{reconnectStatus}</span>{/if}{/snippet}
					{#snippet actions()}
						{#if open?.name !== entry.name}
							<Button variant="ghost" size="sm" onclick={() => openForm(entry.name, 'set')}>
								{entry.is_set ? 'Replace' : 'Set'}
							</Button>
							{#if entry.is_set}
								<Button variant="ghost" size="sm" onclick={() => openForm(entry.name, 'clear')}>Clear</Button>
							{/if}
							{#if entry.checkable && entry.is_set}
								<Button variant="ghost" size="sm" loading={checking === entry.name} onclick={() => check(entry.name)}>Check</Button>
							{/if}
							{#if !entry.builtin && entry.removable !== false}
								<Button variant="ghost" size="sm" onclick={() => openForm(entry.name, 'remove')}>Remove</Button>
							{/if}
						{/if}
					{/snippet}
				</SettingsRow>
				{#if open?.name === entry.name}
					{@render keyForm()}
				{:else if checkResults[entry.name]}
					<p class="note" class:ok={checkResults[entry.name].ok} class:failed={!checkResults[entry.name].ok} role="status">{checkResults[entry.name].text}</p>
				{/if}
			</div>
		{/each}
	</SettingsGroup>
{/if}

{#if providerRows.length || serverRows.length}
	<SettingsGroup label="Provider keys">
		{#each providerRows as row (row.name)}
			<div class="entry" data-provider-key={row.provider}>
				<SettingsRow name={row.label} sub={row.is_set ? 'Set' : 'Not set'} note={row.ignored_env_var ? ignoredEnvironmentFact(row.ignored_env_var) : ''}>
					{#snippet actions()}
						{#if !row.unsupported}
							<Button variant="ghost" size="sm" onclick={() => requestProviderCard(row.provider)}>
								{row.is_set ? 'Change in Providers' : 'Add in Providers'}
							</Button>
						{:else if row.is_set && open?.name !== row.name}
							<Button variant="ghost" size="sm" onclick={() => openForm(row.name, 'remove')}>Remove</Button>
						{/if}
					{/snippet}
				</SettingsRow>
				{#if open?.name === row.name}
					{@render keyForm()}
				{/if}
			</div>
		{/each}
		{#each serverRows as row (row.name)}
			<div class="entry" data-server-key={row.server_id}>
				<SettingsRow name={row.label} sub={row.is_set ? 'Set' : 'Not set'}>
					{#snippet actions()}
						<Button variant="ghost" size="sm" onclick={() => requestServerCard(row.server_id)}>
							{row.is_set ? 'Change in Providers' : 'Add in Providers'}
						</Button>
					{/snippet}
				</SettingsRow>
			</div>
		{/each}
	</SettingsGroup>
{/if}

<SettingsGroup label="Logins" hint="Agents can fill these logins but never see the passwords. To add one, sign in to the site yourself in the agents’ browser.">
	{#if loginsLoading}
		<p class="note" role="status">Loading logins…</p>
	{/if}
	{#if loginsFailed}
		<p class="note failed" role="alert">Couldn’t load your logins.</p>
		<div class="retry"><Button variant="ghost" size="sm" onclick={loadLogins}>Retry</Button></div>
	{/if}
	{#each sortedLogins as login (login.id)}
		{@const host = siteHost(login.site)}
		{@const parts = splitEnd(host)}
		{@const who = splitUsername(login.username)}
		<div class="entry login" data-login={login.id}>
			<SettingsRow name={loginName} sub={loginSub} ariaLabel={host} stackActions>
				{#snippet actions()}
					{#if open?.name !== LOGIN_PREFIX + login.id}
						<Button variant="ghost" size="sm" onclick={() => openForm(LOGIN_PREFIX + login.id, 'remove')}>Remove</Button>
					{/if}
				{/snippet}
			</SettingsRow>
			{#snippet loginName()}
				<span class="site" title={host}><span class="start" use:fitMiddleEllipsis={parts.head}>{parts.head}</span>{#if parts.tail}<span class="end">{parts.tail}</span>{/if}</span>
			{/snippet}
			{#snippet loginSub()}
				<span class="line who" use:watchWrap><span class="who-user"><span class="user" title={login.username}><span class="ustart" use:fitMiddleEllipsis={who.head}>{who.head}</span>{#if who.tail}<span class="uend">{who.tail}</span>{/if}</span><span class="sep">{' · '}</span></span><span class="rest">{`All agents · ${usedAgo(login.last_used_at)}`}</span></span>
				{#if login.status === 'out_of_date'}<span class="line stale">Out of date. It updates the next time you sign in there.</span>{/if}
			{/snippet}
			{#if open?.name === LOGIN_PREFIX + login.id}
				{@render keyForm()}
			{/if}
		</div>
	{/each}
</SettingsGroup>

<style>
	.entry { display: flex; flex-direction: column; }
	/* Verbs are the row's trailing actions; results and forms sit under it at its inset, results as text in the status colours (§0.1). */
	.note { margin: 0 0 var(--space-1); padding: 0 var(--space-2); font-size: var(--text-caption); line-height: 1.45; color: var(--text-tertiary); }
	.note.ok { color: var(--green-text); }
	.note.failed { color: var(--red-text); }
	.line { display: block; }
	.line.destination { color: var(--text-secondary); }
	.key-form { padding: 0 var(--space-2) var(--space-2); }
	.retry { padding: 0 var(--space-2); }
	/* The ghost Button carries its own horizontal padding; pull it back so the word starts where the line above it does. */
	.retry > :global(.btn.ghost) { margin-left: calc(-1 * var(--button-pad-x-sm)); }
	.line.stale { color: var(--amber-text); margin-top: var(--space-1); white-space: normal; }
	/* One line each: the site shortens in the middle, the username in the middle too, so an address keeps its domain; the place and last use stay. */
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
	.rest { flex: none; white-space: pre; }
	.login-form .note { padding-left: 0; padding-right: 0; }
	.effect { padding-top: var(--space-2); }
	/* A Logins form's password field is not the form's last child (the effect line follows), so Field's row divider would show under it. */
	.login-form :global(.field) { border-bottom: 0; }
	.danger-text :global(.btn.ghost), .danger-text :global(.btn.ghost:hover:not(:disabled)) { color: var(--red-text); }
	/* The medium Button pads its text by 13px; pull Remove back so the field label, the effect line and the word start on one left edge. */
	.login-form .form-actions .danger-text > :global(.btn.ghost) { margin-left: -13px; }
	/* At the Button's touch breakpoint a whole target separates two actions with different effects. */
	@media (max-width: 768px) { .login-form .form-actions { gap: var(--touch-target); } }
	.form-actions { display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap; margin-top: var(--space-3); }
</style>
