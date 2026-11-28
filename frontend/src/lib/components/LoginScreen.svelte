<script lang="ts">
	import { onMount } from 'svelte';
	import { token } from '$lib/stores/auth';
	import { connect } from '$lib/ws';
	import { connectionError } from '$lib/stores/connection';
	import { KEYS_SIGNED_OUT } from '$lib/stores/keys';
	import { Button } from '$lib/components/ui';
	import SetupShell from './SetupShell.svelte';
	import LivingMark from './LivingMark.svelte';
	import { saveSetupReport } from '$lib/setupReport';
	import { disconnectRemote, shellInfo } from '$lib/remoteShell';
	import { apiFetch } from '$lib/api/request';

	interface Props { onNoAccount?: () => void; }
	const { onNoAccount }: Props = $props();
	type Phase = 'checking' | 'no-account' | 'form' | 'error';
	let reportError = $state('');

	let phase = $state<Phase>('checking');
	let username = $state('');
	let password = $state('');
	let loginError = $state('');
	let submitting = $state(false);
	let checkingAgain = $state(false);
	let returningToThisComputer = $state(false);
	const shell = shellInfo();
	const remoteName = shell?.mode === 'remote' ? shell.name.trim() : '';
	const localReturnLabel = shell?.mode === 'remote'
		? shell.localConfigured ? 'Use this computer instead' : 'Set up this computer instead'
		: null;

	// Setup is reachable only from the computer CORSIA runs on; the setup routes
	// answer 403 to anyone else, who keeps the `corsia user add` guidance.
	async function setupCapable(): Promise<boolean> {
		try {
			const response = await apiFetch('/api/setup/status');
			if (!response.ok && response.status !== 403 && response.status !== 409) throw new Error('setup status');
			return response.ok;
		} catch {
			phase = 'error';
			return false;
		}
	}

	async function loadStatus() {
		try {
			const res = await apiFetch('/api/auth/status');
			if (!res.ok) throw new Error(`status check failed (${res.status})`);
			const data = await res.json();
			phase = data.has_users ? 'form' : 'no-account';
			if (!data.has_users && (await setupCapable())) onNoAccount?.();
		} catch {
			phase = 'error';
		}
	}

	async function checkAgain() {
		checkingAgain = true;
		await loadStatus();
		checkingAgain = false;
	}

	// "CORSIA couldn’t start": Retry reloads the page, so a stored session reconnects directly and the address a
	// notification tap named (kept in sessionStorage) opens its item. On another computer it checks again in place.
	function retry() {
		if (shell?.mode === 'remote') void checkAgain();
		else window.location.reload();
	}

	async function handleSubmit() {
		if (submitting) return;
		loginError = '';
		submitting = true;
		try {
			const res = await apiFetch('/api/auth/login', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ username: username.trim(), password }),
			});
			if (res.status === 401) {
				loginError = 'That username and password don’t match.';
				password = '';
				return;
			}
			if (res.status === 429) {
				const body = await res.json().catch(() => null);
				loginError = typeof body?.detail === 'string'
					? body.detail
					: 'Too many attempts. Try again later.';
				return;
			}
			if (!res.ok) {
				loginError = `Sign-in failed (${res.status}).`;
				return;
			}
			const data = await res.json();
			token.set(data.token);
			connect();
		} catch {
			loginError = "Can't reach CORSIA.";
		} finally {
			submitting = false;
		}
	}

	function signInWithUrlToken(urlToken: string) {
		token.set(urlToken);
		connect();
	}

	async function returnToThisComputer() {
		if (returningToThisComputer) return;
		returningToThisComputer = true;
		try {
			await disconnectRemote();
		} catch {
			loginError = `CORSIA couldn’t disconnect from ${remoteName || 'the other computer'}. Try again.`;
			returningToThisComputer = false;
		}
	}

	$effect(() => {
		if ($connectionError === 'Invalid or expired session') {
			loginError = 'Your session ended. Sign in again.';
		}
		if ($connectionError === KEYS_SIGNED_OUT) loginError = KEYS_SIGNED_OUT;
	});

	onMount(() => {
		void loadStatus();
		const urlToken = new URLSearchParams(window.location.search).get('token');
		if (urlToken) {
			window.history.replaceState({}, '', window.location.pathname);
			signInWithUrlToken(urlToken);
		}
	});
</script>

