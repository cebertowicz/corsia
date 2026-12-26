/**
 * The one logical owner of the attention queue's client state: the server
 * queue and whether the last read failed. The plan's decision rows read it;
 * it is kept current while a plan pane is shown. Activity keeps its own read
 * of the same server queue.
 */
import { derived, get, writable } from "svelte/store";
import { fetchAttentionQueue, type AttentionQueue } from "$lib/api/attentionQueue";
import { on } from "$lib/ws";
import { token } from "$lib/stores/auth";

export const EMPTY: AttentionQueue = { current: null, count: 0, items: [] };

export const queue = writable<AttentionQueue>(EMPTY);

/**
 * The queue the user works: the server's order, with its head as `current`.
 */
export const visibleQueue = derived(queue, ($queue) => {
  return {
    current: $queue.items[0] ?? null,
    count: $queue.count,
    items: $queue.items,
  } satisfies AttentionQueue;
});

export const stale = writable(false);

/** Test seam: reset every module-scoped fact between cases. */
export function __reset(): void {
  queue.set(EMPTY);
  stale.set(false);
  inFlight = null;
  queued = null;
  identityGeneration += 1;
}

let inFlight: Promise<void> | null = null;
/** The one read that starts when the running one ends, shared by every caller that arrives meanwhile. */
let queued: Promise<void> | null = null;

/**
 * Bumped whenever the signed-in identity changes. A response already in flight
 * for the previous identity is inadmissible: without this, a slow read issued
 * before sign-out could repopulate the queue afterwards.
 */
let identityGeneration = 0;

/** Everything belonging to one identity, dropped in one place. */
function clearForIdentityChange(): void {
  identityGeneration += 1;
  inFlight = null;
  queued = null;
  queue.set(EMPTY);
  stale.set(false);
}

// The token store is the identity of record, so every consumer of the queue
// clears together rather than each surface remembering to.
let sawToken = false;
token.subscribe((value) => {
  if (!value) {
    if (sawToken) clearForIdentityChange();
    sawToken = false;
    return;
  }
  if (!sawToken) sawToken = true;
});

export type DecisionCheck = "live" | "empty" | "unavailable";

/**
 * Re-reads the queue and says whether a decision still waits (with no id, whether any does), so a plan row that
 * opens Activity at it can say it closed instead. `unavailable`: the read failed.
 */
export async function checkDecision(itemId?: string): Promise<DecisionCheck> {
  await reload();
  const items = get(visibleQueue);
  const current = itemId ? items.items.find((item) => item.external_id === itemId) ?? null : items.current;
  if (!current) return get(stale) ? "unavailable" : "empty";
  return "live";
}

/**
 * Re-reads the canonical queue. Concurrent callers share the one request; a
 * caller that arrives while a read is running waits for the read that starts
 * after it — and only for that one, never for reads chained behind it.
 */
export async function reload(): Promise<void> {
  if (inFlight) {
    const generation = identityGeneration;
    queued ??= inFlight.then(() => {
      if (generation !== identityGeneration) return;
      queued = null;
      return reload();
    });
    return queued;
  }
  const bearer = get(token);
  if (!bearer) {
    // No identity means nothing may be shown. Returning early here is what
    // left the previous user's question on screen after sign-out.
    clearForIdentityChange();
    return;
  }
  const generation = identityGeneration;
  inFlight = (async () => {
    try {
      const next = await fetchAttentionQueue();
      if (generation !== identityGeneration) return;
      if (!Array.isArray(next?.items)) throw new Error("malformed queue");
      queue.set(next);
      stale.set(false);
    } catch {
      if (generation !== identityGeneration) return;
      stale.set(true);
    } finally {
      if (generation !== identityGeneration) return;
      inFlight = null;
    }
  })();
  return inFlight;
}

/**
 * Keeps the queue current while a plan pane is shown: reads now, reads again
 * after each event that can settle, answer or raise a decision, and reads
 * when the pane is shown to a person who has just signed in. Returns the
 * function that stops all of it. These are the reads the removed attention
 * dock made.
 */
export function followQueue(): () => void {
  void reload();
  const offs = [
    on("plans_changed", () => void reload()),
    on("held_reply_changed", () => void reload()),
    on("connected", () => void reload()),
  ];
  // Signing in while the pane is shown reads the new identity's queue. The
  // first call, which comes at once on subscribing, must not read.
  let lastToken = get(token);
  const offToken = token.subscribe((value) => {
    if (value === lastToken) return;
    lastToken = value;
    if (value) void reload();
  });
  return () => {
    for (const off of offs) off();
    offToken();
  };
}
