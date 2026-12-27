import { get } from "svelte/store";
import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdaptiveDrawerHarness from "./fixtures/AdaptiveDrawerHarness.svelte";
import { closesPhoneNav, phoneNavOver } from "$lib/stores/phoneNav.svelte";
import { resetBackLayers } from "$lib/historyBackLayer";
import { pageEscape } from "$lib/pageEscape";
import { paletteOpen } from "$lib/stores/palette";
import CommandPalette from "$lib/components/CommandPalette.svelte";
import Modal from "$lib/components/ui/Modal.svelte";

// The reduced-motion preference, read when the drawer subscribes; false unless a test sets it.
const reduced = vi.hoisted(() => ({ current: false }));
vi.mock("$lib/stores/viewport", async (importOriginal) => {
  const { readable } = await import("svelte/store");
  return {
    ...(await importOriginal<typeof import("$lib/stores/viewport")>()),
    prefersReducedMotion: { subscribe: (run: (value: boolean) => void) => readable(reduced.current).subscribe(run) },
  };
});

let host: HTMLElement;
let component: Record<string, unknown> | null;

async function settle() {
  await tick();
  flushSync();
  await Promise.resolve();
  await tick();
  flushSync();
}

function pointer(type: string, clientY: number, pointerId = 7): Event {
  const event = new Event(type, { bubbles: true });
  Object.defineProperties(event, {
    button: { value: 0 },
    clientY: { value: clientY },
    pointerId: { value: pointerId },
  });
  return event;
}

beforeEach(() => {
  // The drawer portals to document.body, so the host is the body itself.
  host = document.body;
  component = null;
  // A drawer an earlier test unmounted leaves a pending history cleanup that would swallow this test's Back.
  resetBackLayers();
});

afterEach(() => {
  reduced.current = false;
  phoneNavOver.set(false);
  if (component) unmount(component);
  component = null;
  host.replaceChildren();
  vi.restoreAllMocks();
});

