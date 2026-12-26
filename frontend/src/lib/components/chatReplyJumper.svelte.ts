import { onDestroy, untrack } from 'svelte';
import { fromStore } from 'svelte/store';
import { chatMessageJump } from '$lib/stores/chatReplyJump';
import { activeThreadId } from '$lib/stores/threads';
import { toasts } from '$lib/stores/toast';
import { createChatReplyJumper, type JumpPort } from './chatReplyJump';

/** Resume queued navigation when the selected thread, pager or a Focus run read settles. */
export function useChatReplyJumper(port: JumpPort) {
	const jumper = createChatReplyJumper({ ...port, missed: () => toasts.show('That message is no longer in this chat, so only the chat was opened.') });
	const activeThread = fromStore(activeThreadId);
	const asked = fromStore(chatMessageJump);
	$effect(() => {
		const message = asked.current;
		if (!message || message.threadId !== activeThread.current) return;
		chatMessageJump.set(null);
		untrack(() => jumper.jumpToMessage(message));
	});
	$effect(() => {
		activeThread.current; port.pager().loading; port.pager().error; port.loads(); port.firstPageMissing();
		jumper.resume();
	});
	onDestroy(jumper.cancel);
	return jumper.jump;
}
