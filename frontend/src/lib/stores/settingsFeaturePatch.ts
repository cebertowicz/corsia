export type FeatureSettings = {
	debug_version_overlay?: boolean;
	focus_mode?: boolean;
	cpu_profiler?: boolean;
};

export type SettingsPatch = {
	host_access_reviewer_model?: string | null;
	host_access_auto_approve?: boolean;
	host_access_reviewer_fallback?: boolean;
	usage_sharing?: boolean;
	live_bulletins?: { enabled: boolean };
	features?: FeatureSettings;
};

let featurePatchQueue = Promise.resolve();

/** Run feature writes in invocation order, even when the network reorders responses. */
export function enqueueFeaturePatch<T>(operation: () => Promise<T>): Promise<T> {
	const next = featurePatchQueue.then(operation, operation);
	featurePatchQueue = next.then(() => undefined, () => undefined);
	return next;
}

export function applyFeaturePatch<T extends { features?: FeatureSettings }>(
	current: T | null,
	updated: { features?: FeatureSettings },
): T | null {
	if (!current) return current;
	return {
		...current,
		// PATCH returns the full server feature truth; never carry an omitted Focus value forward.
		features: updated.features,
	};
}

export function confirmsFeaturePatch(patch: SettingsPatch, updated: { features?: FeatureSettings }): boolean {
	if (!updated.features || typeof updated.features !== 'object') return false;
	return Object.entries(patch.features ?? {}).every(([key, value]) => updated.features?.[key as keyof FeatureSettings] === value);
}

/**
 * Which settings reads may still be shown: those begun after the newest one shown and after the last save.
 * A later read alone does not rule out an earlier one, or a server slower than the refresh would never be heard.
 */
export class SettingsSnapshotGate {
	private begun = 0;
	private settled = 0;

	beginRead(): number {
		return ++this.begun;
	}

	acceptsRead(read: number): boolean {
		return read > this.settled;
	}

	showed(read: number): void {
		this.settled = read;
	}

	/** Every read begun so far may hold the values from before the save. */
	saved(): void {
		this.settled = this.begun;
	}
}
