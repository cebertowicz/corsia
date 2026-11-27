import { flushSync, mount, unmount } from 'svelte';
import { describe, expect, it } from 'vitest';
import EmailSendBar from './EmailSendBar.svelte';

describe('EmailSendBar observed state', () => {
	for (const [observedState, expected] of [['sent', 'Sent'], ['discarded', 'Not sent. This draft is marked as not to send.']] as const) {
		it(`shows the existing ${observedState} state`, () => {
			const host = document.body.appendChild(document.createElement('div'));
			const component = mount(EmailSendBar, { target: host, props: { artifactId: 'draft', text: () => '', observedState } });
			flushSync();
			expect(host.textContent).toContain(expected);
			expect(host.textContent).not.toContain('Send now');
			unmount(component);
			host.remove();
		});
	}

	it('leaves the existing step unchanged when the observed state is open', () => {
		const host = document.body.appendChild(document.createElement('div'));
		const component = mount(EmailSendBar, { target: host, props: { artifactId: 'draft', text: () => '', initialState: 'sent', observedState: 'open' } });
		flushSync();
		expect(host.textContent).toContain('Sent');
		expect(host.textContent).not.toContain('Send now');
		unmount(component);
		host.remove();
	});
});
