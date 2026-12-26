import type { Model } from '$lib/stores/models';
import { fetchCorsiaAgent } from '$lib/utils/conductor';
import { fetchSources, recheckSources, sourceIsReady, type ModelSource } from '$lib/conductorSources';
import { apiFetch } from '$lib/api/request';

export type SetupModel = Model & { is_default?: boolean };
export type TestedProvider = { source: string };

/** Setup and Start share the catalog's readiness, including the selected account. */
export function setupModelWorks(model: SetupModel): boolean {
	if (model.status !== 'ready') return false;
	if (model.connection === 'claude-code' || model.connection === 'codex') {
		return model.runs_on?.find((account) => account.selected)?.status === 'ready';
	}
	return true;
}

/** True when a subscription, a tested API provider or the local model is ready to answer. Setup only reports this; the person picks the model. */
export function hasReadySetupModel(models: SetupModel[], tested: TestedProvider[] = []): boolean {
	return models.some((row) => setupModelWorks(row) && (
		row.connection === 'claude-code' || row.connection === 'codex' || row.connection === 'omlx'
		|| tested.some((test) => row.connection === test.source || row.provider === test.source)
	));
}

/** A ready source counts only when the scoped catalog offers its exact server. */
export function readySetupEndpoint(sources: ModelSource[], models: SetupModel[]): ModelSource | undefined {
	return sources.find((source) => source.source.startsWith('external:') && sourceIsReady(source)
		&& models.some((row) => row.litellm_model?.startsWith(`external@${source.source.slice('external:'.length)}/`) && setupModelWorks(row)));
}

/** The last models read, less any whose own source has since stopped being ready: what is still known when the models can't be read again. */
export function modelsStillOffered(models: SetupModel[], sources: ModelSource[]): SetupModel[] {
	return models.filter((row) => {
		const own = sources.find(({ source }) => source === row.connection
			|| (source.startsWith('external:') && row.litellm_model?.startsWith(`external@${source.slice('external:'.length)}/`)));
		return !own || sourceIsReady(own);
	});
}

/** Read the same scope the CORSIA agent will use, never the unscoped catalog. */
export async function setupCatalog(): Promise<SetupModel[]> {
	const lookup = await fetchCorsiaAgent();
	if (lookup.kind !== 'target') throw new Error('CORSIA agent unavailable');
	const response = await apiFetch(`/api/models?thread_id=${encodeURIComponent(lookup.target.thread_id)}`);
	if (!response.ok) throw new Error(`Model catalog returned ${response.status}`);
	const body: unknown = await response.json();
	if (!body || typeof body !== 'object' || !Array.isArray((body as { models?: unknown }).models)) throw new Error('Model catalog unreadable');
	return (body as { models: SetupModel[] }).models;
}

type SetupCheck = {
	setSources: (sources: ModelSource[]) => void; setSourceError: (error: string) => void;
	getCatalog: () => SetupModel[]; setCatalog: (models: SetupModel[]) => void;
};

/** Read the sources, then the models. A failed check keeps what was last read. A failed strict check (GitHub, an endpoint) still leaves the tools it did check readable, so a picked install can start. */
export async function checkSetupModels(strict: boolean, screen: SetupCheck): Promise<void> {
	let sources: ModelSource[] | undefined;
	try {
		sources = await (strict ? recheckSources() : fetchSources());
		screen.setSources(sources);
		screen.setCatalog(await setupCatalog());
		screen.setSourceError('');
	} catch {
		screen.setSourceError('CORSIA couldn’t check your model sources. Try again.');
		const again = strict ? await fetchSources().catch(() => undefined) : undefined;
		if (again) screen.setSources(again);
		const read = again ?? sources;
		if (read) screen.setCatalog(modelsStillOffered(screen.getCatalog(), read));
	}
}
