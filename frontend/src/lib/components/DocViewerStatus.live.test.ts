import { afterEach, expect, it, vi } from 'vitest';
import { mount, unmount, flushSync } from 'svelte';
import * as Y from 'yjs';
import DocViewerStatus from './DocViewerStatus.svelte';
import { CONNECTION_LINE_MIN_MS } from './DocLiveStatus.svelte';
import { WRITE_STUCK_AFTER_MS } from '$lib/stores/deviceSaveWatch';
import { LiveDocumentSession } from '$lib/stores/liveDocumentSession';

let component: ReturnType<typeof mount> | null;
let host: HTMLElement;
let session: LiveDocumentSession;
const copy = vi.fn().mockResolvedValue(undefined);
afterEach(async () => {
	if (component) { await unmount(component); component = null; }
	host?.remove(); session?.destroy(); session?.doc.destroy();
	vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); copy.mockClear();
});
function setup(send: (frame: Record<string, unknown>) => boolean = () => true) {
	vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
	const doc = new Y.Doc(); doc.getText('text').insert(0, 'live text');
	session = new LiveDocumentSession({ doc, artifactId: 'artifact', storeId: 'store', writable: true, send });
	session.connection = 'connected';
}
function render(overrides: Record<string, unknown> = {}) {
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(DocViewerStatus, { target: host, props: {
		liveSession: session, ready: true, stale: false, readonly: false, commentCount: 0,
		artifactId: null, targetInstanceId: 'tab', freshness: null, onOpenComments: () => {},
		...overrides,
	} }); flushSync();
}
// The recovery drawer is portaled to the body, after the host, so the last match is the drawer's own control, never a closing dialog's.
const button = (text: string) => [...document.querySelectorAll('button')].filter(button => button.textContent?.trim() === text).at(-1)!;
const recoveryButton = (text: string) => [...document.body.querySelectorAll<HTMLButtonElement>('[data-adaptive-drawer] button, .popover button')].find(button => button.textContent?.trim() === text)!;

it('keeps the connected line quiet and reports a failed device copy while disconnected', async () => {
	setup(); render(); expect(host.textContent).not.toContain('Disconnected');
	session.deviceError = 'quota refused'; session.disconnected(); flushSync();
	expect(host.textContent).toContain("Disconnected · changes aren't saved; keep this tab open");
	button('Copy text').click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('live text'));
});
it('reports a successfully persisted disconnected copy and same-store reconnection', () => {
	vi.useFakeTimers(); setup(); session.attachDevice({ saved: true, subscribe: () => () => {} } as any, []);
	session.disconnected(); render();
	expect(host.textContent).toContain('Disconnected · changes stay on this device');
	session.reconnecting(); flushSync();
	expect(host.textContent).toContain('Disconnected · changes stay on this device');
	passTime(CONNECTION_LINE_MIN_MS); expect(host.textContent).toContain('Reconnecting…');
});

/** A device copy whose saved flag a test drives, the way the store's own writes do. */
function deviceCopy() {
	let listener: (() => void) | null = null;
	const copy = { saved: true, error: '', subscribe: (run: () => void) => { listener = run; return () => { listener = null; }; } };
	return {
		copy,
		write: (saved: boolean) => { copy.saved = saved; listener?.(); },
		/** The store failing after it was attached, as a write abort or a closed connection does. */
		fail: (error: string) => { copy.error = error; copy.saved = false; listener?.(); },
	};
}
const SETTLED_LINE = 'Disconnected · changes stay on this device';
const UNSAVED_LINE = "Disconnected · changes aren't saved; keep this tab open";

