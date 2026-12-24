<script module lang="ts">
 import type { MeasurementScope } from '$lib/stores/measurement';
 import type { Counts, ListId, Page, Point } from './correctedPoints';

 type Shown = { counts: Counts; scope: MeasurementScope; key: string };
 const keyFor = (scope: MeasurementScope) => `${scope.project}:${scope.agent ?? 'none'}`;
 /** The last counts for each project and agent, and the lists opened under them, kept while the app is open, so a later visit draws at once. */
 const kept = new Map<string, Shown>();
 const keptRows = new Map<string, Page>();
</script>

<script lang="ts">
 import { onDestroy, onMount, tick, untrack } from 'svelte';
 import { get } from 'svelte/store';
 import { fetchRevision } from '$lib/api/docs';
 import { apiFetch } from '$lib/api/request';
 import { ms, peerFade } from '$lib/popoverMotion';
 import { createReviewBarRetry } from '$lib/reviewBarRetry';
 import { openArtifactTab, openDecisionTab, setActiveSurface, setLeafVisible } from '$lib/stores/artifactWorkspace';
 import { chatMessageJump } from '$lib/stores/chatReplyJump';
 import { measurementScope, writeMeasurementScope } from '$lib/stores/measurement';
 import { measurementAgents } from '$lib/stores/measurementAgents';
 import { measurementAgentName } from '$lib/stores/measurementScopeTitle';
 import { projects } from '$lib/stores/projects';
 import { openSubagentRequest } from '$lib/stores/subagents';
 import { activeThreadId, threads } from '$lib/stores/threads';
 import { isMobile, prefersReducedMotion } from '$lib/stores/viewport';
 import Button from './ui/Button.svelte';
 import ErrorReference from './ui/ErrorReference.svelte';
 import Spinner from './ui/Spinner.svelte';
 import { countLines, factsOf, keyOf, num, placeOf, wentWrongText } from './correctedPoints';
 import { dayName } from './workflowView';

 const ROUTE = '/api/measurement/corrected-mistakes';
 /** This section's own entry, apart from the one the Workflows table keeps. */
 const RETURN = 'corrected-mistakes-return';
 const FIRST = 5;
 /** One more than is shown first: "Show all" is offered only when it would add two rows or more. */
 const OPENING = FIRST + 1;
 const PAGE = 200;

 type Flags = Record<ListId, boolean>;
 type Return = { scope: MeasurementScope; opener: string; top: number; open: Flags; full: Flags };
 function takeReturn(): Return | null {
  const raw = sessionStorage.getItem(RETURN);
  if (!raw) return null;
  sessionStorage.removeItem(RETURN);
  return JSON.parse(raw) as Return;
 }
 const none = (): Flags => ({ waiting: false, sorted: false, set_aside: false });
 // Read before the first render, so what is drawn first is already what was left.
 const saved = takeReturn();
 if (saved) writeMeasurementScope(saved.scope);
 const firstKey = keyFor(saved?.scope ?? get(measurementScope));
 function rowsKept(key: string, flags: Flags) {
  const found: Partial<Record<ListId, Page>> = {};
  for (const id of Object.keys(flags) as ListId[]) {
   const page = flags[id] ? keptRows.get(`${key}:${id}`) : undefined;
   if (page) found[id] = page;
  }
  return found;
 }

 let shown = $state.raw<Shown | null>(kept.get(firstKey) ?? null);
 /** The last read of the counts failed and there are none to keep: it is being read again, or that has gone on long enough to ask. */
 let failed = $state<{ trying: boolean; reference?: string } | null>(null);
 let retrying = $state(false);
 let refreshing = $state(false);
 let rows = $state.raw<Partial<Record<ListId, Page>>>(saved ? rowsKept(firstKey, saved.open) : {});
 let open = $state<Flags>(saved?.open ?? none());
 let full = $state<Flags>(saved?.full ?? none());
 let busy = $state<Partial<Record<ListId, 'opening' | 'all'>>>({});
 let listFailed = $state<Partial<Record<ListId, { reference?: string; all: boolean }>>>({});
 type Failure = 'unreachable' | 'chat' | 'document';
 const FAILED: Record<Failure, string> = { unreachable: 'Couldn’t open it. Try again.', chat: 'That chat was deleted.', document: 'That document was deleted.' };
 let opening = $state<string | null>(null);
 let failure = $state<{ row: string; why: Failure } | null>(null);
 let root = $state<HTMLElement>();
 let controller: AbortController | null = null;
 const listReads = new Map<ListId, AbortController>();
 /** The app's pacing for a read that keeps failing: it gives up after its last try. */
 const again = createReviewBarRetry(() => void load('timer'));
 let returning: { opener: string; top: number } | null = saved;
 let stopHolding: (() => void) | null = null;

 const scopeKey = $derived(keyFor($measurementScope));
 // Names come from the scope the counts on screen were read for, so old ones are never relabelled while a new read runs.
 const scopeName = $derived.by(() => {
  if (!shown) return null;
  if (shown.scope.agent) return measurementAgentName(shown.scope.agent, $measurementAgents.rows, $threads);
  return shown.scope.project === 'all' ? null : $projects.find((item) => item.id === shown!.scope.project)?.name ?? null;
 });
 const lines = $derived(shown ? countLines(shown.counts) : []);

 const scroller = () => root?.closest<HTMLElement>('.measurement-scroller') ?? null;
 const heading = () => root?.querySelector<HTMLElement>('#corrected-title') ?? null;
 const frame = () => new Promise<void>((done) => requestAnimationFrame(() => done()));

 class ReadFailed extends Error {
  reference: string | undefined;
  constructor(message: string, reference?: string) { super(message); this.reference = reference; }
 }
 const referenceOf = (problem: unknown) => problem instanceof ReadFailed ? problem.reference : undefined;
 async function read<T>(path: string, scope: MeasurementScope, signal: AbortSignal, more: Record<string, string> = {}): Promise<T> {
  const params = new URLSearchParams({ project: scope.project, agent: scope.agent ?? 'none', ...more });
  const result = await apiFetch(`${ROUTE}${path}?${params}`, { signal });
  if (!result.ok) {
   const told = await result.json().catch(() => null) as { reference?: unknown } | null;
   throw new ReadFailed(`corrected mistakes request failed: ${result.status}`, typeof told?.reference === 'string' ? told.reference : undefined);
  }
  return await result.json() as T;
 }

 /**
  * Puts what a read brought on the page without moving what the person is looking at. The heading stays and the lines
  * appear under it, until the person has scrolled past it; then it is what is under the section, if that is in the
  * window. After a Retry they have scrolled past only once the whole section is above the window: with any of it in view
  * they are waiting for it.
  */
 async function change(apply: () => void, pressed: boolean) {
  const box = scroller();
  const last = pressed ? root : heading();
  const past = !!box && !!last && last.getBoundingClientRect().bottom <= box.getBoundingClientRect().top;
  const held = past ? root?.nextElementSibling : heading();
  const from = held?.getBoundingClientRect().top ?? 0;
  // It fades over what replaces it, so it gives up its height now and not once its fade has started.
  root?.querySelector('.skeleton')?.classList.add('leaving');
  apply();
  await tick();
  // A return holds the section itself.
  if (!box || !held?.isConnected || stopHolding || (past && from >= box.getBoundingClientRect().bottom)) return;
  box.scrollTop += held.getBoundingClientRect().top - from;
 }

 function stopLists() {
  for (const reading of listReads.values()) reading.abort();
  listReads.clear();
 }
 function closeLists() {
  stopLists();
  open = none(); full = none(); rows = {}; busy = {}; listFailed = {}; failure = null;
 }

 /** `scope`: the page opened or its project or agent changed. `timer`: reading again without being asked. `press`: Retry. */
 async function load(by: 'scope' | 'timer' | 'press' = 'scope') {
  controller?.abort();
  if (by === 'timer') again.cancel(); else again.reset();
  const next = new AbortController(); controller = next;
  const scope = get(measurementScope);
  const key = keyFor(scope);
  const started = performance.now();
  // A later visit reads again quietly; "Refreshing…" is for a change of project or agent.
  refreshing = !!shown && shown.key !== key;
  // A read that failed keeps its line while another runs, whoever asked for it.
  if (failed && by === 'scope') failed = { trying: true };
  try {
   const counts = await read<Counts>('', scope, next.signal);
   if (typeof counts?.waiting !== 'number' || typeof counts.sorted_points !== 'number') throw new Error('corrected mistakes response shape');
   if (controller !== next) return;
   again.reset();
   await change(() => {
    if (shown && shown.key !== key) closeLists();
    shown = { counts, scope, key };
    kept.set(key, shown);
    failed = null;
   }, by === 'press');
   restore();
   for (const line of countLines(counts)) if (open[line.id] && !busy[line.id]) void renew(line.id);
  } catch (problem) {
   if (controller !== next) return;
   console.warn('[corrected-mistakes] load failed', problem);
   // A Retry that fails stays with the person: the button does not go away and come back.
   const trying = by !== 'press' && again.schedule();
   // Counts read for another selection would sit under this one's name, so they go. The same selection's stay.
   await change(() => {
    if (shown?.key !== key) { shown = null; closeLists(); }
    failed = shown ? null : { trying, reference: referenceOf(problem) };
   }, by === 'press');
  } finally {
   if (controller === next && refreshing) {
    // Stays long enough to be read, so a quick read does not flash it.
    setTimeout(() => { if (controller === next) refreshing = false; }, Math.max(0, ms('--dur-hero-plus') - (performance.now() - started)));
   }
  }
 }

 /** Reads a list from its start until it holds `size` rows or ends. Null when something newer took over. */
 async function readList(id: ListId, size: number): Promise<Page | null> {
  if (!shown) return null;
  const { scope, key } = shown;
  listReads.get(id)?.abort();
  const next = new AbortController(); listReads.set(id, next);
  const items: Point[] = [];
  let offset: number | null = 0;
  while (offset !== null && items.length < size) {
   const page: Page = await read<Page>('/list', scope, next.signal, { list: id, limit: String(Math.min(PAGE, size - items.length)), offset: String(offset) });
   if (listReads.get(id) !== next) return null;
   if (!Array.isArray(page?.items)) throw new Error('corrected mistakes list shape');
   items.push(...page.items);
   offset = page.items.length ? page.next_offset : null;
  }
  const page = { items, next_offset: offset };
  keptRows.set(`${key}:${id}`, page);
  return page;
 }
 const superseded = (problem: unknown) => problem instanceof DOMException && problem.name === 'AbortError';

 /** A list already on screen is read again in place; if that fails, what is there stays. */
 async function renew(id: ListId) {
  try {
   const page = await readList(id, full[id] ? Infinity : OPENING);
   if (page && open[id]) rows = { ...rows, [id]: page };
  } catch (problem) {
   if (!superseded(problem)) console.warn('[corrected-mistakes] list refresh failed', problem);
  }
 }
 async function reveal(id: ListId, all: boolean) {
  busy[id] = all ? 'all' : 'opening';
  delete listFailed[id];
  try {
   const page = await readList(id, all ? Infinity : OPENING);
   if (!page) return;
   rows = { ...rows, [id]: page };
   if (all) full[id] = true;
   open[id] = true;
   delete busy[id];
   await tick();
   if (all) listOf(id)?.querySelectorAll<HTMLElement>('li.point')[FIRST]?.focus({ preventScroll: true });
  } catch (problem) {
   if (superseded(problem)) return;
   console.warn('[corrected-mistakes] list failed', problem);
   delete busy[id];
   listFailed[id] = { reference: referenceOf(problem), all };
  }
 }
 function toggle(id: ListId) {
  failure = null;
  if (open[id] || busy[id] || listFailed[id]) {
   listReads.get(id)?.abort(); listReads.delete(id);
   open[id] = false; full[id] = false; delete busy[id]; delete listFailed[id];
   return;
  }
  void reveal(id, false);
 }

 const topOf = (box: HTMLElement) => (root?.getBoundingClientRect().top ?? 0) - box.getBoundingClientRect().top;
 function restore() {
  if (!returning) return;
  const { opener, top } = returning; returning = null;
  const box = scroller();
  const page = root?.parentElement;
  if (!box || !page) return;
  const apply = () => { const off = topOf(box) - top; if (Math.abs(off) >= 0.5) box.scrollTop += off; };
  apply();
  root?.querySelector<HTMLElement>(`[data-opener="${CSS.escape(opener)}"]`)?.focus({ preventScroll: true });
  // The sections above reach their height after this one has its lines; the section keeps its place until the person moves.
  // The first observer answers their new content before a frame is drawn with it, the second what only layout changes.
  const drawn = new MutationObserver(apply);
  drawn.observe(page, { childList: true, subtree: true, characterData: true });
  const sized = new ResizeObserver(apply);
  sized.observe(page);
  const inputs = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
  stopHolding = () => { drawn.disconnect(); sized.disconnect(); for (const input of inputs) window.removeEventListener(input, stopHolding!); stopHolding = null; };
  for (const input of inputs) window.addEventListener(input, stopHolding, { passive: true });
 }
 // Drawn from the last read, a return takes its place before the first paint.
 onMount(() => { if (shown) restore(); });
 $effect(() => { scopeKey; untrack(() => void load()); });
 onDestroy(() => { controller?.abort(); controller = null; stopLists(); again.reset(); stopHolding?.(); });

 async function retry() {
  if (retrying) return;
  retrying = true;
  await load('press');
  retrying = false;
  await tick();
  if (failed || !shown) return;
  heading()?.focus({ preventScroll: true });
 }
 const listOf = (id: ListId) => root?.querySelector<HTMLElement>(`[data-list="${id}"]`) ?? undefined;
 const countOf = (id: ListId) => root?.querySelector<HTMLElement>(`[data-opener="${id}"]`) ?? undefined;
 /** Scrolls, then resolves once there, or where the person's own scroll left it. */
 async function glide(box: HTMLElement, top: number) {
  box.scrollTo({ top, behavior: get(prefersReducedMotion) ? 'auto' : 'smooth' });
  let last = Number.NaN;
  for (let still = 0; Math.abs(box.scrollTop - top) > 1 && still < 10;) {
   await frame();
   still = box.scrollTop === last ? still + 1 : 0;
   last = box.scrollTop;
  }
 }
 async function showFewer(id: ListId) {
  const box = scroller();
  const line = listOf(id)?.querySelector<HTMLElement>('.line');
  // Scroll to the list's own line while the rows are still there, so the page does not jump when they go.
  if (box && line) {
   const over = line.getBoundingClientRect().top - box.getBoundingClientRect().top;
   if (over < 0) await glide(box, box.scrollTop + over);
  }
  full[id] = false;
  await tick();
  countOf(id)?.focus({ preventScroll: true });
 }

 const threadOf = (item: Point) => (item.private ? item.thread_id : item.source?.thread_id) ?? item.agent_id;
 /** The app's open path lands somewhere else when it cannot open, so this asks first and the list stays put. */
 async function blocked(item: Point): Promise<Failure | null> {
  const thread = threadOf(item);
  try {
   const chat = await apiFetch(`/api/delegation/threads/${encodeURIComponent(thread)}/status?messages=0`, { sessionInAddress: true });
   if (chat.status === 404) return 'chat';
   if (!chat.ok) return 'unreachable';
   const doc = item.private || item.source?.kind !== 'doc_comment' ? null : item.source;
   if (!doc?.path) return null;
   // The viewer's own check, so a document it would show as unavailable is caught here.
   const project = get(threads).find((row) => row.id === thread)?.project_id;
   return (await fetchRevision(doc.path, project, doc.artifact_id ?? undefined)).exists ? null : 'document';
  } catch {
   return 'unreachable';
  }
 }
 async function openPoint(event: MouseEvent, id: ListId, item: Point) {
  if (opening) return;
  const pressed = event.currentTarget as HTMLElement;
  const row = `${id}:${keyOf(item)}`;
  const thread = threadOf(item);
  const stay = async (why: Failure) => {
   sessionStorage.removeItem(RETURN);
   opening = null; failure = { row, why };
   await tick();
   pressed.focus({ preventScroll: true });
  };
  opening = row; failure = null;
  const why = await blocked(item);
  // The person closed the list, or left, while this was asking.
  if (!pressed.isConnected) { opening = null; return; }
  if (why) return stay(why);
  const box = scroller();
  sessionStorage.setItem(RETURN, JSON.stringify({ scope: get(measurementScope), opener: row, top: box ? topOf(box) : 0, open, full } satisfies Return));
  try {
   await new Promise<void>((resolve, reject) => openSubagentRequest.set({ threadId: thread, onOpened: resolve, onError: reject }));
   const source = item.private ? undefined : item.source;
   if (source?.kind === 'doc_comment' && source.path) {
    const landing = source.comment_id ? { landOn: 'new-replies' as const, landOnCommentId: source.comment_id } : {};
    openArtifactTab(thread, { artifactId: source.artifact_id, path: source.path, title: source.title ?? source.path.split('/').pop() ?? source.path, ...landing });
   } else if (source?.kind === 'decision_answer' && source.external_id) {
    openDecisionTab(thread, { externalId: source.external_id, title: source.title ?? 'Decision' });
   } else {
    // A phone draws the chat's last open document over it, which would hide a correction made in chat.
    if (get(isMobile)) { setLeafVisible(thread, false); setActiveSurface(thread, 'chat'); }
    // The chat goes to the message and marks it. A worker's chat opens beside its parent's, which has no such landing.
    if (source?.message_id && typeof source.seq === 'number' && get(activeThreadId) === thread) chatMessageJump.set({ threadId: thread, messageId: source.message_id, seq: source.seq });
   }
  } catch (problem) {
   console.warn('[corrected-mistakes] open failed', problem);
   await stay('unreachable');
  }
 }
