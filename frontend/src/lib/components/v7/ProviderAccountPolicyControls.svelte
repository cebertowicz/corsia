<script lang="ts">
	import Toggle from '../ui/Toggle.svelte';
	import PolicySaveStatus from './PolicySaveStatus.svelte';

	interface Props {
		accountName: string;
		enabled: boolean;
		disabled?: boolean;
		toggleDisabled?: boolean;
		pending?: boolean;
		failure?: string | null;
		ontoggle: (enabled: boolean) => void;
	}

	let { accountName, enabled, disabled = false, toggleDisabled = disabled, pending = false, failure = null, ontoggle }: Props = $props();
	const statusId = $props.id();
</script>

<span class="provider-account-policy-control" aria-label={`${accountName} account policy controls`}>
	<span class="provider-account-policy-controls">
		<Toggle checked={enabled} disabled={toggleDisabled} ariaLabel={`Use ${accountName}`} describedBy={pending || failure ? statusId : undefined} onchange={ontoggle} />
	</span>
	<PolicySaveStatus id={statusId} {pending} {failure} />
</span>

<style>
	/* The account row owns placement; this component always emits a control plus its status line. */
	.provider-account-policy-control { display: contents; }
	.provider-account-policy-controls { display: flex; align-items: center; gap: var(--space-1); }
</style>
