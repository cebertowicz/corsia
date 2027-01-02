import { mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchArtifactPane } from '$lib/api/docs';
import ArtifactPane from './ArtifactPane.svelte';
import { token, user } from '$lib/stores/auth';
import { trackFirstPage } from '$lib/chatFirstPage';

vi.mock('$lib/api/docs', async (importOriginal) => {
	const original = await importOriginal<typeof import('$lib/api/docs')>();
	return { ...original, fetchArtifactPane: vi.fn() };
});

const EMPTY = { nodes: [], needs_attention: [] };

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let props = $state<{ threadId: string }>({ threadId: 'thread-a' });

beforeEach(() => {
	token.set('tok');
	user.set(null);
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.mocked(fetchArtifactPane).mockReset();
	props = { threadId: 'thread-a' };
	// A read left hanging by an earlier test is replaced by a settled one.
	trackFirstPage('thread-a', Promise.resolve());
	trackFirstPage('thread-b', Promise.resolve());
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	token.set(null);
	vi.restoreAllMocks();
});

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (e: unknown) => void;
	const promise = new Promise<T>((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

const flush = async () => {
	for (let i = 0; i < 5; i++) await Promise.resolve();
};

describe('ArtifactPane reads after the chat', () => {
	it('asks for its list only once the chat first page has been shown', async () => {
		const page = deferred<void>();
		trackFirstPage('thread-a', page.promise);
		vi.mocked(fetchArtifactPane).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await flush();
		expect(fetchArtifactPane).not.toHaveBeenCalled();

		page.resolve();
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
	});

	it('still reads its list when the chat first page fails', async () => {
		const page = deferred<void>();
		trackFirstPage('thread-a', page.promise);
		vi.mocked(fetchArtifactPane).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await flush();
		page.reject(new Error('500'));
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
	});

	it('still reads its list, without a tap, when the chat first page it waited for is replaced', async () => {
		const first = deferred<void>();
		trackFirstPage('thread-a', first.promise);
		vi.mocked(fetchArtifactPane).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await flush();
		expect(fetchArtifactPane).not.toHaveBeenCalled();

		// A newer first-page read replaces it; the replaced one is cancelled and settles.
		const second = deferred<void>();
		trackFirstPage('thread-a', second.promise);
		first.resolve();
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
		second.resolve();
	});

	it('does not wait for another chat', async () => {
		trackFirstPage('thread-b', new Promise(() => {}));
		vi.mocked(fetchArtifactPane).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
	});

	it("shows no other chat's list while the new chat's first page loads", async () => {
		vi.mocked(fetchArtifactPane).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await vi.waitFor(() => expect(host.textContent).toContain('show up here'));

		trackFirstPage('thread-b', new Promise(() => {}));
		props.threadId = 'thread-b';
		await flush();
		expect(fetchArtifactPane).toHaveBeenCalledTimes(1);
		expect(host.textContent).not.toContain('show up here');
		expect(host.textContent).toContain('Loading');
	});

	it('reads at once when Retry is pressed while the chat first page is still loading', async () => {
		vi.mocked(fetchArtifactPane).mockRejectedValueOnce(new Error('500')).mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await vi.waitFor(() => expect(host.querySelector('.pane-error')).toBeTruthy());

		trackFirstPage('thread-a', new Promise(() => {}));
		[...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Retry')!.click();
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(2));
	});
});

describe('ArtifactPane one read at a time', () => {
	it('cancels the running read when the chat changes, so two never run at once', async () => {
		vi.mocked(fetchArtifactPane)
			.mockReturnValueOnce(new Promise(() => {}) as never)
			.mockResolvedValue(EMPTY as never);
		component = mount(ArtifactPane, { target: host, props });
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
		const first = vi.mocked(fetchArtifactPane).mock.calls[0][1] as AbortSignal | undefined;
		expect(first?.aborted).toBe(false);

		props.threadId = 'thread-b';
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(2));
		expect(first?.aborted).toBe(true);
		const second = vi.mocked(fetchArtifactPane).mock.calls[1][1] as AbortSignal | undefined;
		expect(second?.aborted).toBe(false);
	});

	it('cancels its read when the pane closes', async () => {
		vi.mocked(fetchArtifactPane).mockReturnValueOnce(new Promise(() => {}) as never);
		component = mount(ArtifactPane, { target: host, props });
		await vi.waitFor(() => expect(fetchArtifactPane).toHaveBeenCalledTimes(1));
		const signal = vi.mocked(fetchArtifactPane).mock.calls[0][1] as AbortSignal | undefined;
		unmount(component);
		component = null;
		expect(signal?.aborted).toBe(true);
	});
});
