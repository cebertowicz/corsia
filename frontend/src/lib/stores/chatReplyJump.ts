import { writable } from 'svelte/store';

/** A reply chip's current target, also used to open a collapsed Focus run. */
export const chatReplyJump = writable<{ threadId: string; messageId: string; seq: number; cid?: string } | null>(null);

/** One message another screen wants its open chat to go to and mark. The chat takes it and clears it; null otherwise. */
export const chatMessageJump = writable<{ threadId: string; messageId: string; seq: number } | null>(null);
