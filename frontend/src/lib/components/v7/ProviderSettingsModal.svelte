<script lang="ts">
	import { onMount, tick } from 'svelte';
	import {
		updateProvider, deleteProvider, testProvider,
	} from '$lib/stores/providers';
	import { changeOmlxServerKey, removeNetworkServer, testNetworkServer } from '$lib/stores/networkServers';
	import { hostGroups, loadHostGroups, type HostProvider } from '$lib/stores/providersV7';
	import { Button, Field, Message, Modal } from '$lib/components/ui';
	import { toasts } from '$lib/stores/toast';
	import ConfirmDialog from '../ConfirmDialog.svelte';
	import CostPanel from './CostPanel.svelte';
	import ExternalProviderSettings from './ExternalProviderSettings.svelte';
	import OmlxServerInfoPanel from './OmlxServerInfoPanel.svelte';
	import { OMLX_KEY_DELETE, OMLX_KEY_HINT, OMLX_KEY_LABEL, OMLX_KEY_PLACEHOLDER, OMLX_KEY_SAVED_PLACEHOLDER } from './omlxKeyCopy';

	import ProviderEndpointsTab from './ProviderEndpointsTab.svelte';
	import ProviderSettingsHeader from './ProviderSettingsHeader.svelte';
	import ProviderStatusCard from './ProviderStatusCard.svelte';
	import AccountsBlock from './AccountsBlock.svelte';
	import type { ProviderSettingsTab } from './providerSettingsTypes';
	import { apiFetch } from '$lib/api/request';

	interface Props {
		provider: HostProvider;
		initialTab?: ProviderSettingsTab;
		onClose: () => void;
	}

	const { provider: providerProp, initialTab, onClose }: Props = $props();

	const providerIndex = $derived.by((): Map<string, HostProvider> => {
		const m = new Map<string, HostProvider>();
		for (const g of $hostGroups) {
			for (const p of g.providers) {
				const key = `${p.name}|${p.server?.id ?? ''}`;
				m.set(key, p);
			}
		}
		return m;
	});
	const provider = $derived(
		providerIndex.get(`${providerProp.name}|${providerProp.server?.id ?? ''}`) ?? providerProp,
	);

	let activeTab = $state<ProviderSettingsTab>(initialTab ?? 'overview');
	// What opened this dialog; read before the dialog moves focus, so it can be given back when it is gone.
	let opener: HTMLElement | null = null;
	onMount(() => {
		if (providerProp.type === 'harness') activeTab = 'accounts';
		opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
	});
	let actionError = $state('');
	let actionMessage = $state('');
	let busy = $state(false);

	const hasServer = $derived(!!provider.server);

	const tabs = $derived<{ id: ProviderSettingsTab; label: string }[]>(
		provider.type === 'cloud'
			? [
				{ id: 'overview', label: 'Overview' },
				{ id: 'cost', label: 'Cost' },
				{ id: 'advanced', label: 'Advanced' },
			]
			: provider.type === 'harness'
				? [
					{ id: 'accounts', label: 'Accounts' },
					{ id: 'overview', label: 'Overview' },
				]
				: [
					{ id: 'overview', label: 'Overview' },
					{ id: 'endpoints', label: 'Endpoints' },
					{ id: 'advanced', label: 'Advanced' },
				],
	);

	let editApiBase = $state('');
	let editApiKey = $state('');
	let editApiBaseInitialized = false;

	$effect(() => {
		if (editApiBaseInitialized) return;
		editApiBase = provider.raw.api_base ?? '';
		editApiBaseInitialized = true;
	});

	// What a key field answers (cloud or oMLX): coloured text under the field itself, not a banner at the top of the dialog.
	let keyError = $state('');
	let keyNote = $state('');
	let savingKey = $state(false);

	function clearMessages() { actionError = ''; actionMessage = ''; keyError = ''; keyNote = ''; }

	async function handleTest() {
		clearMessages(); busy = true;
		const r = await testProvider(provider.name);
		busy = false;
		if (r.ok) actionMessage = r.message ?? 'Connection OK';
		else actionError = r.error ?? 'Test failed';
	}

	async function handleTestLocal() {
		clearMessages(); busy = true;
		if (provider.server?.kind === 'external') {
			const r = await testNetworkServer(provider.server.id);
			busy = false;
			if (r.ok) actionMessage = r.message;
			else actionError = r.message;
			await loadHostGroups();
			return;
		}
		try {
			const res = await apiFetch(
				`/api/settings/providers/${provider.name}/status`,
				{ sessionInAddress: true },
			);
			if (res.ok) {
				const data = await res.json();
				const running = !!data?.server?.running;
				if (running) {
					actionMessage = data?.server?.port
						? `Reachable on port ${data.server.port}`
						: 'Reachable';
				} else {
					actionError = 'Provider is not running';
				}
				return;
			}
			if (res.status === 400 && provider.server) {
				if (provider.server.status === 'online') {
					actionMessage = provider.server.port
						? `Server reachable on port ${provider.server.port}`
						: 'Server reachable';
				} else {
					actionError = `Server is ${provider.server.status}`;
				}
				return;
			}
			const data = await res.json().catch(() => ({}));
			actionError = data.detail ?? 'Couldn’t test the connection. Try again.';
		} catch {
			actionError = 'Couldn’t test the connection. Try again.';
		} finally {
			busy = false;
		}
	}

	// The key of oMLX on another computer; CORSIA's own oMLX keeps its key out of the person's hands.
	let omlxKey = $state('');
	const hasOmlxKeyField = $derived(provider.name === 'omlx' && !!provider.server && provider.server.kind !== 'external' && provider.server.corsia_omlx !== true);

	async function handleOmlxKey(change: { api_key: string } | { clear_key: true }) {
		if (!provider.server) return;
		clearMessages(); busy = true; savingKey = 'api_key' in change;
		const r = await changeOmlxServerKey(provider.server.id, change);
		busy = false; savingKey = false;
		if (!r.ok) { keyError = r.message ?? 'Couldn’t save the API key. Try again.'; return; }
		omlxKey = '';
		await loadHostGroups();
		// The row behind says what changed (its key line goes, or comes back): as when macOS signs an account in, the sheet closes and a passing notice confirms.
		toasts.show('api_key' in change ? OMLX_KEY_DELETE.saved : OMLX_KEY_DELETE.done, 'success');
		const serverId = provider.server.id;
		const openerGone = !opener?.isConnected;
		onClose();
		// The row's action that opened this (Add key, Replace key) goes with its line: focus goes to that server's gear instead of the page body.
		if (openerGone) {
			await tick();
			document.querySelector<HTMLElement>(`[data-server-card="${CSS.escape(serverId)}"] button[aria-label="Settings"]`)?.focus();
		}
	}

	let confirmingKeyDelete = $state(false);
	const serverName = $derived(provider.server?.instance_name || provider.label);

	// An in-app dialog, not window.confirm: an embedded web view may never show the
	// native one and answer false, so Remove silently did nothing.
	let confirmingRemove = $state(false);
	const removeDescription = $derived(
		provider.type === 'cloud'
			? "This disconnects the provider from CORSIA and removes its models from the picker. Its saved key is deleted too; you'll need to enter it again to add it back."
			: 'This disconnects the provider from CORSIA and removes its models from the picker.',
	);

	async function handleDelete() {
		confirmingRemove = false;
		clearMessages(); busy = true;
		const r: { ok: boolean; message?: string } = hasServer && provider.server
			? await removeNetworkServer(provider.server.id)
			: await deleteProvider(provider.name);
		busy = false;
		await loadHostGroups();
		// A failure stays on screen: closing here used to hide it.
		if (!r.ok) {
			actionError = `Couldn't remove ${provider.server?.instance_name || provider.label}: ${r.message ?? 'the server refused'}`;
			return;
		}
		onClose();
	}

	async function handleSaveKey() {
		clearMessages();
		const trimmed = editApiKey.trim();
		if (!trimmed) return;
		busy = true;
		const r = await updateProvider(provider.name, {
			api_key: trimmed,
			api_base: editApiBase.trim() || null,
		});
		busy = false;
		if (r.ok) {
			keyNote = 'API key saved.';
			editApiKey = '';
			await loadHostGroups();
		} else {
			keyError = r.error ?? 'Couldn’t save the key. Try again.';
		}
	}

	async function handleSaveBase() {
		clearMessages(); busy = true;
		const r = await updateProvider(provider.name, { api_base: editApiBase.trim() || null });
		busy = false;
		if (r.ok) { actionMessage = 'Base URL saved'; await loadHostGroups(); }
		else actionError = r.error ?? 'Failed to save';
	}

	// Only a managed (oMLX) daemon has start/stop/reload; an External endpoint on
	// this machine is someone else's server.
	const isLocalhostDaemon = $derived.by(() => {
		if (!provider.server || provider.server.kind === 'external') return false;
		return (provider.server.endpoints ?? []).some(
			e => e.host === '127.0.0.1' || e.host === 'localhost',
		);
	});
	const daemonRunning = $derived(provider.server?.status === 'online');

	async function handleDaemonAction(action: 'start' | 'stop' | 'reload') {
		if (!provider.server) return;
		clearMessages(); busy = true;
		const failure = action === 'reload' ? 'Couldn’t refresh the model list. Try again.'
			: `Couldn’t ${action} the model server. Try again.`;
		const success = action === 'reload' ? 'Model list refreshed.'
			: `Model server ${action === 'start' ? 'started' : 'stopped'}.`;
		try {
			const res = await apiFetch(
				`/api/settings/network-servers/${provider.server.id}/lifecycle/${action}`,
				{ sessionInAddress: true, method: 'POST' },
			);
			const data = await res.json().catch(() => ({}));
			if (res.ok && data.ok !== false) {
				actionMessage = data.message ?? success;
			} else {
				const reference = typeof data.ref === 'string' && data.ref ? ` Reference: ${data.ref}` : '';
				actionError = `${data.message ?? data.detail ?? failure}${reference}`;
			}
		} catch {
			actionError = failure;
		} finally {
			busy = false;
			await loadHostGroups();
		}
	}