describe("AdaptiveDrawer", () => {
  it("keeps content-owned context beside Done at desktop width", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: vi.fn(), contextLabel: "Decision · Reviewer subagent · CORSIA" },
    });
    await settle();

    const header = host.querySelector(".drawer-head") as HTMLElement;
    expect(header.querySelector("h2")).toBeNull();
    expect(header.querySelector(".drawer-context")?.textContent).toBe("Decision · Reviewer subagent · CORSIA");
    expect(header.querySelectorAll(".drawer-context")).toHaveLength(1);
    expect(header.querySelector(".drawer-done")?.textContent?.trim()).toBe("Done");
    expect(header.querySelector(".drawer-context + .drawer-done")).toBeTruthy();
  });

  it("gives its content a bounded flex column only when asked to fill", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
    await settle();
    expect(host.querySelector(".drawer-body")?.classList.contains("fill")).toBe(false);
    unmount(component);
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn(), fill: true } });
    await settle();
    expect(host.querySelector(".drawer-body")?.classList.contains("fill")).toBe(true);
  });

  it("makes its text a Tab stop, named as the drawer is, once it holds more than it shows", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
    await settle();
    const body = host.querySelector(".drawer-body") as HTMLElement;
    expect(body.hasAttribute("tabindex")).toBe(false);
    Object.defineProperties(body, { scrollHeight: { value: 1400 }, clientHeight: { value: 600 } });
    host.querySelector(".drawer-done")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
    expect(body.tabIndex).toBe(0);
    expect(body.getAttribute("role")).toBe("region");
    expect(body.getAttribute("aria-label")).toBe("Focused action");
  });

  it("sits on the visible part of the screen only when asked to follow the keyboard", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
    await settle();
    expect(host.querySelector(".drawer-backdrop")?.classList.contains("follow-keyboard")).toBe(false);
    unmount(component);
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn(), followKeyboard: true } });
    await settle();
    expect(host.querySelector(".drawer-backdrop")?.classList.contains("follow-keyboard")).toBe(true);
  });

  it("owns one modal dialog and moves focus to the consumer target", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: vi.fn() },
    });
    await settle();

    const dialog = host.querySelector('[role="dialog"]');
    expect(dialog?.getAttribute("aria-modal")).toBe("true");
    expect(dialog?.getAttribute("aria-label")).toBe("Focused action");
    expect(document.activeElement?.textContent).toBe("Primary action");
    expect(host.querySelectorAll("[data-adaptive-drawer]")).toHaveLength(1);
  });

  it("can keep a sheet non-modal without changing the modal default", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: vi.fn(), modal: false },
    });
    await settle();

    const backdrop = host.querySelector("[data-adaptive-drawer]");
    const dialog = host.querySelector('[role="dialog"]');
    expect(backdrop?.classList.contains("nonmodal")).toBe(true);
    expect(dialog?.getAttribute("aria-modal")).toBe("false");
  });

  it("keeps a half-height RSR-8 sheet non-modal so the visible document remains interactive", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: vi.fn(), detent: "half" },
    });
    await settle();

    const backdrop = host.querySelector("[data-adaptive-drawer]");
    const dialog = host.querySelector('[role="dialog"]');
    expect(backdrop?.classList.contains("half")).toBe(true);
    expect(backdrop?.classList.contains("nonmodal")).toBe(true);
    expect(dialog?.getAttribute("aria-modal")).toBe("false");
  });

  it("stays open but hidden and out of reach while something opened from it covers it", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
    await settle();
    const uncovered = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    expect(uncovered.classList.contains("covered")).toBe(false);
    expect(uncovered.inert).toBeFalsy();
    unmount(component);
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn(), covered: true } });
    await settle();
    // Still mounted, so its scroll and place are kept for when it is uncovered.
    const covered = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    expect(covered.querySelector('[role="dialog"]')).not.toBeNull();
    expect(covered.classList.contains("covered")).toBe(true);
    expect(covered.inert).toBe(true);
  });

  it("is covered while the phone navigation is over it, its place kept, and back in reach once the navigation goes", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn(), detent: "half", tall: true } });
    await settle();
    const backdrop = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    const body = backdrop.querySelector(".drawer-body") as HTMLElement;
    body.scrollTop = 120;
    phoneNavOver.set(true);
    await settle();
    expect(host.querySelector("[data-adaptive-drawer]")).toBe(backdrop);
    expect(backdrop.classList.contains("covered")).toBe(true);
    expect(backdrop.inert).toBe(true);
    phoneNavOver.set(false);
    await settle();
    expect(backdrop.classList.contains("covered")).toBe(false);
    expect(backdrop.inert).toBeFalsy();
    expect(backdrop.querySelector(".drawer-body")).toBe(body);
    expect(body.scrollTop).toBe(120);
  });

  it("stays in reach when it opened while the phone navigation was already up, until the navigation goes and comes back", async () => {
    phoneNavOver.set(true);
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
    await settle();
    const backdrop = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    expect(backdrop.classList.contains("covered")).toBe(false);
    expect(backdrop.inert).toBeFalsy();
    phoneNavOver.set(false);
    await settle();
    phoneNavOver.set(true);
    await settle();
    expect(backdrop.classList.contains("covered")).toBe(true);
  });

  it("a kept-mounted drawer reopened while the phone navigation is up stays in reach", async () => {
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn(), callerControlled: true, keepMounted: true } });
    await settle();
    const trigger = host.querySelector("[data-drawer-trigger]") as HTMLButtonElement;
    trigger.click();
    await settle();
    (host.querySelector(".drawer-done") as HTMLButtonElement).click();
    await settle();
    expect(host.querySelector('[role="dialog"]')).toBeNull();
    phoneNavOver.set(true);
    await settle();
    trigger.click();
    await settle();
    const backdrop = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    expect(backdrop.classList.contains("covered")).toBe(false);
    expect(backdrop.inert).toBeFalsy();
  });

  describe("under the phone navigation", () => {
    let releaseNav: () => void = () => {};
    beforeEach(() => {
      releaseNav = closesPhoneNav(() => phoneNavOver.set(false));
    });
    afterEach(() => releaseNav());

    async function draftUnderNav(onClose: () => void) {
      component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose, draft: true } });
      await settle();
      const field = host.querySelector("[data-draft]") as HTMLTextAreaElement;
      field.value = "Half a thought";
      field.focus();
      phoneNavOver.set(true);
      await settle();
      // Covering makes the drawer inert, which takes focus away in a browser; jsdom has no inert, so do what it does.
      field.blur();
      const backdrop = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
      expect(backdrop.classList.contains("covered")).toBe(true);
      return { field, backdrop };
    }

    it("Back closes the navigation, not the hidden draft sheet, and the next Back closes the sheet", async () => {
      const onClose = vi.fn();
      const { field, backdrop } = await draftUnderNav(onClose);
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
      await settle();
      expect(get(phoneNavOver)).toBe(false);
      expect(onClose).not.toHaveBeenCalled();
      expect(host.querySelector("[data-adaptive-drawer]")).toBe(backdrop);
      expect(backdrop.classList.contains("covered")).toBe(false);
      expect(field.value).toBe("Half a thought");
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
      await settle();
      expect(onClose).toHaveBeenCalledTimes(1);
    });

    describe("Escape, topmost layer first", () => {
      // The home page's window listener, registered before any layer it renders, as +page's <svelte:window> is.
      const page = (event: KeyboardEvent) => pageEscape(event, { open: get(phoneNavOver), close: () => phoneNavOver.set(false) });
      const escape = (target: EventTarget) => target.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      let layer: Record<string, unknown> | null = null;
      beforeEach(() => window.addEventListener("keydown", page));
      afterEach(() => {
        window.removeEventListener("keydown", page);
        paletteOpen.set(false);
        if (layer) unmount(layer);
        layer = null;
      });

      it("with nothing above the navigation, closes the navigation and the hidden sheet comes back as it was", async () => {
        const onClose = vi.fn();
        const { field, backdrop } = await draftUnderNav(onClose);
        escape(document.body);
        await settle();
        expect(get(phoneNavOver)).toBe(false);
        expect(onClose).not.toHaveBeenCalled();
        expect(backdrop.classList.contains("covered")).toBe(false);
        expect(field.value).toBe("Half a thought");
        expect(document.activeElement).toBe(field);
      });

      it("the palette over the navigation over a hidden sheet: palette, then navigation, then sheet", async () => {
        Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
        const onClose = vi.fn();
        const { field, backdrop } = await draftUnderNav(onClose);
        layer = mount(CommandPalette, { target: document.body, props: { onPickProject: vi.fn(), onPickConversation: vi.fn(), onNewChat: vi.fn(), onGoWorkspace: vi.fn() } });
        paletteOpen.set(true);
        await settle();
        const input = document.querySelector(".palette input") as HTMLInputElement;
        expect(document.activeElement).toBe(input);

        escape(input);
        await settle();
        expect(get(paletteOpen)).toBe(false);
        expect(get(phoneNavOver)).toBe(true);
        expect(backdrop.classList.contains("covered")).toBe(true);
        expect(onClose).not.toHaveBeenCalled();

        // The palette's input is gone, so the next Escape comes from the page itself.
        escape(document.activeElement ?? document.body);
        await settle();
        expect(get(phoneNavOver)).toBe(false);
        expect(backdrop.classList.contains("covered")).toBe(false);
        expect(document.activeElement).toBe(field);
        expect(field.value).toBe("Half a thought");
        expect(onClose).not.toHaveBeenCalled();

        escape(field);
        await settle();
        expect(onClose).toHaveBeenCalledTimes(1);
        delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
      });

      it("a dialog over the navigation closes alone; the navigation and the hidden sheet stay", async () => {
        const onClose = vi.fn();
        const { backdrop } = await draftUnderNav(onClose);
        const closeDialog = vi.fn();
        layer = mount(Modal, { target: document.body, props: { title: "Needs you", onClose: closeDialog, children: (() => {}) as never } });
        await settle();
        escape(document.querySelector(".modal") as HTMLElement);
        await settle();
        expect(closeDialog).toHaveBeenCalledTimes(1);
        expect(get(phoneNavOver)).toBe(true);
        expect(backdrop.classList.contains("covered")).toBe(true);
        expect(onClose).not.toHaveBeenCalled();
      });
    });

    it("gives focus back to the field it was on when the navigation goes", async () => {
      const { field } = await draftUnderNav(vi.fn());
      expect(document.activeElement).toBe(document.body);
      phoneNavOver.set(false);
      await settle();
      expect(document.activeElement).toBe(field);
    });

    it("a drawer opened over the navigation keeps today's Back", async () => {
      phoneNavOver.set(true);
      const onClose = vi.fn();
      component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose } });
      await settle();
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
      await settle();
      expect(onClose).toHaveBeenCalledTimes(1);
      expect(get(phoneNavOver)).toBe(true);
    });
  });

  it("calls onClosed once after the local outro", async () => {
    const closed = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { callerControlled: true, onClose: closed },
    });
    await settle();

    (host.querySelector("[data-drawer-trigger]") as HTMLButtonElement).click();
    await settle();
    (host.querySelector(".drawer-done") as HTMLButtonElement).click();
    await settle();

    expect(closed).toHaveBeenCalledTimes(1);
    expect(host.querySelectorAll("[data-adaptive-drawer]")).toHaveLength(0);
  });

  it("under reduced motion keeps the drawer through the backdrop's crossfade, then calls onClosed once", async () => {
    // jsdom's stand-in animations end at once; these end after their duration, on timers the test advances.
    const instant = Element.prototype.animate;
    Element.prototype.animate = function animate(_keyframes, options) {
      const duration = typeof options === "number" ? options : Number(options?.duration ?? 0);
      const animation = { cancel() {}, finish() {}, currentTime: 0, playState: "running" } as unknown as Animation;
      Object.defineProperty(animation, "onfinish", {
        set(callback: ((event: Event) => void) | null) {
          if (callback) setTimeout(() => callback(new Event("finish")), duration);
        },
      });
      return animation;
    };
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      reduced.current = true;
      document.documentElement.style.setProperty("--dur-tight", "120ms");
      const closed = vi.fn();
      component = mount(AdaptiveDrawerHarness, { target: host, props: { callerControlled: true, onClose: closed } });
      await settle();
      (host.querySelector("[data-drawer-trigger]") as HTMLButtonElement).click();
      await settle();
      await vi.advanceTimersByTimeAsync(200);
      const backdrop = host.querySelector("[data-adaptive-drawer]") as HTMLElement;

      (host.querySelector(".drawer-done") as HTMLButtonElement).click();
      await settle();
      await vi.advanceTimersByTimeAsync(60);
      // Mid-crossfade: the backdrop is still on screen fading, and the drawer is not closed yet.
      expect(backdrop.isConnected).toBe(true);
      expect(closed).not.toHaveBeenCalled();

      await vi.advanceTimersByTimeAsync(80);
      await settle();
      expect(closed).toHaveBeenCalledTimes(1);
      expect(host.querySelectorAll("[data-adaptive-drawer]")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
      Element.prototype.animate = instant;
      document.documentElement.style.removeProperty("--dur-tight");
    }
  });

  it.each([
    { reduce: true },
    { reduce: false },
  ])("eases a content height change, or cuts it with nothing fading (reduced motion: $reduce)", async ({ reduce }) => {
    const observers: Array<{ node: Element; notify: () => void }> = [];
    vi.stubGlobal("ResizeObserver", class {
      constructor(private notify: () => void) {}
      observe(node: Element) { observers.push({ node, notify: this.notify }); }
      unobserve() {}
      disconnect() {}
    });
    try {
      reduced.current = reduce;
      component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: vi.fn() } });
      await settle();
      const panel = host.querySelector(".drawer-panel") as HTMLElement;
      const animated = vi.spyOn(Element.prototype, "animate");
      panel.getBoundingClientRect = () => ({ height: 240 }) as DOMRect;
      for (const { node, notify } of observers) if (node === panel) notify();
      const inPanel = animated.mock.contexts.filter((node) => panel.contains(node as Node));
      expect(inPanel).toEqual(reduce ? [] : [panel]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("closes from its explicit control and Escape", async () => {
    const close = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: close },
    });
    await settle();

    // The canonical chrome dismisses from a text "Done" control whose visible
    // label is also its accessible name, not a corner close glyph.
    const done = host.querySelector(".drawer-done") as HTMLButtonElement;
    expect(done.textContent?.trim()).toBe("Done");
    done.click();
    expect(close).toHaveBeenCalledTimes(1);

    host
      .querySelector('[role="dialog"]')
      ?.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    expect(close).toHaveBeenCalledTimes(2);
  });

  it("closes only from the backdrop itself, never a click inside the panel", async () => {
    const close = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: close },
    });
    await settle();

    (host.querySelector(".drawer-panel") as HTMLElement).click();
    expect(close).not.toHaveBeenCalled();

    const scrim = host.querySelector("[data-adaptive-drawer]") as HTMLElement;
    scrim.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    scrim.click();
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("ignores a click on the scrim whose press did not begin there, such as the tap that opened the sheet", async () => {
    const close = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: close },
    });
    await settle();

    (host.querySelector("[data-adaptive-drawer]") as HTMLElement).click();
    expect(close).not.toHaveBeenCalled();
  });

  it("supports a deliberate downward drag to dismiss and snaps short drags back", async () => {
    const close = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: close, tall: true },
    });
    await settle();

    const handle = host.querySelector(".drawer-drag-region") as HTMLElement;
    handle.dispatchEvent(pointer("pointerdown", 100));
    handle.dispatchEvent(pointer("pointermove", 135));
    handle.dispatchEvent(pointer("pointerup", 135));
    expect(close).not.toHaveBeenCalled();
    expect(
      (
        host.querySelector(".drawer-panel") as HTMLElement
      ).style.getPropertyValue("--drawer-drag-y"),
    ).toBe("0px");

    handle.dispatchEvent(pointer("pointerdown", 100, 8));
    handle.dispatchEvent(pointer("pointermove", 280, 8));
    handle.dispatchEvent(pointer("pointerup", 280, 8));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("drags a headless sheet from its content's marked head row too, but leaves a control in that row a control", async () => {
    const close = vi.fn();
    const control = vi.fn();
    const onDetent = vi.fn();
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: close, head: control, detent: "half", onDetent },
    });
    await settle();
    const panel = host.querySelector(".drawer-panel") as HTMLElement;
    const title = host.querySelector(".own-head h2") as HTMLElement;
    const button = host.querySelector("[data-head-control]") as HTMLButtonElement;

    // A quick tap on the control is its click, never a tap that grows the half sheet.
    button.dispatchEvent(pointer("pointerdown", 100));
    button.dispatchEvent(pointer("pointerup", 100));
    button.click();
    expect(control).toHaveBeenCalledOnce();
    expect(onDetent).not.toHaveBeenCalled();
    expect(panel.classList.contains("dragging")).toBe(false);

    // A drag from the row's title follows the finger down and snaps back short of the dismiss distance.
    title.dispatchEvent(pointer("pointerdown", 100));
    title.dispatchEvent(pointer("pointermove", 135));
    await settle();
    expect(panel.style.getPropertyValue("--drawer-drag-y")).toBe("35px");
    title.dispatchEvent(pointer("pointerup", 135));
    await settle();
    expect(panel.style.getPropertyValue("--drawer-drag-y")).toBe("0px");
    expect(close).not.toHaveBeenCalled();

    // Pulled up 60 px from the title, the half sheet grows to full; a long drag down from it closes.
    title.dispatchEvent(pointer("pointerdown", 300, 8));
    title.dispatchEvent(pointer("pointermove", 240, 8));
    await settle();
    expect(panel.style.getPropertyValue("--drawer-pull")).toBe("60px");
    title.dispatchEvent(pointer("pointerup", 240, 8));
    expect(onDetent).toHaveBeenCalledWith("full");
    title.dispatchEvent(pointer("pointerdown", 100, 9));
    title.dispatchEvent(pointer("pointermove", 280, 9));
    title.dispatchEvent(pointer("pointerup", 280, 9));
    expect(close).toHaveBeenCalledOnce();
  });

  it("does not drag from a press elsewhere in the content", async () => {
    const close = vi.fn();
    component = mount(AdaptiveDrawerHarness, { target: host, props: { onClose: close, head: vi.fn(), tall: true } });
    await settle();
    const body = host.querySelector(".tall-content") as HTMLElement;
    body.dispatchEvent(pointer("pointerdown", 100));
    body.dispatchEvent(pointer("pointermove", 280));
    body.dispatchEvent(pointer("pointerup", 280));
    await settle();
    expect(close).not.toHaveBeenCalled();
    expect((host.querySelector(".drawer-panel") as HTMLElement).style.getPropertyValue("--drawer-drag-y")).toBe("0px");
  });

  it("reopens at rest after a drag dismissal when the caller keeps it mounted", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { callerControlled: true, keepMounted: true, onClose: vi.fn(), tall: true },
    });
    await settle();
    const trigger = host.querySelector("[data-drawer-trigger]") as HTMLButtonElement;
    trigger.click();
    await settle();

    const handle = host.querySelector(".drawer-drag-region") as HTMLElement;
    handle.dispatchEvent(pointer("pointerdown", 100));
    handle.dispatchEvent(pointer("pointermove", 280));
    handle.dispatchEvent(pointer("pointerup", 280));
    await settle();
    expect(host.querySelector('[role="dialog"]')).toBeNull();

    trigger.click();
    await settle();
    expect(
      (host.querySelector(".drawer-panel") as HTMLElement).style.getPropertyValue("--drawer-drag-y"),
    ).toBe("0px");
  });

  it("keeps a dedicated independently scrollable body for long content", async () => {
    component = mount(AdaptiveDrawerHarness, {
      target: host,
      props: { onClose: vi.fn(), tall: true },
    });
    await settle();

    expect(host.querySelector(".drawer-body .tall-content")).toBeTruthy();
    expect(
      host.querySelector(".drawer-panel")?.classList.contains("dragging"),
    ).toBe(false);
  });
});
