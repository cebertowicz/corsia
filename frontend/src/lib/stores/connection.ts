import { get, writable } from 'svelte/store';
import { apiFetch } from '$lib/api/request';
import { token } from '$lib/stores/sessionToken';

export type ConnectionState = 'disconnected' | 'connecting' | 'connected' | 'error';

export const connectionState = writable<ConnectionState>('disconnected');
export const connectionError = writable<string | null>(null);
/** A signed-in person's socket was lost, or never got through, and none has authenticated since. */
export const connectionInterrupted = writable(false);

export type DrainTurnBlocker = {
	threadId: string;
	turnId: string;
	turnOrder: number;
	executionClass: string;
	title: string;
	startedAt: string;
};

export type DrainStatus = {
	active: boolean;
	reason: string;
	activeProcesses: number;
	turnAdmissions: number;
	activeTurns: number;
	hostAccessSupervisors: number;
	ownedProcessGroups: number;
	browserCommands: number;
	blockingTurns: DrainTurnBlocker[];
	countdown: number | null;
} | null;

export const drainStatus = writable<DrainStatus>(null);
let drainStatusGeneration = 0;
let latestDrainRefreshRequest = 0;

const drainCount = (value: unknown): number => (
	Number.isInteger(value) && (value as number) >= 0 ? value as number : 0
);

export function applyDrainStatus(data: any): void {
	drainStatusGeneration += 1;
	if (data?.active !== true && data?.draining !== true) {
		drainStatus.set(null);
		return;
	}
	const blockingTurns = Array.isArray(data.blockingTurns)
		? data.blockingTurns.flatMap((turn: any) => (
			typeof turn?.threadId === 'string'
			&& typeof turn?.turnId === 'string'
			&& Number.isInteger(turn?.turnOrder)
			&& typeof turn?.executionClass === 'string'
			&& typeof turn?.title === 'string'
			&& typeof turn?.startedAt === 'string'
				? [turn]
				: []
		))
		: [];
	drainStatus.set({
		active: true,
		reason: data.reason || 'restart',
		activeProcesses: drainCount(data.activeProcesses),
		turnAdmissions: drainCount(data.turnAdmissions),
		activeTurns: drainCount(data.activeTurns),
		hostAccessSupervisors: drainCount(data.hostAccessSupervisors),
		ownedProcessGroups: drainCount(data.ownedProcessGroups),
		browserCommands: drainCount(data.browserCommands),
		blockingTurns,
		countdown: data.countdown ?? null,
	});
}

export async function refreshDrainStatus(
	isCurrent: () => boolean = () => true,
): Promise<void> {
	if (!isCurrent()) return;
	const requestedGeneration = drainStatusGeneration;
	const requestId = ++latestDrainRefreshRequest;
	const response = await apiFetch(
		`/api/system/drain`,
		{ sessionInAddress: true, cache: 'no-store' },
	);
	if (!isCurrent()) return;
	if (!response.ok) throw new Error(`drain status request failed: ${response.status}`);
	const status = await response.json();
	if (
		!isCurrent()
		|| drainStatusGeneration !== requestedGeneration
		|| requestId !== latestDrainRefreshRequest
	) return;
	applyDrainStatus(status);
}

export type SecurityAlert = {
	vulns: number;
	errors: number;
	report: string;
	date: string;
} | null;

export const securityAlert = writable<SecurityAlert>(null);
let dismissingSession: string | null = null;

export async function checkSecurityAlert(): Promise<void> {
	if (!get(token)) {
		securityAlert.set(null);
		return;
	}
	try {
		const res = await apiFetch('/api/security/alert');
		if (!res.ok) { securityAlert.set(null); return; }
		const data = await res.json();
		securityAlert.set(data?.vulns != null ? data : null);
	} catch {}
}

export async function dismissSecurityAlert(beforeClear?: () => void): Promise<boolean> {
	const session = get(token);
	const alert = get(securityAlert);
	if (!session || !alert || dismissingSession === session) return false;
	dismissingSession = session;
	const isCurrent = () => get(token) === session && get(securityAlert) === alert;
	try {
		const response = await apiFetch('/api/security/alert', { sessionInAddress: true, method: 'DELETE' });
		if (!isCurrent()) return false;
		if (!response.ok) throw new Error(`security notice dismissal request failed: ${response.status}`);
		beforeClear?.();
		securityAlert.set(null);
		return true;
	} catch (error) {
		if (!isCurrent()) return false;
		throw error;
	} finally {
		if (dismissingSession === session) dismissingSession = null;
	}
}