</script>

<Modal size="md" ariaLabelledBy="provider-settings-title" initialFocus={initialTab === 'advanced' && hasOmlxKeyField ? '#omlx-server-key' : undefined} onClose={onClose}>
	{#snippet head()}
		<ProviderSettingsHeader {provider} {tabs} bind:activeTab {onClose} />
	{/snippet}

	{#if actionError}<Message variant="err">{actionError}</Message>{/if}
	{#if actionMessage}<Message variant="ok">{actionMessage}</Message>{/if}

	{#if activeTab === 'accounts' && provider.type === 'harness'}
		<AccountsBlock {provider} />
	{:else if activeTab === 'overview'}
		<ProviderStatusCard {provider} />

		<div class="actions">
			{#if provider.type === 'cloud'}
				<Button disabled={busy} onclick={handleTest}>{busy ? 'Testing…' : 'Test connection'}</Button>
			{:else if hasServer}
				{#if isLocalhostDaemon}
					{#if daemonRunning}
						<Button disabled={busy} onclick={() => handleDaemonAction('stop')}>Stop</Button>
						<Button disabled={busy} onclick={() => handleDaemonAction('reload')}>Reload models</Button>
					{:else}
						<Button variant="primary" disabled={busy} onclick={() => handleDaemonAction('start')}>Start</Button>
					{/if}
					<Button disabled={busy} onclick={handleTestLocal}>{busy ? 'Testing…' : 'Test connection'}</Button>

				{:else}
					<Button disabled={busy} onclick={handleTestLocal}>{busy ? 'Testing…' : 'Test connection'}</Button>
				{/if}
			{/if}
			{#if provider.type !== 'harness'}
				<span style="flex: 1"></span>
				<Button variant="danger" disabled={busy} onclick={() => (confirmingRemove = true)}>Remove provider…</Button>
			{/if}
		</div>
	{:else if activeTab === 'endpoints' && hasServer && provider.server}
		<ProviderEndpointsTab server={provider.server} />
	{:else if activeTab === 'cost'}
		<CostPanel providerName={provider.name} />
	{:else if activeTab === 'advanced'}
		{#if provider.type === 'cloud'}
			<Field label="API key" error={keyError}>
				{#snippet trailing()}
					<Button size="sm" variant="primary" disabled={busy || !editApiKey.trim()} onclick={handleSaveKey}>Save</Button>
				{/snippet}
				<input type="password" placeholder={provider.raw.has_key ? '••••••••  (replace existing)' : 'Paste new API key'} bind:value={editApiKey} />
			</Field>
			{#if keyNote}<p class="key-note" role="status">{keyNote}</p>{/if}
			<Field label="Base URL">
				{#snippet trailing()}
					<Button size="sm" disabled={busy} onclick={handleSaveBase}>Save</Button>
				{/snippet}
				<input placeholder="default endpoint" bind:value={editApiBase} />
			</Field>
		{:else if hasServer && provider.server?.kind === 'external'}
			<ExternalProviderSettings server={provider.server} />
		{:else if hasServer && provider.name === 'omlx' && provider.server}
			{#if hasOmlxKeyField}
				<Field label={OMLX_KEY_LABEL} labelFor="omlx-server-key" error={keyError}>
					{#snippet trailing()}
						<span class="key-actions">
						<Button size="sm" variant="primary" loading={savingKey} disabled={busy || !omlxKey.trim()} onclick={() => handleOmlxKey({ api_key: omlxKey.trim() })}>{savingKey ? 'Saving…' : 'Save'}</Button>
						</span>
					{/snippet}
					<input id="omlx-server-key" class="key-input" type="password" placeholder={provider.server.has_key ? OMLX_KEY_SAVED_PLACEHOLDER : OMLX_KEY_PLACEHOLDER} bind:value={omlxKey} aria-describedby="omlx-server-key-hint" />
				</Field>
				<!-- Delete key sits apart from Save: a different effect, never beside it. -->
				<div class="key-foot">
					<span class="key-foot-hint" id="omlx-server-key-hint">{keyError ? '' : OMLX_KEY_HINT}</span>
					{#if provider.server?.has_key}<span class="key-delete"><Button size="sm" variant="ghost" disabled={busy} onclick={() => (confirmingKeyDelete = true)}>{OMLX_KEY_DELETE.action}</Button></span>{/if}
				</div>
			{/if}
			<!-- While the server refuses its key its flags cannot be read; the row and the field above already say why. -->
			{#if !provider.server.key_problem}<OmlxServerInfoPanel serverId={provider.server.id} />{/if}
		{:else if hasServer}
			<p class="hint">{provider.label} is added manually by host:port. Its settings are changed on that server, not here.</p>
		{/if}
	{/if}
</Modal>

<ConfirmDialog
	open={confirmingKeyDelete}
	title={OMLX_KEY_DELETE.title(serverName)}
	description={OMLX_KEY_DELETE.description}
	confirmLabel={OMLX_KEY_DELETE.action}
	destructive
	onConfirm={() => { confirmingKeyDelete = false; void handleOmlxKey({ clear_key: true }); }}
	onCancel={() => (confirmingKeyDelete = false)}
/>

<ConfirmDialog
	open={confirmingRemove}
	title="Remove {provider.server?.instance_name || provider.label}?"
	description={removeDescription}
	confirmLabel="Remove"
	destructive
	onConfirm={handleDelete}
	onCancel={() => (confirmingRemove = false)}
/>

<style>
	.actions {
		display: flex; gap: 8px; margin-top: 16px; flex-wrap: wrap;
		align-items: center;
	}

	.hint {
		font-size: var(--text-subhead); color: var(--text-tertiary);
		line-height: 1.6;
		padding: 14px 16px;
		background: var(--bg-tertiary);
		border: 1px solid var(--border-subtle);
		border-radius: var(--radius-sm);
		margin: 10px 0;
	}

	.key-actions { display: inline-flex; align-items: center; gap: var(--space-2); }
	/* Save keeps its width when it goes busy: the room "Saving…" needs is held while it still reads "Save". */
	.key-actions :global(.btn) { min-width: 6rem; }
	/* The hint line, with Delete key at its far end. Wide, it sits under the label column, as far from Save as the row allows. */
	.key-foot {
		display: flex; align-items: center; justify-content: space-between; gap: var(--space-3);
		padding: var(--space-1) 0 var(--space-3); border-bottom: 1px solid var(--border-subtle);
	}
	.key-foot-hint { font-size: var(--text-footnote); color: var(--text-tertiary); min-width: 0; }
	.key-delete { flex: none; }
	/* The foot closes the field: the field's own divider and bottom room move to it. */
	:global(.field:has(+ .key-foot)) { border-bottom: 0; padding-bottom: 0; }
	@media (min-width: 721px) {
		.key-foot { display: grid; grid-template-columns: 140px 1fr; column-gap: 14px; }
		.key-foot-hint { grid-column: 2; grid-row: 1; }
		.key-delete { grid-column: 1; grid-row: 1; justify-self: start; }
	}
	.key-note { margin: 0; font-size: var(--text-footnote); color: var(--green-text); animation: fadeIn var(--dur-standard) var(--ease-snap); }
	/* A key is typed on a phone: the field is the 44px touch target (--touch-target); with a mouse it keeps every other field's height. */
	@media (max-width: 768px), (pointer: coarse) {
		:global(.field .c) input.key-input { height: var(--touch-target); }
	}

	@media (max-width: 480px) {
		.actions { gap: 6px; }
	}
</style>