it('never changes the disconnected wording for device writes that begin and finish inside the settling window', () => {
	vi.useFakeTimers(); setup();
	const { copy, write } = deviceCopy();
	session.attachDevice(copy as any, []); session.disconnected(); render();
	for (let keystroke = 0; keystroke < 12; keystroke += 1) {
		write(false); flushSync();
		expect(host.textContent).toContain(SETTLED_LINE);
		expect(host.textContent).not.toContain(UNSAVED_LINE);
		expect(button('Copy text')).toBeUndefined();
		passTime(250);
		write(true); flushSync(); passTime(150);
		expect(host.textContent).toContain(SETTLED_LINE);
	}
	expect(button('Copy text')).toBeUndefined();
});
it('says the copy is not saved once a device write stays open past the settling window, and holds each wording', () => {
	vi.useFakeTimers(); setup();
	const { copy, write } = deviceCopy();
	session.attachDevice(copy as any, []); session.disconnected(); render();
	write(false); flushSync();
	passTime(WRITE_STUCK_AFTER_MS - 200); expect(host.textContent).toContain(SETTLED_LINE);
	passTime(200); expect(host.textContent).toContain(UNSAVED_LINE);
	expect(button('Copy text')).toBeDefined();
	write(true); flushSync();
	expect(host.textContent).toContain(UNSAVED_LINE);
	passTime(CONNECTION_LINE_MIN_MS - 100); expect(host.textContent).toContain(UNSAVED_LINE);
	passTime(100); expect(host.textContent).toContain(SETTLED_LINE);
});
it('says the copy is not saved the moment its store fails after it was attached', () => {
	vi.useFakeTimers(); setup();
	const { copy, fail } = deviceCopy();
	session.attachDevice(copy as any, []); session.disconnected(); render();
	passTime(CONNECTION_LINE_MIN_MS); expect(host.textContent).toContain(SETTLED_LINE);
	fail('Device write was aborted'); flushSync();
	expect(host.textContent).toContain(UNSAVED_LINE);
	expect(button('Copy text')).toBeDefined();
});
it('says the copy is not saved at once when its store fails inside the line\'s minimum time', () => {
	vi.useFakeTimers(); setup();
	const { copy, fail } = deviceCopy();
	session.attachDevice(copy as any, []); session.disconnected(); render();
	expect(host.textContent).toContain(SETTLED_LINE);
	passTime(100); fail('Device write was aborted'); flushSync();
	expect(host.textContent).toContain(UNSAVED_LINE);
	expect(button('Copy text')).toBeDefined();
});
const REFUSED_UNSAVED = "Changes aren't saved on this device; keep this tab open.";
const refusedNow = { code: 'store_unavailable', title: 'Live editing is unavailable for this document.', message: 'Not right now.' } as const;
it('says the copy is not saved while a refused document can still be typed in, then clears after its minimum time', () => {
	vi.useFakeTimers(); setup();
	const { copy: device, write, fail } = deviceCopy();
	session.attachDevice(device as any, []); session.refuse(refusedNow); render();
	expect(host.textContent).toContain(refusedNow.title);
	expect(host.textContent).not.toContain(REFUSED_UNSAVED);
	fail('Device write was aborted'); flushSync();
	expect(host.textContent).toContain(REFUSED_UNSAVED);
	button('Copy text').click(); expect(copy).toHaveBeenCalledWith('live text');
	device.error = ''; write(true); flushSync();
	passTime(CONNECTION_LINE_MIN_MS - 100); expect(host.textContent).toContain(REFUSED_UNSAVED);
	passTime(100); expect(host.textContent).not.toContain(REFUSED_UNSAVED);
});
it('says so while refused once a device write stays open past the settling window', () => {
	vi.useFakeTimers(); setup();
	const { copy: device, write } = deviceCopy();
	session.attachDevice(device as any, []); session.refuse(refusedNow); render();
	write(false); flushSync();
	passTime(WRITE_STUCK_AFTER_MS - 100); expect(host.textContent).not.toContain(REFUSED_UNSAVED);
	passTime(100); expect(host.textContent).toContain(REFUSED_UNSAVED);
	passTime(100); write(true); flushSync();
	passTime(CONNECTION_LINE_MIN_MS - 200); expect(host.textContent).toContain(REFUSED_UNSAVED);
	passTime(100); expect(host.textContent).not.toContain(REFUSED_UNSAVED);
});
it('moves between the disconnected and refused warnings at once, showing one of them at a time', () => {
	vi.useFakeTimers(); setup(); session.deviceError = 'quota refused';
	session.disconnected(); render(); expect(host.textContent).toContain(UNSAVED_LINE);
	session.refuse(refusedNow); flushSync();
	expect(host.textContent).toContain(REFUSED_UNSAVED); expect(host.textContent).not.toContain(UNSAVED_LINE);
	session.disconnected(); flushSync();
	expect(host.textContent).toContain(UNSAVED_LINE); expect(host.textContent).not.toContain(REFUSED_UNSAVED);
});
it('leaves the refusal alone when a damaged store made the document read-only', () => {
	setup(); session.deviceError = 'quota refused';
	session.refuse({ ...refusedNow, code: 'store_damaged' }); render();
	expect(host.textContent).toContain(refusedNow.title);
	expect(host.textContent).not.toContain(REFUSED_UNSAVED);
});
/** The session's own answer to a reopen: the connection is back. */
function connectAgain() { session.opened(Y.encodeStateAsUpdate(new Y.Doc()), Y.encodeStateVector(new Y.Doc())); flushSync(); }
it('keeps the disconnected line its minimum time when the connection returns sooner', () => {
	vi.useFakeTimers(); setup(); render();
	session.disconnected(); flushSync();
	expect(host.textContent).toContain(SETTLED_LINE);
	passTime(500); connectAgain();
	expect(host.textContent).toContain(SETTLED_LINE);
	passTime(CONNECTION_LINE_MIN_MS - 500 - 100); expect(host.textContent).toContain(SETTLED_LINE);
	passTime(100); expect(host.textContent).not.toContain('Disconnected');
});
it('keeps Reconnecting its minimum time when the connection opens right after it, then clears it', () => {
	vi.useFakeTimers(); setup(); render();
	session.disconnected(); flushSync(); passTime(CONNECTION_LINE_MIN_MS + 500);
	session.reconnecting(); flushSync(); expect(host.textContent).toContain('Reconnecting…');
	passTime(100); connectAgain(); expect(host.textContent).toContain('Reconnecting…');
	passTime(CONNECTION_LINE_MIN_MS - 100 - 100); expect(host.textContent).toContain('Reconnecting…');
	passTime(100); expect(host.textContent).not.toContain('Reconnecting…');
	expect(host.textContent).not.toContain('Disconnected');
});
it('counts the minimum from when a wording appeared, not from when it last changed underneath', () => {
	vi.useFakeTimers(); setup(); render();
	session.disconnected(); flushSync(); passTime(1500);
	session.reconnecting(); flushSync(); connectAgain();
	passTime(499); expect(host.textContent).toContain('Disconnected');
	passTime(1); expect(host.textContent).not.toContain('Disconnected');
});
const SETTLING = 'Still saving. If it doesn’t finish, open Details to reload the latest version.';
// The wait before the notice; real timers elsewhere in this file, so each case turns fake timers on and the afterEach above restores them.
function passTime(ms: number) { vi.advanceTimersByTime(ms); flushSync(); }

