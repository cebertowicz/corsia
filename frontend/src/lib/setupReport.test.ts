import { afterEach, describe, expect, it, vi } from 'vitest';

import { withReportAction, type SetupReportRow } from './setupReport';

describe('withReportAction', () => {
	afterEach(() => { vi.unstubAllGlobals(); delete (window as Window & { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__; });
	const rows = (): SetupReportRow[] => [{ key: 'codex', name: 'Codex', reference: 'ref-1' }];

	it('adds Save a report only to a reportable row that has a reference', () => {
		expect(withReportAction({ key: 'codex', name: 'Codex', meta: '', reportable: true, reference: 'ref-1', more: [{ label: 'Other', run: () => undefined }] }, rows).more?.map((item) => item.label)).toEqual(['Other', 'Save a report']);
		expect(withReportAction({ key: 'codex', name: 'Codex', meta: '', reportable: true }, rows).more).toBeUndefined();
		expect(withReportAction({ key: 'codex', name: 'Codex', meta: '', reference: 'ref-1' }, rows).more).toBeUndefined();
	});

	it('reads the rows when the report is saved, not when the row is built', () => {
		const read = vi.fn(rows);
		const row = withReportAction({ key: 'codex', name: 'Codex', meta: '', reportable: true, reference: 'ref-1' }, read);
		expect(read).not.toHaveBeenCalled();
		row.more?.[0].run();
		expect(read).toHaveBeenCalledOnce();
	});

	it('hands the row what to say when the save is refused, and nothing when it worked', async () => {
		vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ text: 'details' }))));
		const invoke = vi.fn<() => Promise<void>>().mockRejectedValueOnce(new Error('refused')).mockResolvedValueOnce();
		(window as Window & { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__ = { invoke };
		const save = withReportAction({ key: 'codex', name: 'Codex', meta: '', reportable: true, reference: 'ref-1' }, rows).more![0].run;
		expect(await save()).toBe('CORSIA couldn’t save the report. Try again.');
		expect(await save()).toBe('');
		expect(invoke).toHaveBeenCalledTimes(2);
	});
});