</script>

{#snippet pointRow(id: ListId, item: Point)}
 {@const row = `${id}:${keyOf(item)}`}
 <li class="point" tabindex="-1">
  <p class="made">{dayName(item.made_at.slice(0, 10))} · {item.agent_name} · <button class="link press-tint" type="button" data-opener={row} aria-disabled={opening !== null} onclick={(event) => void openPoint(event, id, item)}>{placeOf(item)}</button>{#if item.point !== null && (item.points ?? 1) > 1}{' '}· point {num(item.point)}{/if}{#if opening === row}<span role="status">{' '}· Opening…</span>{/if}</p>
  {#if failure?.row === row}<p class="error-text" role="alert">{FAILED[failure.why]}</p>{/if}
  {#if item.private}<p class="muted">Open it to read it.</p>
  {:else if id === 'sorted'}
   <p class:muted={!item.went_wrong}>{wentWrongText(item)}</p>
   <dl>{#each factsOf(item) as fact (fact.label)}<div><dt>{fact.label}</dt><dd>{fact.value}</dd></div>{/each}</dl>
  {/if}
 </li>
{/snippet}

<section class="mistakes" aria-labelledby="corrected-title" data-testid="measurement-corrected-mistakes" bind:this={root}>
 <div class="sh">
  <h3 id="corrected-title" tabindex="-1">Mistakes you corrected</h3>
  <p class="refreshing" class:on={refreshing} aria-hidden="true">Refreshing…</p>
  <p class="sr-only" role="status">{refreshing ? 'Refreshing…' : ''}</p>
 </div>
 <div class="swap">
  {#if !shown && !failed}<div class="skeleton" role="status" aria-label="Loading mistakes you corrected" out:peerFade></div>
  {:else if failed}
   <div in:peerFade>
    <p><span role="status">Couldn’t load your corrections.{failed.trying ? ' Trying again.' : ''}</span>{#if !failed.trying} <Button variant="ghost" size="sm" ariaDisabled={retrying} onclick={() => void retry()}>{#if retrying}<Spinner />{/if}Retry</Button>{/if}</p>
    {#if !failed.trying && failed.reference}<ErrorReference reference={failed.reference} />{/if}
   </div>
  {:else if shown}
   <div class="loaded" in:peerFade>
    {#if !lines.length}
     <p>{shown.counts.any_recorded ? 'No agent has been asked to sort a correction' : 'No corrections recorded'}{scopeName ? ` for ${scopeName}` : ''}.</p>
    {:else}
     {#if shown.counts.since}<p class="note">Since {dayName(shown.counts.since.slice(0, 10))}:</p>{/if}
     {#each lines as line (line.id)}
      {@const page = rows[line.id]}
      {@const problem = listFailed[line.id]}
      {@const folds = !!page && (page.items.length > OPENING || page.next_offset !== null)}
      {@const visible = !page ? [] : folds && !full[line.id] ? page.items.slice(0, FIRST) : page.items}
      <div class="group" data-list={line.id}>
       <p class="line"><button class="link count press-tint" type="button" data-opener={line.id} aria-expanded={open[line.id]} aria-controls={`corrected-${line.id}`} aria-busy={busy[line.id] === 'opening'} onclick={() => toggle(line.id)}>{line.count}</button>{line.rest}{#if busy[line.id] === 'opening'}{' '}<Spinner />{/if}</p>
       <div id={`corrected-${line.id}`} class="under">
        {#if open[line.id] && page}
         <ul aria-label={`${line.count}${line.rest}`} in:peerFade>{#each visible as item (keyOf(item))}{@render pointRow(line.id, item)}{/each}</ul>
         {#if folds && !problem}<button class="link all press-tint" type="button" aria-busy={busy[line.id] === 'all'} aria-disabled={busy[line.id] === 'all'} onclick={() => { if (!busy[line.id]) void (full[line.id] ? showFewer(line.id) : reveal(line.id, true)); }}>{#if busy[line.id] === 'all'}<Spinner />{/if}{full[line.id] ? 'Show fewer' : `Show all ${num(line.total)}`}</button>{/if}
        {/if}
        {#if problem}
         <p><span role="alert">Couldn’t load this list.</span> <Button variant="ghost" size="sm" onclick={() => void reveal(line.id, problem.all)}>Retry</Button></p>
         {#if problem.reference}<ErrorReference reference={problem.reference} />{/if}
        {/if}
       </div>
      </div>
     {/each}
     <p class="note">Counts the corrections CORSIA recognized. A point is one thing you said was wrong, so one correction can make several. Each one opens where you made it.</p>
    {/if}
   </div>
  {/if}
 </div>
</section>

<style>
 /* Flat on the page, with the heading and gap of the Workflows section. */
 .mistakes{container:corrected / inline-size;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-4);min-width:0}
 .sh{display:flex;align-items:baseline;justify-content:space-between}
 h3,p,ul,dl,dd{margin:0;overflow-wrap:anywhere} h3{color:var(--text-primary);font-size:var(--text-body)} p{color:var(--text-primary);font-size:var(--text-subhead)}
 :is(h3,.point):focus{outline:none} :is(h3,.point):focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 /* It takes no width, so it never pushes the heading onto a second line, and is always laid out so it can fade both ways. */
 .refreshing{color:var(--text-secondary);width:0;display:flex;justify-content:flex-end;white-space:nowrap;opacity:0;visibility:hidden;transition:opacity calc(var(--dur-tight) * 0.7) var(--ease-snap),visibility 0s calc(var(--dur-tight) * 0.7)} .refreshing.on{opacity:1;visibility:visible;transition:opacity var(--dur-tight) var(--ease-snap)}
 .swap{position:relative;min-width:0} .skeleton{height:calc(5 * var(--touch-target));border-radius:var(--radius-xs);background:var(--bg-hover)}
 /* Set in change(): out of the layout while it fades. */
 .swap > :global(.skeleton.leaving){position:absolute;inset:0 0 auto 0}
 .loaded{display:grid;grid-template-columns:minmax(0,1fr);min-width:0}
 p.note{color:var(--text-secondary);font-size:var(--text-footnote)} .group + .note{margin-top:var(--space-3)}
 .sr-only{position:absolute;width:var(--space-px-2);height:var(--space-px-2);overflow:hidden;clip-path:inset(50%);white-space:nowrap}
 /* The first line's middle sits half a touch target down, so the count's tap area stays in its own row however the line wraps. */
 .line{min-height:var(--touch-target);padding-top:calc((var(--touch-target) - 1lh) / 2)}
 button.link{position:relative;font:inherit;color:var(--accent-text);text-decoration:underline;background:none;border:0;padding:0;text-align:start;cursor:pointer;overflow-wrap:anywhere} button.count{font-weight:var(--fw-semibold)}
 button.link::after{content:'';position:absolute;top:50%;left:50%;width:max(100%, var(--touch-target));height:var(--touch-target);transform:translate(-50%,-50%)}
 button.link:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:var(--radius-2xs)}
 button.all{display:inline-flex;align-items:center;gap:var(--space-2);min-height:var(--touch-target);font-size:var(--text-subhead)}
 .under{padding-inline-start:var(--space-4)}
 ul{list-style:none;padding:0;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-5);padding-block:var(--space-2) var(--space-3)}
 .point{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-1);max-width:46rem}
 .made{color:var(--text-secondary);font-size:var(--text-footnote)} p.muted{color:var(--text-secondary)} .error-text{color:var(--red-text);font-size:var(--text-footnote)}
 /* Labels are one column and values the next, so a value that wraps hangs under itself. The label column holds the longest label, so values line up from row to row. */
 dl{display:grid;grid-template-columns:10em minmax(0,1fr);gap:var(--space-1) var(--space-3);font-size:var(--text-footnote)} dl > div{display:contents} dt{color:var(--text-secondary)} dd{color:var(--text-primary)}
 @container corrected (max-width:30rem){ .under{padding-inline-start:var(--space-3)} }
</style>