it('says nothing at 1.9 s of an unsettled write, shows the notice at 2.1 s, and drops it once the write settles', () => {
	vi.useFakeTimers(); setup(); session.pending = true; render();
	passTime(WRITE_STUCK_AFTER_MS - 100); expect(host.textContent).not.toContain('Still saving. If it doesn’t finish'); expect(button('Details')).toBeUndefined();
	passTime(200); expect(host.textContent).toContain(SETTLING); expect(button('Details')).toBeDefined();
	session.handle({ type: 'doc_saved', artifact_id: 'artifact', store_id: 'store', pending: false }); flushSync();
	expect(host.textContent).not.toContain('Still saving. If it doesn’t finish'); expect(button('Details')).toBeUndefined();
});
it('restarts the wait when a settled write is followed by another, so a run of saves never shows the notice', () => {
	vi.useFakeTimers(); setup(); render();
	for (let save = 0; save < 5; save += 1) {
		session.handle({ type: 'doc_pending', artifact_id: 'artifact', store_id: 'store', pending: true }); flushSync(); passTime(1500);
		expect(host.textContent).not.toContain('Still saving. If it doesn’t finish');
		session.handle({ type: 'doc_pending', artifact_id: 'artifact', store_id: 'store', pending: false }); flushSync();
		expect(host.textContent).not.toContain('Still saving. If it doesn’t finish');
	}
});
it('keeps counting a stuck write through unrelated updates to the session', () => {
	vi.useFakeTimers(); setup(); session.pending = true; render();
	passTime(WRITE_STUCK_AFTER_MS - 500); expect(host.textContent).not.toContain('Still saving. If it doesn’t finish'); session.reconnecting(); flushSync();
	passTime(600); expect(host.textContent).toContain(SETTLING);
});
it('opens Details for a held write without the settling guidance until the wait has passed', () => {
	vi.useFakeTimers(); setup(); session.pending = true;
	session.held = { corsia_text: 'kept CORSIA', file_text: 'outside file', candidate_text: 'candidate', choice_pending: false };
	render(); passTime(WRITE_STUCK_AFTER_MS - 100);
	expect(host.textContent).not.toContain('Still saving. If it doesn’t finish');
	button('Details').click(); flushSync();
	expect(document.body.textContent).toContain('outside file'); expect(document.body.textContent).not.toContain('Show the latest version before you save again.');
	passTime(200);
	expect(document.body.textContent).toContain('Show the latest version before you save again.');
});
it('shows the approved settling row and offers reading and copying without a second write', async () => {
	vi.useFakeTimers(); setup(); session.pending = true;
	const retry = vi.spyOn(session, 'retry'); const flush = vi.spyOn(session, 'flush');
	render(); passTime(2100); expect(host.textContent).toContain('Still saving. If it doesn’t finish, open Details to reload the latest version.');
	button('Details').click(); flushSync();
	expect(document.body.textContent).toContain('Show the latest version before you save again.');
	vi.useRealTimers();
	button('Copy text').click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('live text'));
	expect(retry).not.toHaveBeenCalled(); expect(flush).not.toHaveBeenCalled(); expect(button('Retry')).toBeUndefined();
});
it('retries a server-store refusal explicitly and keeps the row after a refused retry', async () => {
	setup(); session.storeError = 'disk full'; const retry = vi.spyOn(session, 'retry').mockRejectedValue(new Error('still full'));
	render(); expect(host.textContent).toContain('Not saved on the server: disk full');
	button('Retry').click(); await vi.waitFor(() => expect(document.body.textContent).toContain('still full'));
	expect(retry).toHaveBeenCalledOnce(); expect(session.storeError).toBe('disk full');
});
it('keeps both held texts and candidate copyable and asks before each choice', async () => {
	setup(); session.held = { corsia_text: 'kept CORSIA', file_text: 'outside file', candidate_text: 'candidate', choice_pending: false };
	const choose = vi.spyOn(session, 'choose').mockResolvedValue({ type: 'doc_saved' }); render();
	expect(host.textContent).toContain('Couldn’t save because this document changed during the save. Open Details to choose which text to keep.');
	button('Details').click(); flushSync();
	for (const [label, text] of [['Copy CORSIA text', 'kept CORSIA'], ['Copy file text', 'outside file'], ['Copy interrupted text', 'candidate']]) {
		button(label).click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith(text));
	}
	for (const [label, choice] of [['Keep CORSIA text, overwrite the file', 'corsia'], ["Use the file's text, replace CORSIA text", 'file']]) {
		await vi.waitFor(() => expect(button(label).disabled).toBe(false));
		recoveryButton(label).click(); flushSync(); expect(choose).not.toHaveBeenCalled();
		button('Cancel').click(); flushSync(); expect(session.held?.file_text).toBe('outside file');
		recoveryButton(label).click(); flushSync();
		const dialog = [...document.body.querySelectorAll('.modal[role="alertdialog"]')].at(-1)!;
		[...dialog.querySelectorAll('button')].find(item => item.textContent?.trim() === label)!.click();
		await vi.waitFor(() => expect(choose).toHaveBeenCalledWith(choice)); choose.mockClear();
	}
});
it('retains an old-store copy through a cancelled or refused replacement and never merges it automatically', async () => {
	setup(); session.recovery = [{ storeId: 'old', text: 'old local copy' }];
	const replace = vi.spyOn(session, 'replace').mockRejectedValue(new Error('replace refused')); render();
	expect(host.textContent).toContain('This document was reset on the server. Your unsaved text is on this device.');
	button('Details').click(); flushSync(); recoveryButton('Replace with my text').click(); flushSync();
	expect(replace).not.toHaveBeenCalled(); button('Cancel').click(); flushSync();
	expect(session.recovery[0].text).toBe('old local copy'); recoveryButton('Replace with my text').click(); flushSync();
	const dialog = [...document.body.querySelectorAll('.modal[role="alertdialog"]')].at(-1)!;
	[...dialog.querySelectorAll('button')].find(item => item.textContent?.trim() === 'Replace with my text')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('replace refused'));
	expect(session.text.toString()).toBe('live text'); expect(session.recovery[0].text).toBe('old local copy');
});