{#if phase === 'error'}
	<SetupShell steps={[]} page="error" title={shell?.mode === 'remote' ? `Can’t check ${remoteName || 'the other computer'}` : 'CORSIA couldn’t start'} lede={reportError || loginError || (shell?.mode === 'remote' ? 'Something went wrong. Choose Retry, or save a report to send.' : 'Something went wrong while starting. Try again, or save a report to send.')} primary={{ label: 'Retry' }} onPrimary={retry}>
		{#snippet secondary()}
			<Button variant="chip" onclick={async () => { reportError = await saveSetupReport(); }}>Save a report</Button>
			{#if localReturnLabel}<Button variant="chip" onclick={returnToThisComputer} loading={returningToThisComputer} disabled={returningToThisComputer}>{localReturnLabel}</Button>{/if}
		{/snippet}
	</SetupShell>
{:else}
<div class="login-screen">
	<div class="login-card">
		<div class="login-logo"><LivingMark entry="none" label="CORSIA" /></div>
		<h1>CORSIA</h1>
		<p>{phase === 'form' && remoteName ? `Sign in to ${remoteName}` : 'Your personal AI assistant'}</p>
		{#if phase === 'no-account'}
			{#if loginError}<div class="login-error">{loginError}</div>{/if}
			<p class="no-account-copy">No account exists. On the computer running CORSIA, run this command:</p>
			<code class="cmd">corsia user add</code>
			<Button variant="primary" onclick={checkAgain} loading={checkingAgain} disabled={checkingAgain}>
				Check again
			</Button>
			{#if localReturnLabel}<Button variant="chip" onclick={returnToThisComputer} loading={returningToThisComputer} disabled={returningToThisComputer}>{localReturnLabel}</Button>{/if}
		{:else if phase === 'form'}
			{#if loginError}
				<div class="login-error">{loginError}</div>
			{/if}
			<form class="login-form" onsubmit={(e) => { e.preventDefault(); handleSubmit(); }}>
				<input
					type="text"
					bind:value={username}
					autocomplete="username"
					autocapitalize="off"
					placeholder="Username"
					disabled={submitting}
				/>
				<input
					type="password"
					bind:value={password}
					autocomplete="current-password"
					placeholder="Password"
					disabled={submitting}
				/>
				<Button type="submit" variant="primary" loading={submitting} disabled={submitting}>
					Sign in
				</Button>
				{#if localReturnLabel}
					<div class="form-return">
						<Button variant="chip" onclick={returnToThisComputer} loading={returningToThisComputer} disabled={submitting || returningToThisComputer}>
							{localReturnLabel}
						</Button>
					</div>
				{/if}
			</form>
		{:else if phase === 'checking' && localReturnLabel}
			{#if loginError}<div class="login-error">{loginError}</div>{/if}
			<Button variant="chip" onclick={returnToThisComputer} loading={returningToThisComputer} disabled={returningToThisComputer}>{localReturnLabel}</Button>
		{/if}
	</div>
</div>
{/if}

<style>
	.login-screen {
		height: 100dvh; display: flex; align-items: center;
		justify-content: center; background: var(--bg-primary);
	}
	:global(html[data-shell="tauri"]) .login-screen {
		background: color-mix(in srgb, var(--bg-primary) 55%, transparent);
		backdrop-filter: blur(40px) saturate(180%);
		-webkit-backdrop-filter: blur(40px) saturate(180%);
	}
	.login-card { text-align: center; padding: 40px; }
	.login-logo {
		width: min(56vw, 240px);
		height: min(56vw, 240px);
		margin: 0 auto 28px;
	}
	.login-card h1,
	.login-card p,
	.login-card input,
	.login-card .cmd,
	.login-error {
		animation: fade-rise var(--dur-spring) var(--ease-entrance) var(--dur-standard) both;
	}
	.login-card :global(button) {
		animation: fade-rise var(--dur-spring) var(--ease-entrance) var(--dur-standard) both;
	}
	@keyframes fade-rise {
		from { opacity: 0; transform: translateY(6px); }
		to { opacity: 1; transform: translateY(0); }
	}
	.login-card h1 {
		font-size: var(--text-title1); font-weight: 600; margin-bottom: 8px;
		letter-spacing: -0.01em;
	}
	.login-card p { color: var(--text-secondary); margin-bottom: 28px; font-size: var(--text-body); }
	.no-account-copy { margin-bottom: 14px; }
	.login-form, .form-return { display: contents; }
	@media (max-width: 40em) {
		.form-return { display: block; margin-top: var(--space-3); }
	}
	.login-card input {
		width: 280px; padding: 12px 16px; background: var(--bg-tertiary);
		border: 1px solid var(--border); border-radius: var(--radius-sm);
		color: var(--text-primary); font-size: var(--text-input); outline: none;
		margin-bottom: 12px; display: block; margin-inline: auto;
	}
	.login-card input:focus { border-color: var(--accent); }
	.login-card input:disabled { opacity: 0.6; }
	.cmd {
		display: block;
		width: fit-content;
		margin: 0 auto 20px;
		padding: 8px 14px;
		background: var(--bg-tertiary);
		border: 1px solid var(--border);
		border-radius: var(--radius-sm);
		font-family: var(--font-mono, 'SF Mono', ui-monospace, Menlo, monospace);
		font-size: var(--text-subhead);
		color: var(--text-primary);
		user-select: all;
	}
	.login-error {
		color: var(--red-text); font-size: var(--text-subhead); margin-bottom: 12px;
	}

</style>
