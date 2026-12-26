/** The queue store's reads: what a caller that arrives mid-read gets, and what a sign-out does to one. */
import { get } from "svelte/store";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { token } from "$lib/stores/auth";
import { __reset, checkDecision, followQueue, queue, reload } from "$lib/stores/attentionQueueState.svelte";
import { decisionItem, queueBody } from "../__tests__/fixtures/attentionQueue";

vi.mock("$lib/ws", () => ({ on: () => () => {} }));

const ok = (body: unknown) => ({
  ok: true,
  status: 200,
  json: async (): Promise<unknown> => body,
  headers: { get: () => null },
});

interface HeldCall {
  url: string;
  settle(value: unknown): void;
}

/** Holds every request open and lets each be answered individually. */
function deferredQueue() {
  const calls: HeldCall[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => new Promise<unknown>((resolve) => {
      calls.push({ url, settle: resolve });
    })),
  );
  return {
    calls,
    countFor: (fragment: string) => calls.filter((c) => c.url.includes(fragment)).length,
  };
}

beforeEach(() => {
  __reset();
  token.set("test-bearer");
});

afterEach(() => {
  vi.unstubAllGlobals();
  __reset();
});

describe("attentionQueueState reads", () => {
  it("a caller of checkDecision that arrives during a read waits for the read that began after its call", async () => {
    const net = deferredQueue();
    const decision = decisionItem({ id: "decision-1" });
    const first = reload();
    const checking = checkDecision("decision-1");
    net.calls[0].settle(ok(queueBody(decision, 1, [decision])));
    await first;
    // The read that began after the call has gone out; it answers without the decision.
    expect(net.countFor("/api/attention/queue")).toBe(2);
    net.calls[1].settle(ok(queueBody(null, 0)));
    expect(await checking).toBe("empty");
  });

  it("three callers during one read cause exactly one more read", async () => {
    const net = deferredQueue();
    const first = reload();
    // Three callers arrive during that read; their reads must not start until it ends, and share one more read.
    reload();
    reload();
    reload();
    expect(net.countFor("/api/attention/queue")).toBe(1);
    net.calls[0].settle(ok(queueBody(null, 0)));
    await first;
    expect(net.countFor("/api/attention/queue")).toBe(2);
    await Promise.resolve();
    expect(net.countFor("/api/attention/queue")).toBe(2);
  });

  it("signing out during a read leaves the queue empty, and no later answer fills it", async () => {
    const net = deferredQueue();
    const decision = decisionItem({ id: "decision-1" });
    const reading = reload();
    token.set(null);
    net.calls[0].settle(ok(queueBody(decision, 1, [decision])));
    await reading;
    await Promise.resolve();
    expect(get(queue).items).toEqual([]);
    expect(net.countFor("/api/attention/queue")).toBe(1);
  });

  it("a person who signs in while the queue is followed gets their own read, and none after it stops", async () => {
    const net = deferredQueue();
    const reads = () => net.countFor("/api/attention/queue");
    token.set(null);
    const stop = followQueue();
    expect(reads()).toBe(0);
    token.set("next-bearer");
    expect(reads()).toBe(1);
    stop();
    token.set(null);
    token.set("third-bearer");
    expect(reads()).toBe(1);
  });
});