function blockers(pending = false) {
	session.admitFailures({ type: 'doc_opened', live: true, artifact_id: 'artifact', store_id: 'store', setup_incarnation: 'manager' });
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', kind: 'publication_failed',
		blocking: true, failure_generation: 3, message: '{"detail":"private fixture publication"}' });
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', kind: 'setup_failed',
		blocking: true, setup_incarnation: 'manager', setup_revision: 1, message: 'private fixture setup' });
	session.pending = pending;
}

it('keeps settling precedence and two neutral blockers with one disabled Retry and full text Copy', async () => {
	vi.useFakeTimers(); setup(); blockers(true);
	const retry = vi.spyOn(session, 'retry'), flush = vi.spyOn(session, 'flush');
	render(); passTime(2100); vi.useRealTimers();
	expect(host.textContent).toContain('Still saving. If it doesn’t finish');
	expect(host.textContent).toContain("Live updates couldn't be shared for this document.");
	expect(host.textContent).toContain("Live editing couldn't start for this document.");
	expect(host.textContent).not.toContain('private fixture');
	expect(host.textContent).not.toContain('Not saved');
	const retries = [...host.querySelectorAll('button')].filter(item => item.textContent?.trim() === 'Retry');
	expect(retries).toHaveLength(1); expect(retries[0].disabled).toBe(true);
	retries[0].click(); expect(retry).not.toHaveBeenCalled(); expect(flush).not.toHaveBeenCalled();
	button('Copy text').click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('live text'));
});

