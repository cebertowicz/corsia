import { flushSync, mount, tick, unmount } from "svelte";
import { get } from "svelte/store";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ThreadPlanPane from "$lib/components/plans/ThreadPlanPane.svelte";
import PlanHeadControls from "$lib/components/plans/PlanHeadControls.svelte";
import headSource from "$lib/components/plans/PlanHeadControls.svelte?raw";
import { resetPlanRuntimeForTests } from "$lib/stores/plans.svelte";
import { resetObserversForTests } from "$lib/stores/planQuery.svelte";
import { token } from "$lib/stores/auth";
import { connectionState } from "$lib/stores/connection";
import { activeThreadId } from "$lib/stores/threads";
import { threadWorkspaces } from "$lib/stores/artifactWorkspace";
import type { OperatorEnvelope } from "$lib/api/plans";
import type { AttentionQueueItem } from "$lib/api/attentionQueue";
import { SOURCE, decisionItem, heldReplyItem, queueBody } from "./fixtures/attentionQueue";
import { EMPTY_DISTRIBUTION, operatorNode, planDisplay } from "./fixtures/operatorPlan";
import {
  blockedPlanTree,
  pausedPlanTree,
  type PlanTreeShape,
} from "./fixtures/blockedPlanTree";

/** Past the old 45 s refresh loop: a timer-driven read would land inside it. */
const NO_POLL_WINDOW_MS = 60_000;

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let head: Record<string, unknown> | null = null;
/**
 * Every listener an event has, callable so `wsListeners.get(event)?.(data)` fires them all: the pane and the plan
 * store both listen to `plans_changed`, and each keeps its own listener.
 */
type WsEvent = ((data: unknown) => void) & { fns: ((data: unknown) => void)[] };

let wsListeners: Map<string, WsEvent>;

const emit = vi.hoisted(() => vi.fn());
vi.mock("$lib/product_events", () => ({ emitProductEvent: emit }));
vi.mock("$lib/ws", () => ({
  on: (event: string, cb: (data: unknown) => void) => {
    let entry = wsListeners.get(event);
    if (!entry) {
      const fns: ((data: unknown) => void)[] = [];
      entry = Object.assign((data: unknown) => {
        for (const fn of [...fns]) fn(data);
      }, { fns });
      wsListeners.set(event, entry);
    }
    const listeners = entry;
    listeners.fns.push(cb);
    return () => {
      const at = listeners.fns.indexOf(cb);
      if (at >= 0) listeners.fns.splice(at, 1);
    };
  },
}));

function envelope(
  threadId: string,
  over: Partial<OperatorEnvelope["plans"][number]["progress"]> = {},
): OperatorEnvelope {
  return {
    contract_version: 2,
    as_of: "now",
    target: { kind: "thread", id: threadId, label: "Thread" },
    revision_token: `rev-${threadId}`,
    attention: { awaiting_count: 0 },
    plans: [
      {
        plan: {
          id: `plan-${threadId}`,
          owner_kind: "thread",
          owner_id: threadId,
          state: "active",
          revision: 1,
          updated_at: "now",
        },
        owner: { label: "Thread", project_id: null, thread_id: threadId },
        progress: { done: 1, total: 2, open: 1, open_above: over.open_above ?? over.open ?? 1, liveness: "advancing", distribution: { ...EMPTY_DISTRIBUTION, active: 1 }, ...over },
        display: planDisplay("working", "active"),
        oversize: null,
        current_node_ids: ["step-1"],
        next_node_ids: [],
        folds: [],
        root_count: 1,
        nodes: [operatorNode({
          id: "step-1",
          title: `Step for ${threadId}`,
          state: "active",
          executor: { thread_id: threadId, label: "Thread" },
        })],
      },
    ],
  };
}

/** The step hands its work to a child thread, so rows that thread raises are this plan's to open. */
function withChildThread(payload: OperatorEnvelope): OperatorEnvelope {
  const node = payload.plans[0].nodes[0];
  node.child = {
    available: true,
    plan_id: "plan-child-worker",
    thread_id: "child-worker",
    progress: { done: 0, total: 1, open: 1, open_above: 1, liveness: "advancing", distribution: { ...EMPTY_DISTRIBUTION } },
  };
  return payload;
}

function routedFetch(routes: Record<string, () => unknown>) {
  const calls: string[] = [];
  const fn = vi.fn(async (url: string) => {
    calls.push(url);
    const key = Object.keys(routes).find((r) => url.includes(r));
    if (!key)
      return {
        ok: false,
        status: 404,
        json: async () => null,
        headers: { get: () => null },
      };
    return routes[key]();
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

function ok(body: unknown, etag = '"e1"') {
  return {
    ok: true,
    status: 200,
    json: async (): Promise<unknown> => body,
    headers: { get: (k: string) => (k === "ETag" ? etag : null) },
  };
}

function mockFetch(
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
) {
  const response = {
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(body),
    text: () =>
      Promise.resolve(typeof body === "string" ? body : JSON.stringify(body)),
    headers: { get: (key: string) => headers[key] ?? null },
  };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response));
}

/** The pane plus the count and Pause its host header renders (section cap or drawer). */
function mountWithHead(threadId: string) {
  const cap = document.createElement("div");
  cap.className = "plan-cap";
  host.appendChild(cap);
  head = mount(PlanHeadControls, { target: cap, props: { threadId } });
  return mount(ThreadPlanPane, { target: host, props: { threadId } });
}

async function settle() {
  await tick();
  flushSync();
  await new Promise((r) => setTimeout(r, 0));
  flushSync();
  await new Promise((r) => setTimeout(r, 0));
  flushSync();
}

/** The blocked (or whole-plan paused) thread plan the server would project. */
function treeEnvelope(shape: PlanTreeShape, paused: boolean): OperatorEnvelope {
  const payload = envelope("t1", {
    done: 1,
    total: 3,
    liveness: paused ? "paused" : "blocked",
  });
  const entry = payload.plans[0];
  entry.plan.state = paused ? "paused" : "active";
  entry.display = paused
    ? planDisplay("waiting", "waiting")
    : planDisplay("needs_you", "human-review");
  entry.current_node_ids = shape.currentNodeIds;
  entry.next_node_ids = shape.nextNodeIds;
  entry.nodes = shape.nodes;
  return payload;
}

function treeRow(title: string): HTMLElement | undefined {
  return [...host.querySelectorAll<HTMLElement>(".tree-row")].find(
    (row) => row.querySelector(".row-title")?.textContent === title,
  );
}

function branchToggle(title: string): HTMLButtonElement | null {
  return treeRow(title)?.querySelector<HTMLButtonElement>(".branch-toggle") ?? null;
}

function topLevelTitles(): string[] {
  return [
    ...host.querySelectorAll('.tree-row[data-depth="0"] .row-title'),
  ].map((title) => title.textContent ?? "");
}

function buttonNamed(label: string): HTMLButtonElement | undefined {
  return [...host.querySelectorAll<HTMLButtonElement>("button")].find(
    (button) => button.textContent?.trim() === label,
  );
}

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  resetPlanRuntimeForTests();
  resetObserversForTests();
  token.set("test-bearer");
  connectionState.set("connected");
  activeThreadId.set(null);
  wsListeners = new Map();
  emit.mockReset();
  vi.unstubAllGlobals();
});
afterEach(() => {
  if (head) unmount(head);
  head = null;
  if (component) unmount(component);
  component = null;
  host.remove();
  // A decision tab a case opened must not sit in the next case's lane.
  threadWorkspaces.set({});
  resetObserversForTests();
  vi.restoreAllMocks();
});

