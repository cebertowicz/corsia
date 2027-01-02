import type { NetworkServer } from './networkServers';

function formatTimeAgo(iso: string | null | undefined): string {
	if (!iso) return 'never';
	const ms = Date.now() - new Date(iso).getTime();
	const min = Math.floor(ms / 60000);
	if (min < 1) return 'just now';
	if (min < 60) return `${min}m ago`;
	const hr = Math.floor(min / 60);
	if (hr < 24) return `${hr}h ago`;
	const d = Math.floor(hr / 24);
	return `${d}d ago`;
}

/** A remote host's address, shown beside its `last seen` line. */
export function remoteHostAddress(s: NetworkServer): string {
	return s.endpoints?.[0]?.host || '';
}

export function remoteHostSubname(s: NetworkServer): string {
	return `last seen ${formatTimeAgo(s.last_seen_at)}`;
}