it.each(['held', 'readonly'])('disables the single blocker Retry for %s without losing Copy', async state => {
	setup(); blockers();
	if (state === 'held') session.held = { corsia_text: 'live text', file_text: 'outside', candidate_text: 'candidate', choice_pending: false };
	else session.writable = false;
	const retry = vi.spyOn(session, 'retry'); render();
	expect(button('Retry').disabled).toBe(true); button('Retry').click(); expect(retry).not.toHaveBeenCalled();
	button('Copy text').click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('live text'));
});

it('bounds three blocker lines to two plus the remaining count', () => {
	setup(); blockers();
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', kind: 'store_refused', blocking: true, failure_generation: 4, message: 'disk fixture' });
	render(); expect(host.textContent).toContain('Not saved on the server: disk fixture');
	expect(host.textContent).toContain("Live updates couldn't be shared for this document.");
	expect(host.textContent).toContain('+1 more');
	expect(host.textContent).not.toContain("Live editing couldn't start for this document.");
});

it('uses enabled canonical Retry without leaking matched request reasons into the action row', async () => {
	const frames: Record<string, unknown>[] = [];
	setup(frame => { frames.push(frame); return true; }); blockers(); render();
	const retry = vi.spyOn(session, 'retry');
	expect(button('Retry').disabled).toBe(false);
	button('Retry').click(); await vi.waitFor(() => expect(retry).toHaveBeenCalledOnce());
	const request = frames.find(frame => frame.type === 'doc_flush')!;
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', request_id: request.request_id as string,
		kind: 'publication_failed', message: '{"detail":"private fixture request"}' });
	await vi.waitFor(() => expect(document.body.querySelector('[role="alert"]')?.textContent).toBe("Live updates couldn't be shared for this document."));
	expect(document.body.textContent).not.toContain('private fixture');
	button('Copy text').click(); await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('live text'));
});

it('offers no Retry when the only line is a file gone outside CORSIA, and offers it again beside another failure', () => {
	setup();
	session.admitFailures({ type: 'doc_opened', live: true, artifact_id: 'artifact', store_id: 'store', setup_incarnation: 'manager' });
	const gone = 'This document was deleted or moved outside CORSIA. Your text stays here until you close it.';
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', kind: 'file_gone', blocking: true, failure_generation: 5, message: gone });
	render(); expect(host.textContent).toContain(gone);
	expect(button('Retry')).toBeUndefined(); expect(button('Copy text')).toBeDefined();
	session.handle({ type: 'doc_error', artifact_id: 'artifact', store_id: 'store', kind: 'store_refused', blocking: true, failure_generation: 6, message: 'disk fixture' });
	flushSync(); expect(button('Retry')).toBeDefined();
});

it('marks a file gone outside CORSIA and keeps it in view when other failures fold away', () => {
	setup();
	session.admitFailures({ type: 'doc_opened', live: true, artifact_id: 'artifact', store_id: 'store', setup_incarnation: 'manager' });
	const gone = 'This document was deleted or moved outside CORSIA. Your text stays here until you close it.';
	const fail = (kind: string, failure_generation: number, message: string) => session.handle({ type: 'doc_error',
		artifact_id: 'artifact', store_id: 'store', kind, blocking: true, failure_generation, message });
	fail('store_refused', 5, 'disk fixture'); fail('publication_failed', 6, 'publish fixture'); fail('file_gone', 7, gone);
	render();
	const lines = [...host.querySelectorAll('.live-block span')];
	expect(lines[0].textContent).toBe(gone);
	expect(lines.map(line => line.classList.contains('gone'))).toEqual([true, false, false]);
	expect(lines[2].textContent).toBe('+1 more');
	// Each line reads apart from the next.
	const text = lines[0].closest('.live-block')!.textContent!.replace(/\s+/g, ' ');
	expect(text).toContain(`${gone} ${lines[1].textContent} +1 more`);
});