describe("ThreadPlanPane", () => {
  it("loads the thread operator projection and renders it through PlanTree (same renderer as scope cards)", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    expect(host.textContent).toContain("Loading");
    await settle();
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe(
      "/api/plans/operator/threads/t1",
    );
    expect(host.querySelector(".plan-tree")).toBeTruthy();
    expect(host.textContent).toContain("Step for t1");
  });

  it("shows the calm empty state when the thread has no plan nodes yet", async () => {
    const empty = envelope("t1");
    empty.plans[0].nodes = [];
    mockFetch(200, empty, { ETag: '"r1"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    await settle();
    expect(host.textContent).toContain("No plan steps yet");
  });

  it("suppresses meaningless 0/0 progress metadata", async () => {
    const empty = envelope("t1", { done: 0, total: 0, open: 0, liveness: "idle" });
    empty.plans[0].nodes = [];
    mockFetch(200, empty, { ETag: '"r1"' });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.textContent).not.toContain("0/0");
  });

  /** Two finished steps the read does not list: the server counts them and keeps them in its history. */
  const TWO_FINISHED = [{ parent_id: null, done: 2, failed: 0, closed: 0, more: 2 }];

  it("an all-finished plan says nothing is open, shows no count, and folds its work (FW7)", async () => {
    const finished = envelope("t1", { done: 0, total: 0, open: 0, liveness: "idle" });
    finished.plans[0].current_node_ids = [];
    finished.plans[0].nodes = [];
    finished.plans[0].folds = TWO_FINISHED;
    finished.plans[0].root_count = 2;
    mockFetch(200, finished, { ETag: '"r1"' });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.textContent).toContain("Nothing open");
    expect(host.textContent).not.toContain("No plan steps yet");
    expect(host.querySelector(".fold-row")?.textContent).toContain("2 done");
    expect(host.querySelector(".progress")).toBeNull();
    expect(treeRow("Finished a")).toBeUndefined();
  });

  it("a flat plan with finished work counts what is left, never 0 of N (#2190 review)", async () => {
    const flat = envelope("t1", { done: 0, total: 1, open: 1, open_above: 1, liveness: "advancing" });
    flat.plans[0].folds = TWO_FINISHED;
    flat.plans[0].root_count = 3;
    mockFetch(200, flat, { ETag: '"r1"' });
    component = mountWithHead("t1");
    await settle();
    expect(host.querySelector(".fold-row")?.textContent).toContain("2 done");
    expect(host.querySelector(".progress")?.textContent).toBe("1 left");
    expect(host.textContent).not.toContain("0/1");
  });

  it.each([{ open: 8, above: 5 }, { open: 3, above: 0 }])(
    "header counts $above above the line with $open open", async ({ open, above }) => {
      mockFetch(200, envelope("t1", { open, open_above: above }), { ETag: '"r1"' });
      component = mountWithHead("t1");
      await settle();
      expect(host.querySelector(".progress")?.textContent).toBe(`${above} left`);
    },
  );

  it("a plan with open work shows no all-finished notice", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.textContent).not.toContain("Nothing open");
  });

  it("pauses and resumes the whole plan with revision-safe mutations", async () => {
    let paused = false;
    const posted: unknown[] = [];
    let revision = 1;
    const fn = vi.fn(async (url: string, opts: RequestInit = {}) => {
      if (opts.method === "POST") {
        posted.push(JSON.parse(String(opts.body)));
        paused = !paused;
        revision += 1;
        return ok({
          plan: { id: "plan-t1", state: paused ? "paused" : "active" },
        });
      }
      const payload = envelope("t1");
      payload.plans[0].plan.state = paused ? "paused" : "active";
      payload.plans[0].plan.revision = revision;
      payload.plans[0].display = paused
        ? planDisplay("waiting", "waiting")
        : planDisplay("working", "active");
      payload.plans[0].nodes[0].execution.condition = paused ? "paused" : "running";
      payload.plans[0].nodes[0].display = paused
        ? { label_key: "waiting", tone_key: "waiting" }
        : { label_key: "working", tone_key: "active" };
      return ok(payload, paused ? '"paused"' : '"active"');
    });
    vi.stubGlobal("fetch", fn);
    component = mountWithHead("t1");
    await settle();

    const pause = [...host.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "Pause",
    ) as HTMLButtonElement;
    expect(pause).toBeTruthy();
    pause.click();
    await settle();
    expect(posted[0]).toEqual({
      operation: "pause",
      mutation_id: "pause:plan-t1:1",
      params: { expected_revision: 1 },
    });
    expect(treeRow("Step for t1")?.textContent).toContain("Waiting");
    expect(
      [...host.querySelectorAll("button")].some(
        (button) => button.textContent?.trim() === "Resume",
      ),
    ).toBe(true);

    const resume = [...host.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "Resume",
    ) as HTMLButtonElement;
    resume.click();
    await settle();
    expect(posted[1]).toEqual({
      operation: "resume",
      mutation_id: "resume:plan-t1:2",
      params: { expected_revision: 2 },
    });
    expect(treeRow("Step for t1")?.textContent).toContain("Working");
    expect(
      fn.mock.calls.filter(([, opts]) => opts?.method === "POST"),
    ).toHaveLength(2);
  });

  it("shows a refused task control's reason beside it, never at the top of the pane (#2431)", async () => {
    const fn = vi.fn(async (_url: string, opts: RequestInit = {}) => {
      if (opts.method === "POST") {
        return new Response(
          JSON.stringify({ detail: "The worker still has open steps" }),
          { status: 422, headers: { "Content-Type": "application/json" } },
        );
      }
      const payload = envelope("t1");
      payload.plans[0].nodes[0].user_actions = ["mark_done", "close_node"];
      return ok(payload, '"mine"');
    });
    vi.stubGlobal("fetch", fn);
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    host.querySelector(".tree-row")?.dispatchEvent(new MouseEvent("contextmenu", {
      bubbles: true, clientX: 20, clientY: 20,
    }));
    await settle();
    const markDone = [...document.body.querySelectorAll("[role='menuitem']")].find(
      (button) => button.textContent?.trim() === "Done",
    ) as HTMLButtonElement;
    markDone.click();
    await settle();

    expect(document.body.querySelector("[role='menu'] [role='alert']")?.textContent?.trim())
      .toBe("The worker still has open steps");
    expect(host.querySelector(".lifecycle-error")).toBeNull();
    expect(host.textContent).not.toContain("This task changed");
  });

  it("keeps off-path branches and completed work reachable while the plan is blocked (PLANS-AC19)", async () => {
    mockFetch(200, treeEnvelope(blockedPlanTree(), false), { ETag: '"blocked"' });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    expect(branchToggle("Build")?.getAttribute("aria-expanded")).toBe("true");
    expect(treeRow("Wait for API")).toBeTruthy();
    // Off-path branches stay in the tree, collapsed until the user opens them.
    expect(branchToggle("Docs")?.getAttribute("aria-expanded")).toBe("false");
    expect(branchToggle("Polish")?.getAttribute("aria-expanded")).toBe("false");
    expect(treeRow("Write guide")).toBeUndefined();
    expect(treeRow("Tune")).toBeUndefined();

    // Settled work is always visible; the fold row is the only control that
    // hides finished work, and it does not apply until a day has passed.
    expect(treeRow("Kickoff")).toBeTruthy();
    expect(buttonNamed("Hide completed")).toBeFalsy();

    branchToggle("Docs")!.click();
    await settle();
    expect(treeRow("Write guide")?.textContent).toContain("Working");
  });

  it("pausing a blocked plan reveals no row that was unreachable before and opens no branch", async () => {
    let paused = false;
    const fn = vi.fn(async (_url: string, opts: RequestInit = {}) => {
      if (opts.method === "POST") {
        paused = true;
        return ok({ plan: { id: "plan-t1", state: "paused" } });
      }
      return paused
        ? ok(treeEnvelope(pausedPlanTree(), true), '"paused"')
        : ok(treeEnvelope(blockedPlanTree(), false), '"blocked"');
    });
    vi.stubGlobal("fetch", fn);
    component = mountWithHead("t1");
    await settle();
    const before = topLevelTitles();

    buttonNamed("Pause")!.click();
    await settle();

    expect(topLevelTitles()).toEqual(before);
    expect(before).toEqual(["Build", "Docs", "Polish"]);
    expect(buttonNamed("Resume")).toBeTruthy();
    const toggles = [...host.querySelectorAll(".branch-toggle")];
    expect(toggles).toHaveLength(3);
    for (const toggle of toggles) {
      expect(toggle.getAttribute("aria-expanded")).toBe("false");
    }
    expect(host.querySelector(".tree-row[aria-current]")).toBeNull();
  });

  it("does not offer a stale or offline plan mutation", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mountWithHead("t1");
    await settle();
    connectionState.set("disconnected");
    await settle();
    const pause = [...host.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "Pause",
    ) as HTMLButtonElement;
    expect(pause.disabled).toBe(true);
  });

  it.each([
    [401, {}, "Sign in to see this plan."],
    [403, {}, "You don’t have access to this chat. Choose another."],
    [404, {}, "This chat isn’t available. Choose another."],
    [500, { detail: "internal" }, "This plan couldn’t load"],
  ])("shows the store's own message for a %i plan read", async (status, body, message) => {
    mockFetch(status, body);
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    await settle();
    expect(host.querySelector(".plan-state")?.textContent?.trim().startsWith(message)).toBe(true);
    expect(host.textContent).not.toContain("internal");
    expect(host.textContent).not.toContain("t1");
  });

  it("names genuine human decisions and hands off to Activity when the lane has none of its own", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 2 };
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(decisionItem(), 1)),
    });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();

    const indicator = Array.from(host.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("decisions"),
    ) as HTMLButtonElement;
    expect(indicator).toBeTruthy();
    expect(indicator.textContent).toContain("2 decisions");
    expect(indicator.textContent).not.toContain("need you");
    expect(indicator.textContent).toContain("Open");
    // The thread plan never renders a decision body.
    expect(host.querySelector(".decision-chip")).toBeFalsy();
    expect(host.textContent).not.toContain("P5 needs one canonical home");

    indicator.click();
    await settle();
    // Both counted decisions belong to child plans, so they stay in Activity: this lane opens none of them.
    expect(get(activityOpenRequest)).toEqual({ externalId: null });
    expect(get(threadWorkspaces)["t1"]?.tabs ?? []).toHaveLength(0);
    expect(host.querySelector(".decision-chip")).toBeFalsy();
    activityOpenRequest.set(null);
  });

  it("opens a refreshed non-head decision row as a tab in this thread", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    activeThreadId.set("t1");
    const source = { ...SOURCE, thread_id: "t1", thread_label: "This thread" };
    const head = decisionItem({ id: "decision-head", title: "Head decision", source });
    const clicked = decisionItem({ id: "decision-tail", title: "Stale tail decision", source });
    const refreshed = decisionItem({ id: "decision-tail", title: "Refreshed tail decision", source });
    queue.set(queueBody(head, 2, [head, clicked]));
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 2 };
    // The pane reads the queue when it appears: the first read shows what the store holds, the read on the press brings the refresh.
    let reads = 0;
    const network = routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(head, 2, [head, clicked]) : queueBody(head, 2, [head, refreshed])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const rows = [...host.querySelectorAll<HTMLButtonElement>(".decision-row")];
    expect(rows).toHaveLength(2);
    expect(host.querySelector(".decision-indicator")).toBeNull();
    expect(rows[1].textContent).toContain("Stale tail decision");
    const queueCallsBefore = network.calls.filter((url) => url.includes("/api/attention/queue")).length;
    rows[1].click();
    await settle();

    expect(network.calls.filter((url) => url.includes("/api/attention/queue")).length - queueCallsBefore).toBe(1);
    expect(host.textContent).toContain("Refreshed tail decision");
    // The decision opens here, beside the chat it came from: Activity is never asked.
    expect(get(threadWorkspaces)["t1"]?.tabs.map((tab) => [tab.kind, tab.externalId])).toEqual([
      ["decision", "decision-tail"],
    ]);
    expect(get(activityOpenRequest)).toBeNull();
    activityOpenRequest.set(null);
    __reset();
  });

  it("opens the first of the lane's own decisions from the count, and never Activity", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    activeThreadId.set("t1");
    const source = { ...SOURCE, thread_id: "t1", thread_label: "This thread" };
    const first = decisionItem({ id: "decision-first", title: "First decision", source });
    const second = decisionItem({ id: "decision-second", title: "Second decision", source });
    queue.set(queueBody(first, 3, [first, second]));
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 3 };
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(first, 3, [first, second])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const indicator = host.querySelector<HTMLButtonElement>(".decision-indicator");
    expect(indicator?.textContent).toContain("3 decisions in all");
    indicator!.click();
    await settle();

    expect(get(threadWorkspaces)["t1"]?.tabs.map((tab) => [tab.kind, tab.externalId])).toEqual([
      ["decision", "decision-first"],
    ]);
    expect(get(activityOpenRequest)).toBeNull();
    activityOpenRequest.set(null);
    __reset();
  });

  it("reports a stale decision row instead of swallowing the click", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({
      id: "decision-gone", title: "Gone decision",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    // The pane reads the queue when it appears: the first read shows the decision; the read on the press finds it gone.
    let reads = 0;
    const network = routedFetch({
      "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(decision, 1, [decision]) : queueBody(null, 0)),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const row = host.querySelector<HTMLButtonElement>(".decision-row");
    expect(row?.textContent).toContain("Gone decision");
    const rowsBefore = host.querySelectorAll(".decision-row").length;
    const queueCallsBefore = network.calls.filter((url) => url.includes("/api/attention/queue")).length;
    row!.click();
    await settle();

    // The line takes the pressed row's place, so nothing below it moves, and the stale count does not slide in.
    const slots = [...host.querySelectorAll(".decision-row")];
    expect(slots).toHaveLength(rowsBefore);
    expect(slots[0].textContent?.trim()).toBe("That decision no longer needs you.");
    expect(host.querySelector(".decision-indicator")).toBeNull();
    expect(host.querySelector(".decision-message")).toBeNull();
    expect(network.calls.filter((url) => url.includes("/api/attention/queue")).length - queueCallsBefore).toBe(1);

    // A read that brings the same list keeps the note; a read that brings a different list clears it, with no timer.
    queue.set(queueBody(null, 0));
    await settle();
    expect(host.textContent).toContain("That decision no longer needs you.");
    queue.set(queueBody(decision, 1, [decision]));
    await settle();
    expect(host.textContent).not.toContain("That decision no longer needs you.");
    expect(host.querySelector(".decision-row")).not.toBeNull();
    __reset();
  });

  it("keeps focus where a stale decision row was, and hands it on when that place goes", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    // jsdom lays nothing out: an element in the page counts as shown.
    vi.spyOn(Element.prototype, "getClientRects").mockImplementation(function (this: Element) {
      return (this.isConnected ? [{}] : []) as unknown as DOMRectList;
    });
    const source = { ...SOURCE, thread_id: "t1", thread_label: "This thread" };
    const gone = decisionItem({ id: "decision-gone", title: "Gone decision", source });
    const kept = decisionItem({ id: "decision-kept", title: "Kept decision", source });
    const raised = decisionItem({ id: "decision-raised", title: "Raised decision", source });
    queue.set(queueBody(gone, 2, [gone, kept]));
    // The pane reads the queue when it appears: the first read shows both rows; the read on the press finds the pressed one gone.
    let reads = 0;
    routedFetch({
      "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(gone, 2, [gone, kept]) : queueBody(kept, 1, [kept])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const row = host.querySelector<HTMLButtonElement>('[data-decision-row="decision-gone"]')!;
    row.focus();
    row.click();
    await settle();

    // The pressed row became its note: focus is on the note, in the row's place, not on the page.
    const note = host.querySelector<HTMLElement>(".decision-gone");
    expect(note?.textContent?.trim()).toBe("That decision no longer needs you.");
    expect(document.activeElement).toBe(note);

    // A read that brings the same list keeps the note in the row's place.
    queue.set(queueBody(kept, 1, [kept]));
    await settle();
    expect(host.querySelector(".decision-gone")).not.toBeNull();

    // A read that brings a different list takes the note's place away: focus goes to the row now in that place.
    queue.set(queueBody(kept, 2, [kept, raised]));
    await settle();
    expect(host.querySelector(".decision-gone")).toBeNull();
    expect(document.activeElement).toBe(host.querySelector('[data-decision-row="decision-kept"]'));
    vi.restoreAllMocks();
    __reset();
  });

  it("renders its own thread's rows and the plan's total when that spans more", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const own = decisionItem({
      id: "decision-t1", title: "Decision for this thread",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    const other = decisionItem({
      id: "decision-t2", title: "Decision for another thread",
      source: { ...SOURCE, thread_id: "t2", thread_label: "Another thread" },
    });
    queue.set(queueBody(own, 2, [own, other]));
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 2 };
    routedFetch({ "/api/plans/operator": () => ok(payload, '"r1"') });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const rows = [...host.querySelectorAll<HTMLButtonElement>(".decision-row")];
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain("Decision for this thread");
    // Every row is this thread's own, so none repeats the thread's name.
    expect(rows[0].textContent).not.toContain("This thread");
    // The plan's count also spans its child plans, so it exceeds the rows: its total sits below
    // them, never the difference, and another thread's decision is never listed as a row.
    const indicator = host.querySelector(".decision-indicator");
    expect(indicator?.textContent?.replace(/\s+/g, " ").trim()).toBe("2 decisions in all Open");
    expect(host.textContent).not.toContain("Decision for another thread");
    __reset();
  });

  it("opens a direct child’s decision as a tab in this lane, and never Activity", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    activeThreadId.set("t1");
    // The lane holds no decision of its own: its step handed its work to a child, which raised this one.
    const child = decisionItem({
      id: "decision-child",
      title: "Child decision",
      source: { ...SOURCE, thread_id: "child-worker", thread_label: "Worker" },
    });
    const payload = withChildThread(envelope("t1"));
    payload.attention = { awaiting_count: 1 };
    queue.set(queueBody(child, 1, [child]));
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(child, 1, [child])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    // Nothing of this lane’s own is listed, so the lane shows the count and waits.
    expect(host.querySelector(".decision-row")).toBeNull();

    host.querySelector<HTMLButtonElement>(".decision-indicator")!.click();
    await settle();

    expect(get(threadWorkspaces)["t1"]?.tabs.map((tab) => [tab.kind, tab.externalId])).toEqual([
      ["decision", "decision-child"],
    ]);
    expect(get(activityOpenRequest)).toBeNull();
    activityOpenRequest.set(null);
    __reset();
  });

  it.each([
    { from: "row", selector: ".decision-row", awaiting: 1 },
    { from: "count", selector: ".decision-indicator", awaiting: 2 },
  ])("opens a held reply pressed by its $from in Activity, where it can be sent", async ({ selector, awaiting }) => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    activeThreadId.set("t1");
    const held = heldReplyItem({ id: "held-reply-1", source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" } });
    const payload = envelope("t1");
    payload.attention = { awaiting_count: awaiting };
    queue.set(queueBody(held, 1, [held]));
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(held, 1, [held])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    host.querySelector<HTMLButtonElement>(selector)!.click();
    await settle();

    expect(get(activityOpenRequest)).toEqual({ externalId: "held-reply-1" });
    expect(get(threadWorkspaces)["t1"]?.tabs ?? []).toEqual([]);
    expect(emit).not.toHaveBeenCalledWith("plan", "decision_opened", expect.anything());
    activityOpenRequest.set(null);
    __reset();
  });

  it.each([
    { from: "row", selector: ".decision-row" },
    { from: "count", selector: ".decision-indicator" },
  ])("records that a decision opened from the $from, and nothing about which", async ({ from, selector }) => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({ id: "decision-one", title: "One decision", source: { ...SOURCE, thread_id: "t1" } });
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 2 };
    queue.set(queueBody(decision, 1, [decision]));
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(decision, 1, [decision])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    host.querySelector<HTMLButtonElement>(selector)!.click();
    await settle();

    expect(emit.mock.calls.filter(([category]) => category === "plan")).toEqual([["plan", "decision_opened", { from }]]);
    __reset();
  });

  it("still opens Activity for a decision no part of this plan raised", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    const { activityOpenRequest } = await import("$lib/stores/activityOpen");
    __reset();
    activityOpenRequest.set(null);
    activeThreadId.set("t1");
    // A row two levels down belongs to no plan here can name, so Activity is the only place to reach it.
    const deeper = decisionItem({
      id: "decision-deeper",
      title: "Deeper decision",
      source: { ...SOURCE, thread_id: "grandchild-worker" },
    });
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 1 };
    queue.set(queueBody(deeper, 1, [deeper]));
    routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(deeper, 1, [deeper])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    host.querySelector<HTMLButtonElement>(".decision-indicator")!.click();
    await settle();

    expect(get(activityOpenRequest)).not.toBeNull();
    expect(get(threadWorkspaces)["t1"]?.tabs ?? []).toEqual([]);
    activityOpenRequest.set(null);
    __reset();
  });

  it("leaves nothing to open once the answered decision is gone from the queue", async () => {
    const { __reset, queue } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const row = decisionItem({
      id: "decision-one",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    queue.set(queueBody(row, 1, [row]));
    // The pane reads the queue when it appears; that first read still shows the decision.
    let reads = 0;
    routedFetch({
      "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(row, 1, [row]) : queueBody(null, 0)),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.querySelector(".decision-row")).not.toBeNull();

    // Answering re-reads the queue this store holds; the answered item is no longer in it.
    queue.set(queueBody(null, 0));
    await settle();

    expect(host.querySelector(".decision-row")).toBeNull();
    expect(host.querySelector(".decision-indicator")).toBeNull();
    __reset();
  });

  it("clears a stale right-pane decision handoff instead of swallowing the click", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 1 };
    const network = routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(null, 0)),
    });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();

    const indicator = Array.from(host.querySelectorAll("button")).find(
      (button) => button.textContent?.includes("decision"),
    ) as HTMLButtonElement;
    const queueCallsBefore = network.calls.filter((url) => url.includes("/api/attention/queue")).length;
    indicator.click();
    await settle();

    // Said in the count's own place.
    expect(host.querySelector(".decision-indicator")?.textContent).toContain("That decision no longer needs you.");
    expect(host.querySelector(".decision-message")).toBeNull();
    expect(
      network.calls.filter((url) => url.includes("/api/attention/queue")).length - queueCallsBefore,
    ).toBe(1);
    expect(
      network.calls.filter((url) => url.includes("/api/plans/operator")).length,
    ).toBeGreaterThan(1);
    expect(host.querySelector(".decision-chip")).toBeFalsy();
  });

  it("reads the queue once when it appears and draws the decision's row, with no press", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({
      id: "decision-new", title: "Raised decision",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    const payload = envelope("t1");
    payload.attention = { awaiting_count: 1 };
    const network = routedFetch({
      "/api/plans/operator": () => ok(payload, '"r1"'),
      "/api/attention/queue": () => ok(queueBody(decision, 1, [decision])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    const rows = [...host.querySelectorAll(".decision-row")];
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain("Raised decision");
    expect(network.calls.filter((url) => url.includes("/api/attention/queue"))).toHaveLength(1);
    __reset();
  });

  it("draws the row of a decision raised while the pane is open, with no press", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({
      id: "decision-new", title: "Raised decision",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    let reads = 0;
    routedFetch({
      "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(null, 0) : queueBody(decision, 1, [decision])),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.querySelector(".decision-row")).toBeNull();

    wsListeners.get("held_reply_changed")?.({ type: "held_reply_changed" });
    await settle();

    expect(host.querySelector(".decision-row")?.textContent).toContain("Raised decision");
    __reset();
  });

  it.each(["plans_changed", "held_reply_changed", "connected"])(
    "the %s event removes a row whose decision was answered elsewhere",
    async (event) => {
      const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
      __reset();
      activeThreadId.set("t1");
      const decision = decisionItem({
        id: "decision-gone", title: "Gone decision",
        source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
      });
      let reads = 0;
      routedFetch({
        "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
        "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(decision, 1, [decision]) : queueBody(null, 0)),
      });
      component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
      await settle();
      expect(host.querySelector(".decision-row")).not.toBeNull();

      wsListeners.get(event)?.(
        event === "plans_changed"
          ? {
              type: "plans_changed",
              contract_version: 1,
              plans: [
                {
                  plan_id: "plan-t1",
                  revision: 2,
                  owner: { kind: "thread", id: "t1" },
                  scope: { workspace_id: "w", project_id: null },
                },
              ],
            }
          : { type: event },
      );
      await settle();

      expect(host.querySelector(".decision-row")).toBeNull();
      __reset();
    },
  );

  it.each(["plans_changed", "held_reply_changed", "connected"])(
    "after the pane is gone, the %s event causes no request",
    async (event) => {
      const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
      __reset();
      activeThreadId.set("t1");
      const network = routedFetch({
        "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
        "/api/attention/queue": () => ok(queueBody(null, 0)),
      });
      component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
      await settle();
      if (component) unmount(component);
      component = null;

      const before = network.calls.length;
      wsListeners.get(event)?.({ type: event });
      await settle();

      expect(network.calls.length).toBe(before);
      __reset();
    },
  );

  /** The pane with its queue reads held open from the second on: an event's read, then the press's. */
  async function paneWithHeldReads(first: ReturnType<typeof queueBody>, awaiting: () => number) {
    const held: ((body: unknown) => void)[] = [];
    let reads = 0;
    routedFetch({
      "/api/plans/operator": () => ok({ ...envelope("t1"), attention: { awaiting_count: awaiting() } }, `"r${awaiting()}"`),
      "/api/attention/queue": () =>
        (reads += 1) === 1 ? ok(first) : new Promise((resolve) => held.push((body) => resolve(ok(body)))),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    return held;
  }
  const planEvent = {
    type: "plans_changed",
    contract_version: 1,
    plans: [{ plan_id: "plan-t1", revision: 2, owner: { kind: "thread", id: "t1" }, scope: { workspace_id: "w", project_id: null } }],
  };

  it("keeps a pressed row in its place when a read that was already running no longer lists it", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const source = { ...SOURCE, thread_id: "t1", thread_label: "This thread" };
    const gone = decisionItem({ id: "decision-gone", title: "Gone decision", source });
    const kept = decisionItem({ id: "decision-kept", title: "Kept decision", source });
    const held = await paneWithHeldReads(queueBody(gone, 2, [gone, kept]), () => 2);
    const rows = () => [...host.querySelectorAll<HTMLElement>(".decision-row")].map((row) => row.dataset.decisionRow);

    wsListeners.get("plans_changed")?.(planEvent);
    await settle();
    host.querySelector<HTMLButtonElement>('[data-decision-row="decision-gone"]')!.click();
    await settle();

    // The event's read lands first, without the pressed decision: its row stays as it was, still loading.
    held[0](queueBody(kept, 1, [kept]));
    await settle();
    expect(rows()).toEqual(["decision-gone", "decision-kept"]);
    expect(host.querySelector(".decision-row")?.textContent).toContain("Gone decision");
    expect(host.querySelector(".decision-row")?.textContent).toContain("Loading");

    // The press's own read answers: the note takes the same place.
    held[1](queueBody(kept, 1, [kept]));
    await settle();
    expect(rows()).toEqual(["decision-gone", "decision-kept"]);
    expect(host.querySelector(".decision-row")?.textContent?.trim()).toBe("That decision no longer needs you.");
    __reset();
  });

  /** The rows and the count, as drawn. */
  const waiting = () =>
    [...host.querySelectorAll<HTMLElement>(".decision-row, .decision-indicator")].map((el) =>
      el.textContent?.replace(/\s+/g, " ").trim());

  it("shows the count for a decision with no row beside a gone row's note", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const own = decisionItem({ id: "own", title: "Own decision", source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" } });
    const child = decisionItem({ id: "child", title: "Child decision", source: { ...SOURCE, thread_id: "t9", thread_label: "Child" } });
    let awaiting = 2;
    const held = await paneWithHeldReads(queueBody(own, 2, [own, child]), () => awaiting);
    expect(waiting()).toEqual(["! Own decision Open", "2 decisions in all Open"]);

    awaiting = 1;
    host.querySelector<HTMLButtonElement>(".decision-row")!.click();
    await settle();
    held[0](queueBody(child, 1, [child]));
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you.", "1 decision Open"]);
    __reset();
  });

  it("shows the count beside the note when the plan had already dropped the gone decision before the press", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const source = { ...SOURCE, thread_id: "t1", thread_label: "This thread" };
    const gone = decisionItem({ id: "decision-gone", title: "Gone decision", source });
    const kept = decisionItem({ id: "decision-kept", title: "Kept decision", source });
    let awaiting = 3;
    const held = await paneWithHeldReads(queueBody(gone, 2, [gone, kept]), () => awaiting);
    awaiting = 2;
    wsListeners.get("plans_changed")?.(planEvent);
    await settle();
    host.querySelector<HTMLButtonElement>('[data-decision-row="decision-gone"]')!.click();
    await settle();
    held[0](queueBody(kept, 1, [kept]));
    await settle();
    held[1](queueBody(kept, 1, [kept]));
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you.", "! Kept decision Open", "2 decisions in all Open"]);
    __reset();
  });

  it("never counts the gone decision itself while the plan is read again", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const only = decisionItem({ id: "only", title: "Only decision", source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" } });
    const plan = (awaiting: number) => ok({ ...envelope("t1"), attention: { awaiting_count: awaiting } }, `"r${awaiting}"`);
    let planReads = 0;
    let queueReads = 0;
    let landPlan = () => {};
    routedFetch({
      "/api/plans/operator": () => (planReads += 1) === 1 ? plan(1) : new Promise((resolve) => { landPlan = () => resolve(plan(0)); }),
      "/api/attention/queue": () => ok((queueReads += 1) === 1 ? queueBody(only, 1, [only]) : queueBody(null, 0)),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(waiting()).toEqual(["! Only decision Open"]);

    host.querySelector<HTMLButtonElement>(".decision-row")!.click();
    await settle();
    expect(planReads).toBe(2);
    expect(waiting()).toEqual(["That decision no longer needs you."]);
    landPlan();
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you."]);
    __reset();
  });

  it("never counts the gone decision when a plan read asked for during the press still includes it", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const only = decisionItem({ id: "only", title: "Only decision", source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" } });
    const plan = (awaiting: number, etag: string) => ok({ ...envelope("t1"), attention: { awaiting_count: awaiting } }, etag);
    const plans: ((response: unknown) => void)[] = [];
    const queues: ((response: unknown) => void)[] = [];
    let planReads = 0;
    let queueReads = 0;
    routedFetch({
      "/api/plans/operator": () => (planReads += 1) === 1 ? plan(1, '"r1"') : new Promise((resolve) => plans.push(resolve)),
      "/api/attention/queue": () => (queueReads += 1) === 1 ? ok(queueBody(only, 1, [only])) : new Promise((resolve) => queues.push(resolve)),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    // The plan is asked for after the press began, and its total is taken before the decision goes.
    host.querySelector<HTMLButtonElement>(".decision-row")!.click();
    await settle();
    wsListeners.get("plans_changed")?.(planEvent);
    await settle();
    queues[0](ok(queueBody(null, 0)));
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you."]);
    plans[0](plan(1, '"r2"'));
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you."]);

    // The read the note asked for fails: the older total stays, and still isn't shown as a waiting decision.
    expect(plans).toHaveLength(2);
    plans[1]({ ok: false, status: 500, json: async () => null, headers: { get: () => null } });
    await settle();
    expect(waiting()).toEqual(["That decision no longer needs you."]);
    __reset();
  });

  it("keeps the pressed count in its place when the plan's count drops during the press", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    let awaiting = 2;
    const held = await paneWithHeldReads(queueBody(null, 0), () => awaiting);
    expect(host.querySelector(".decision-indicator")?.textContent).toContain("2 decisions");

    awaiting = 0;
    wsListeners.get("plans_changed")?.(planEvent);
    host.querySelector<HTMLButtonElement>(".decision-indicator")!.click();
    await settle();
    held[0](queueBody(null, 0));
    await settle();
    expect(host.querySelector(".decision-indicator")?.textContent).toContain("2 decisions");

    held[1](queueBody(null, 0));
    await settle();
    expect(host.querySelector(".decision-indicator")?.textContent).toContain("That decision no longer needs you.");
    __reset();
  });

  it("drops the pressed row at once when the person signs out during the press", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({
      id: "decision-1", title: "Private decision",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    await paneWithHeldReads(queueBody(decision, 1, [decision]), () => 1);
    host.querySelector<HTMLButtonElement>(".decision-row")!.click();
    await settle();
    expect(host.textContent).toContain("Private decision");
    token.set(null);
    await settle();
    expect(host.textContent).not.toContain("Private decision");
    __reset();
  });

  it("keeps the 'no longer needs you' note through an event that brings the same list", async () => {
    const { __reset } = await import("$lib/stores/attentionQueueState.svelte");
    __reset();
    activeThreadId.set("t1");
    const decision = decisionItem({
      id: "decision-gone", title: "Gone decision",
      source: { ...SOURCE, thread_id: "t1", thread_label: "This thread" },
    });
    let reads = 0;
    routedFetch({
      "/api/plans/operator": () => ok(envelope("t1"), '"r1"'),
      "/api/attention/queue": () => ok((reads += 1) === 1 ? queueBody(decision, 1, [decision]) : queueBody(null, 0)),
    });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    host.querySelector<HTMLButtonElement>(".decision-row")!.click();
    await settle();
    expect(host.textContent).toContain("That decision no longer needs you.");

    // The event's read brings the same (now empty) list: the note stays.
    wsListeners.get("plans_changed")?.({
      type: "plans_changed",
      contract_version: 1,
      plans: [
        {
          plan_id: "plan-t1",
          revision: 2,
          owner: { kind: "thread", id: "t1" },
          scope: { workspace_id: "w", project_id: null },
        },
      ],
    });
    await settle();
    expect(host.textContent).toContain("That decision no longer needs you.");
    __reset();
  });

  it("leaves the plan state to its rows: no header sentence, no pause chrome", async () => {
    mockFetch(200, treeEnvelope(pausedPlanTree(), true));
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();

    expect(host.querySelector(".status-line")).toBeNull();
    expect(host.querySelector(".state-label")).toBeNull();
    expect(host.querySelector(".state-parts")).toBeNull();
    expect(buttonNamed("Pause")).toBeFalsy();
    expect(buttonNamed("Resume")).toBeFalsy();
  });

  it("shows no indicator when nothing is waiting on the user", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    expect(host.textContent).not.toContain("decision");
  });

  it("leaves the heading to its host, the section cap or the drawer", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mount(ThreadPlanPane, { target: host, props: { threadId: "t1" } });
    await settle();
    expect(host.querySelector("h2, h3")).toBeNull();
  });

  it("shows one count of unfinished work, with the read budget only in its hint", async () => {
    const large = envelope("t1");
    large.plans[0].progress.open = 12;
    large.plans[0].progress.open_above = 12;
    large.plans[0].oversize = { open: 41, budget: 40 };
    mockFetch(200, large, { ETag: '"large"' });
    component = mountWithHead("t1");
    await settle();
    expect(host.querySelector(".plan-head-controls")?.textContent).not.toContain("41");
    const counts = host.querySelectorAll(".plan-head-controls .progress");
    expect(counts).toHaveLength(1);
    expect(counts[0].textContent?.trim()).toBe("12 left");
    expect(counts[0].classList.contains("oversize")).toBe(true);
    expect(counts[0].getAttribute("title")).toBe("This plan has more than 40 open tasks. Use Done or Won’t do on any that don’t need doing.");
    unmount(component);
    unmount(head!);
    component = null;
    head = null;

    host.replaceChildren();
    resetPlanRuntimeForTests();
    resetObserversForTests();
    const small = envelope("t2");
    small.plans[0].oversize = null;
    mockFetch(200, small, { ETag: '"small"' });
    component = mountWithHead("t2");
    await settle();
    expect(host.querySelector(".plan-head-controls .progress")?.textContent).toBe("1 left");
    expect(host.querySelector(".oversize")).toBeNull();
    // jsdom applies no component CSS, so read the rule that keeps "3 left" on one line.
    expect(headSource).toMatch(/\.progress \{[^}]*white-space: nowrap/);
  });

  it("M5: renders next_node_ids as an explicit Next indicator, same as scope cards", async () => {
    const withNext = envelope("t1");
    withNext.plans[0].current_node_ids = [];
    withNext.plans[0].next_node_ids = ["step-1"];
    withNext.plans[0].nodes[0].state = "pending";
    withNext.plans[0].nodes[0].execution.condition = "ready";
    withNext.plans[0].nodes[0].display = { label_key: "working", tone_key: "active" };
    mockFetch(200, withNext, { ETag: '"r1"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    await settle();
    expect(host.querySelector(".state-icon")?.textContent).toBe("→");
  });

  it("loads independently per thread id (switching threads fetches the new thread)", async () => {
    mockFetch(200, envelope("t1"), { ETag: '"r1"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    await settle();
    expect(host.textContent).toContain("Step for t1");
    unmount(component);

    mockFetch(200, envelope("t2"), { ETag: '"r2"' });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t2" },
    });
    flushSync();
    await settle();
    expect(
      vi
        .mocked(fetch)
        .mock.calls.some((c) => c[0] === "/api/plans/operator/threads/t2"),
    ).toBe(true);
    expect(host.textContent).toContain("Step for t2");
  });

  it("issues no request on a timer, however long the pane stays open", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
    const net = routedFetch({ "/threads/t1": () => ok(envelope("t1")) });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await vi.advanceTimersByTimeAsync(1);
    const before = net.calls.length;
    await vi.advanceTimersByTimeAsync(NO_POLL_WINDOW_MS);
    expect(net.calls.length).toBe(before);
    vi.useRealTimers();
  });

  it("does not refresh on visibility regain; a nudge or reconnect does", async () => {
    const net = routedFetch({ "/threads/t1": () => ok(envelope("t1")) });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    const before = net.calls.length;
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    await settle();
    expect(net.calls.length).toBe(before);
  });

  it("recovers on a matching plans_changed nudge, refreshing silently (no stale flash) while online", async () => {
    let token2 = "r1";
    const net = routedFetch({
      "/threads/t1": () => ok(envelope("t1"), `"${token2}"`),
    });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    const before = net.calls.length;
    token2 = "r2";
    wsListeners.get("plans_changed")?.({
      type: "plans_changed",
      contract_version: 1,
      plans: [
        {
          plan_id: "x",
          revision: 2,
          owner: { kind: "thread", id: "t1" },
          scope: { workspace_id: "w", project_id: null },
        },
      ],
    });
    await settle();
    expect(net.calls.length).toBeGreaterThan(before);
    expect(host.textContent).not.toContain("showing last known data");
  });

  it("a child-owner nudge while expanded refreshes both the child and its host thread key", async () => {
    let hostDone = 1;
    let childTitle = "Child v1";
    const withSpawn = envelope("t1");
    withSpawn.plans[0].nodes = [
      operatorNode({
        id: "spawn",
        title: "Spawner",
        state: "active",
        child: {
          available: true,
          plan_id: "cp1",
          thread_id: "child-thread",
          progress: { done: 1, total: 2, open: 1, open_above: 1, liveness: "advancing" },
        },
      }),
    ];
    const net = routedFetch({
      "/threads/t1": () => {
        const env = envelope("t1", { done: hostDone });
        env.plans[0].nodes = withSpawn.plans[0].nodes;
        return ok(env, `"h${hostDone}"`);
      },
      "/nodes/spawn/child": () =>
        ok(
          {
            contract_version: 2,
            as_of: "now",
            target: { kind: "thread", id: "child-thread", label: "Child" },
            revision_token: childTitle,
            attention: { awaiting_count: 0 },
            plans: [
              {
                plan: {
                  id: "cp1",
                  owner_kind: "thread",
                  owner_id: "child-thread",
                  state: "active",
                  revision: 1,
                  updated_at: "now",
                },
                owner: {
                  label: "Child",
                  project_id: null,
                  thread_id: "child-thread",
                },
                progress: { done: 1, total: 2, open: 1, open_above: 1, liveness: "advancing", distribution: { ...EMPTY_DISTRIBUTION, active: 1 } },
                display: planDisplay("working", "active"),
                current_node_ids: [],
                next_node_ids: [],
                nodes: [operatorNode({ id: "c1", title: childTitle })],
                folds: [],
                root_count: 1,
              },
            ],
          },
          `"${childTitle}"`,
        ),
    });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    (host.querySelector(".spawn-chip") as HTMLButtonElement).click();
    await settle();
    expect(host.textContent).toContain("Child v1");
    const hostCallsBefore = net.calls.filter((u) =>
      u.includes("/threads/t1"),
    ).length;

    hostDone = 2;
    childTitle = "Child v2";
    wsListeners.get("plans_changed")?.({
      type: "plans_changed",
      contract_version: 1,
      plans: [
        {
          plan_id: "cp1",
          revision: 2,
          owner: { kind: "thread", id: "child-thread" },
          scope: { workspace_id: "w", project_id: null },
        },
      ],
    });
    await settle();

    expect(host.textContent).toContain("Child v2");
    expect(
      net.calls.filter((u) => u.includes("/threads/t1")).length,
    ).toBeGreaterThan(hostCallsBefore);
  });

  it("a nudge while the child is collapsed does not fetch the child (not observed)", async () => {
    const withSpawn = envelope("t1");
    withSpawn.plans[0].nodes = [
      operatorNode({
        id: "spawn",
        title: "Spawner",
        state: "active",
        child: {
          available: true,
          plan_id: "cp1",
          thread_id: "child-thread",
          progress: { done: 1, total: 2, open: 1, open_above: 1, liveness: "advancing" },
        },
      }),
    ];
    const net = routedFetch({
      "/threads/t1": () => ok(withSpawn),
      "/nodes/spawn/child": () => ok(envelope("child-thread")),
    });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    wsListeners.get("plans_changed")?.({
      type: "plans_changed",
      contract_version: 1,
      plans: [
        {
          plan_id: "cp1",
          revision: 2,
          owner: { kind: "thread", id: "child-thread" },
          scope: { workspace_id: "w", project_id: null },
        },
      ],
    });
    await settle();
    expect(net.calls.filter((u) => u.includes("/child")).length).toBe(0);
  });

  it("hidden document: nothing fires on a timer", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
    Object.defineProperty(document, "visibilityState", {
      value: "hidden",
      configurable: true,
    });
    const net = routedFetch({ "/threads/t1": () => ok(envelope("t1")) });
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await vi.advanceTimersByTimeAsync(1);
    const before = net.calls.length;
    await vi.advanceTimersByTimeAsync(NO_POLL_WINDOW_MS * 2);
    expect(net.calls.length).toBe(before);
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    vi.useRealTimers();
  });

  it("retry issues exactly one request", async () => {
    let shouldFail = true;
    const fn = vi.fn(async () =>
      shouldFail
        ? {
            ok: false,
            status: 500,
            json: async (): Promise<unknown> => null,
            text: async () => "boom",
            headers: { get: () => null },
          }
        : ok(envelope("t1")),
    );
    vi.stubGlobal("fetch", fn);
    // The pane's own queue read is not what this counts: it proves the plan read retries once, and once only.
    const planReads = () => vi.mocked(fetch).mock.calls.filter((call) => String(call[0]).includes("/api/plans/operator")).length;
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    flushSync();
    await settle();
    expect(planReads()).toBe(1);
    shouldFail = false;
    const retryButton = [...host.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("Retry"),
    );
    retryButton?.click();
    await settle();
    expect(planReads()).toBe(2);
    expect(host.textContent).toContain("Step for t1");
  });
});

// ---------------------------------------------------------------------------
// F1/F2 coalescer remedy (wide-lens PASS verdict, Design A) — production-
// surface probes S1-S6, ported 1:1 from the verdict's own probes
// (zwl-surface.test.ts, describes S) into this file's existing conventions,
// per the implementation fence.
// ---------------------------------------------------------------------------

const REVISION_KEY = "revision" + "_token";

function spawnEnvelope(threadId: string): OperatorEnvelope {
  const env = envelope(threadId);
  env.plans[0].nodes = [operatorNode({
    id: "spawn",
    title: "Spawner",
    state: "active",
    child: {
      available: true,
      plan_id: "cp1",
      thread_id: "child-thread",
      progress: { done: 1, total: 2, open: 1, open_above: 1, liveness: "advancing" },
    },
  })];
  return env;
}

function childEnvelope(title: string): OperatorEnvelope {
  return {
    contract_version: 2,
    as_of: "now",
    target: { kind: "thread", id: "child-thread", label: "Child" },
    [REVISION_KEY]: title,
    attention: { awaiting_count: 0 },
    plans: [
      {
        plan: {
          id: "cp1",
          owner_kind: "thread",
          owner_id: "child-thread",
          state: "active",
          revision: 1,
          updated_at: "now",
        },
        owner: { label: "Child", project_id: null, thread_id: "child-thread" },
        progress: { done: 1, total: 2, open: 1, open_above: 1, liveness: "advancing", distribution: { ...EMPTY_DISTRIBUTION, active: 1 } },
        display: planDisplay("working", "active"),
        current_node_ids: [],
        next_node_ids: [],
        nodes: [operatorNode({ id: "c1", title })],
        folds: [],
        root_count: 1,
      },
    ],
  } as unknown as OperatorEnvelope;
}

interface DeferredCall {
  url: string;
  settle(value: unknown): void;
}

/** Records every request and lets each be settled individually, in any order. */
function deferredNetwork() {
  const calls: DeferredCall[] = [];
  const fn = vi.fn((url: string) => {
    let settleFn: (v: unknown) => void = () => {};
    const promise = new Promise((res) => {
      settleFn = res;
    });
    calls.push({ url, settle: settleFn });
    return promise;
  });
  vi.stubGlobal("fetch", fn);
  return {
    calls,
    countFor: (fragment: string) =>
      calls.filter((c) => c.url.includes(fragment)).length,
    settleAll: (fragment: string, body: unknown, etag = '"e"') => {
      for (const c of calls)
        if (c.url.includes(fragment)) c.settle(ok(body, etag));
    },
  };
}

describe("F1/F2 coalescer remedy: ordinary user paths that supersede an in-flight read", () => {
  it("S1 collapse then re-expand a subagent row on a slow network, then reconnect", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    net.settleAll("/threads/t1", spawnEnvelope("t1"));
    await settle();

    (host.querySelector(".spawn-chip") as HTMLButtonElement).click(); // expand -> child GET 1 (left in flight)
    await settle();
    (host.querySelector(".spawn-chip") as HTMLButtonElement).click(); // collapse -> child key retired
    await settle();
    (host.querySelector(".spawn-chip") as HTMLButtonElement).click(); // re-expand -> child GET 2 (the live one)
    await settle();

    net.calls
      .find((c) => c.url.includes("/child"))!
      .settle(ok(childEnvelope("Child v1")));
    await settle(); // the orphan lands

    connectionState.set("disconnected");
    connectionState.set("connected"); // reconnect -> refreshObserved()
    await settle();

    expect(net.countFor("/child")).toBe(2);
  });

  it("S2 (control) the same reconnect without the collapse race stays coalesced", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();
    net.settleAll("/threads/t1", spawnEnvelope("t1"));
    await settle();

    (host.querySelector(".spawn-chip") as HTMLButtonElement).click();
    await settle();
    connectionState.set("disconnected");
    connectionState.set("connected");
    await settle();

    expect(net.countFor("/child")).toBe(1);
  });

  it("S3 a token rotation landing mid-read, then a reconnect", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle(); // thread GET 1 in flight

    token.set("test-bearer-2"); // cancelAll() + refreshObserved()
    await settle(); // thread GET 2 issued

    net.calls[0].settle(ok(envelope("t1")));
    await settle(); // the orphan lands

    connectionState.set("disconnected");
    connectionState.set("connected");
    await settle();

    expect(net.countFor("/threads/t1")).toBe(2);
  });
});

describe("F1/F2 coalescer remedy: recovery of a surface whose read failed mid-body", () => {
  it("S4 a truncated response must not disable every later trigger", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();

    net.calls[0].settle({
      ok: true,
      status: 200,
      json: () =>
        Promise.reject(new TypeError("network error: body stream terminated")),
      headers: { get: () => '"partial"' },
    });
    await settle();

    connectionState.set("disconnected");
    connectionState.set("connected");
    await settle();
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    await settle();
    wsListeners.get("plans_changed")?.({
      type: "plans_changed",
      contract_version: 1,
      plans: [
        {
          plan_id: "p",
          revision: 2,
          owner: { kind: "thread", id: "t1" },
          scope: { workspace_id: "w", project_id: null },
        },
      ],
    });
    await settle();

    expect(net.countFor("/threads/t1")).toBeGreaterThan(1);
  });

  it("S5 a truncated response must leave a visible, retryable error, not a permanent skeleton", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();

    net.calls[0].settle({
      ok: true,
      status: 200,
      json: () =>
        Promise.reject(new TypeError("network error: body stream terminated")),
      headers: { get: () => '"partial"' },
    });
    await settle();

    expect(host.textContent).not.toContain("Loading");
    const retry = [...host.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("Retry"),
    );
    expect(retry).toBeTruthy();
    retry!.click();
    await settle();
    expect(net.countFor("/threads/t1")).toBe(2);
  });

  it("S6 a 200 whose body is not an operator envelope must not wedge the key either", async () => {
    const net = deferredNetwork();
    component = mount(ThreadPlanPane, {
      target: host,
      props: { threadId: "t1" },
    });
    await settle();

    net.calls[0].settle(ok({ detail: "proxy says no" }));
    await settle();

    connectionState.set("disconnected");
    connectionState.set("connected");
    await settle();

    expect(net.countFor("/threads/t1")).toBeGreaterThan(1);
  });
});
