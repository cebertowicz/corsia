import type { KeyEntry } from '$lib/stores/keys';

function status(entry: KeyEntry): string {
	if (!entry.is_set) return 'Not set';
	if (!entry.set_at) return 'Set';
	const date = new Date(entry.set_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
	return `Set ${date}`;
}

export function entryLine(entry: KeyEntry, joinedAppReach = false): string {
	return [
		status(entry),
		joinedAppReach ? entry.description?.replace(/\.$/, '') : entry.description,
		entry.used_by ? `Used by: ${entry.used_by}` : '',
		entry.added_by ? `Added by ${entry.added_by}` : '',
	].filter(Boolean).join(' · ');
}
