<script lang="ts">
 import { onDestroy, onMount, tick, untrack } from 'svelte';
 import { get } from 'svelte/store';
 import { clipFade } from '$lib/actions/clipFade';
 import { ms, peerFade } from '$lib/popoverMotion';
 import { emitProductEvent } from '$lib/product_events';
 import { measurementScope, writeMeasurementScope } from '$lib/stores/measurement';
 import { measurementAgents } from '$lib/stores/measurementAgents';
 import { measurementAgentName } from '$lib/stores/measurementScopeTitle';
 import { projects } from '$lib/stores/projects';
 import { threads } from '$lib/stores/threads';
 import { toasts } from '$lib/stores/toast';
 import { dayLabel } from '$lib/time';
 import MeasurementCorrectedPoint from './MeasurementCorrectedPoint.svelte';
 import Button from './ui/Button.svelte';
 import ErrorReference from './ui/ErrorReference.svelte';
 import Spinner from './ui/Spinner.svelte';
 import { FAILED, find, LEFT, openWhereMade, type Failure, type Gone } from './correctedPointOpen';
 import { countLines, keyOf, num, type Counts, type ListId, type Page, type Point } from './correctedPoints';
 import { countsKept, keepCounts, keepList, keyFor, listsKept, type Shown } from './correctedMistakesKept';
 import { dropReturn, glide, holdPlace, keepReturn, lookedAt, onReconnect, read, referenceOf, superseded, takeReturn, type Flags } from './correctedMistakesRead';

 const FIRST = 5;
 /** One more than is shown first: "Show all" is offered only when it would add two rows or more. */
 const OPENING = FIRST + 1;
 /** The most rows the server gives in one read (`PAGE_MAX` in its route). */
 const PAGE = 200;

 const none = (): Flags => ({ waiting: false, sorted: false, set_aside: false });
 // Read before the first render, so what is drawn first is already what was left.
 const saved = takeReturn();
 if (saved) writeMeasurementScope(saved.scope);
 const firstKey = keyFor(saved?.scope ?? get(measurementScope));

 let shown = $state.raw<Shown | null>(countsKept(firstKey));
 /** The last read of the counts failed. Any still shown are from an earlier read. */
 let failed = $state<{ reference?: string } | null>(null);
 let retrying = $state(false);
 let refreshing = $state(false);
 let rows = $state.raw<Partial<Record<ListId, Page>>>(saved ? listsKept(firstKey, saved.open) : {});
 let open = $state<Flags>(saved?.open ?? none());
 let full = $state<Flags>(saved?.full ?? none());
 /** The rows showing all their names, kept here so a return draws them as they were left. */
 let names = $state<Record<string, boolean>>(saved?.names ?? {});
 let busy = $state<Partial<Record<ListId, 'opening' | 'all'>>>({});
 let listFailed = $state<Partial<Record<ListId, { reference?: string; all: boolean }>>>({});
 let opening = $state<string | null>(null);
 let failure = $state<{ row: string; why: Failure; reference?: string } | null>(null);
 let root = $state<HTMLElement>();
 let controller: AbortController | null = null;
 const listReads = new Map<ListId, AbortController>();
 let returning = saved;
 /** The row a return went to, until the lists have been read again: that can take the row, and the focus with it. */
 let returnedTo = saved?.opener;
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

 /** Set while change() measures: it holds the page by what it finds then, so nothing may still be growing or shrinking. */
 let still = false;
 const unfold = (node: HTMLElement) => still ? { duration: 0 } : clipFade(node);
 /** Set while rows or counts leave because of a press: they close up, and otherwise just go. All that leave one list in one
  * change must do the same: Svelte never removes any of them when some go at once and others take time. */
 let leaving = false;
 const goes = (node: HTMLElement) => leaving ? clipFade(node) : { duration: 0 };
 /** A list on its way back to its first rows, cut to those in view. */
 let cut = $state<{ id: ListId; rows: number } | null>(null);

 /**
  * Puts what a read brought on the page without moving what the person is looking at. `pressed`: they asked for it with
  * Retry. `instead` takes the focus if the change removed what had it.
  */
 async function change(apply: () => void, pressed = false, instead: () => HTMLElement | null | undefined = heading) {
  const box = scroller();
  const held = box && root ? lookedAt(root, box, pressed) : null;
  const from = held?.getBoundingClientRect().top ?? 0;
  const focused = !!root?.contains(document.activeElement);
  // It fades over what replaces it, so it gives up its height now and not once its fade has started.
  root?.querySelector('.skeleton')?.classList.add('leaving');
  still = true;
  apply();
  await tick();
  still = false;
  if (focused && document.activeElement === document.body) instead()?.focus({ preventScroll: true });
  // A return holds its own place.
  if (box && held?.isConnected && !stopHolding) box.scrollTop += held.getBoundingClientRect().top - from;
 }

 function stopLists() {
  for (const reading of listReads.values()) reading.abort();
  listReads.clear();
 }
 function closeLists() {
  stopLists();
  open = none(); full = none(); names = {}; rows = {}; busy = {}; listFailed = {}; failure = null;
 }

 /** `scope`: the page opened or its project or agent changed. `press`: Retry. `again`: the connection came back after a failure. */
 async function load(by: 'scope' | 'press' | 'again' = 'scope') {
  controller?.abort();
  const next = new AbortController(); controller = next;
  const scope = get(measurementScope);
  const key = keyFor(scope);
  const started = performance.now();
  // A later visit reads again quietly; "Refreshing…" is for a change of project or agent.
  refreshing = !!shown && shown.key !== key;
  // A line that says a read failed stays while it is read again, and Retry with it.
  if (by === 'scope') failed = null;
  try {
   const counts = await read<Counts>('', scope, next.signal);
   if (typeof counts?.waiting !== 'number' || typeof counts.sorted_points !== 'number') throw new Error('corrected mistakes response shape');
   if (controller !== next) return;
   await change(() => {
    if (shown && shown.key !== key) closeLists();
    shown = { counts, scope, key };
    keepCounts(shown);
    failed = null;
   }, by === 'press');
   restore();
   await Promise.all(countLines(counts).filter((line) => (open[line.id] || listFailed[line.id]) && !busy[line.id]).map((line) => renew(line.id)));
   await tick();
   if (controller !== next || !returnedTo) return;
   const row = returnedTo; returnedTo = undefined;
   if (document.activeElement === document.body) (rowOf(row) ?? standIn(row.split(':')[0] as ListId))?.focus({ preventScroll: true });
  } catch (problem) {
   if (controller !== next) return;
   console.warn('[corrected-mistakes] load failed', problem);
   // Counts read for another selection would sit under this one's name, so they go. The same selection's stay.
   await change(() => {
    if (shown?.key !== key) { shown = null; closeLists(); }
    failed = { reference: referenceOf(problem) };
   }, by === 'press');
  } finally {
   if (controller === next && refreshing) {
    // Stays long enough to be read, so a quick read does not flash it.
    setTimeout(() => { if (controller === next) refreshing = false; }, Math.max(0, ms('--dur-hero-plus') - (performance.now() - started)));
   }
  }
 }

 /**
  * Reads a list from its start until it holds `size` rows or ends. Null when something newer took over.
  * A row added at the top between two reads moves the rest down, so a page can start with rows the last one ended with.
  */
 async function readList(id: ListId, size: number): Promise<Page | null> {
  if (!shown) return null;
  const { scope, key } = shown;
  listReads.get(id)?.abort();
  const next = new AbortController(); listReads.set(id, next);
  const items: Point[] = [];
  const held = new Set<string>();
  let offset: number | null = 0;
  while (offset !== null && items.length < size) {
   const page: Page = await read<Page>('/list', scope, next.signal, { list: id, limit: String(Math.min(PAGE, size - items.length)), offset: String(offset) });
   if (listReads.get(id) !== next) return null;
   if (!Array.isArray(page?.items)) throw new Error('corrected mistakes list shape');
   for (const item of page.items) if (!held.has(keyOf(item))) { held.add(keyOf(item)); items.push(item); }
   offset = page.items.length ? page.next_offset : null;
  }
  const page = { items, next_offset: offset };
  keepList(key, id, page);
  return page;
 }

 /** A list already on screen is read again in place; if that fails, what is there stays and the list says so. */
 async function renew(id: ListId) {
  if (!rows[id]) return reveal(id, listFailed[id]?.all ?? full[id], false);
  try {
   const page = await readList(id, full[id] ? Infinity : OPENING);
   if (!page || !open[id]) return;
   await change(() => { rows = { ...rows, [id]: page }; delete listFailed[id]; }, false, () => standIn(id));
  } catch (problem) {
   if (superseded(problem)) return;
   console.warn('[corrected-mistakes] list refresh failed', problem);
   await change(() => { listFailed[id] = { reference: referenceOf(problem), all: full[id] }; });
  }
 }
 async function reveal(id: ListId, all: boolean, pressed = true) {
  const grows = all && !full[id];
  busy[id] = all ? 'all' : 'opening';
  // A list that failed keeps its line and its Retry while it is read again, so the focus keeps its place.
  const pressedRetry = !!listFailed[id];
  try {
   const page = await readList(id, all ? Infinity : OPENING);
   if (!page) return;
   rows = { ...rows, [id]: page };
   if (all) full[id] = true;
   open[id] = true;
   const moves = pressed || !!listOf(id)?.contains(document.activeElement);
   delete busy[id]; delete listFailed[id];
   await tick();
   if (!moves) return;
   if (grows) listOf(id)?.querySelectorAll<HTMLElement>('li.point')[FIRST]?.focus({ preventScroll: true });
   else if (pressedRetry) countOf(id)?.focus({ preventScroll: true });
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
  emitProductEvent('measurement', 'corrected_list_opened', { list: id });
 }

 const topOf = (box: HTMLElement, of = root) => (of?.getBoundingClientRect().top ?? 0) - box.getBoundingClientRect().top;
 function restore() {
  if (!returning) return;
  const { opener, top, sectionTop } = returning; returning = null;
  const box = scroller();
  const page = root?.parentElement;
  if (!box || !page) return;
  const apply = () => { const row = rowOf(opener); const off = row ? topOf(box, row) - top : topOf(box) - sectionTop; if (Math.abs(off) >= 0.5) box.scrollTop += off; };
  apply();
  rowOf(opener)?.focus({ preventScroll: true });
  // What is above can still change height as it is read again: the row, or the section once the row is gone, keeps its place until the person moves.
  stopHolding = holdPlace(page, apply, () => { stopHolding = null; });
 }
 // Drawn from the last read, a return takes its place before the first paint.
 onMount(() => {
  if (shown) restore();
  return onReconnect(() => { if (!retrying && (failed || Object.keys(listFailed).length)) void load('again'); });
 });
 $effect(() => { scopeKey; untrack(() => void load()); });
 onDestroy(() => { controller?.abort(); controller = null; stopLists(); stopHolding?.(); });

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
 const rowOf = (opener: string) => root?.querySelector<HTMLElement>(`[data-opener="${CSS.escape(opener)}"]`);
 /** What takes the focus of a row that left. A list that emptied can still be on the page, closing up, and can't take it. */
 const standIn = (id: ListId) => lines.some((line) => line.id === id) ? countOf(id) : heading();
 async function showFewer(id: ListId) {
  const box = scroller();
  const line = listOf(id)?.querySelector<HTMLElement>('.line');
  // Scroll to the list's own line while the rows are still there, so the page does not jump when they go.
  if (box && line) {
   const over = line.getBoundingClientRect().top - box.getBoundingClientRect().top;
   if (over < 0) await glide(box, box.scrollTop + over);
  }
  // A list can lose a thousand rows here. Those below the window go first, unseen; then those in view close up.
  const above = [...(listOf(id)?.querySelectorAll('li.point') ?? [])].filter((row) => row.getBoundingClientRect().top < window.innerHeight);
  cut = { id, rows: Math.max(FIRST, above.length) };
  await tick();
  leaving = true;
  full[id] = false; cut = null;
  await tick();
  leaving = false;
  countOf(id)?.focus({ preventScroll: true });
 }
 /** Reads the counts and lists again, so a row whose chat or document is gone leaves with its count. */
 async function letGo(id: ListId, item: Point, why: Gone): Promise<boolean> {
  leaving = true;
  await load('press');
  await tick();
  leaving = false;
  if (lines.some((line) => line.id === id) && rows[id]?.items.some((other) => keyOf(other) === keyOf(item))) return false;
  toasts.show(LEFT[why]);
  standIn(id)?.focus({ preventScroll: true });
  return true;
 }

 async function openPoint(event: MouseEvent, id: ListId, item: Point) {
  if (opening) return;
  const pressed = event.currentTarget as HTMLElement;
  const row = `${id}:${keyOf(item)}`;
  const tell = (outcome: 'succeeded' | 'failed', why?: Failure) => emitProductEvent('measurement', 'corrected_point_opened', { list: id, outcome, why });
  const stay = async (why: Failure, reference?: string) => {
   dropReturn();
   opening = null; failure = { row, why, reference };
   await tick();
   pressed.focus({ preventScroll: true });
  };
  opening = row; failure = null;
  const found = await find(item);
  const why = found.why;
  // The person closed the list, or left, while this was asking.
  if (!pressed.isConnected) { opening = null; return; }
  if (why) tell('failed', why);
  if (why && why !== 'unreachable' && await letGo(id, item, why)) { opening = null; return; }
  if (why) return stay(why, found.reference);
  const box = scroller();
  keepReturn({ scope: get(measurementScope), opener: row, top: box ? topOf(box, pressed) : 0, sectionTop: box ? topOf(box) : 0, open, full, names });
  try {
   await openWhereMade(item, found.document);
   tell('succeeded');
  } catch (problem) {
   console.warn('[corrected-mistakes] open failed', problem);
   tell('failed', 'unreachable');
   await stay('unreachable', referenceOf(problem));
  }
 }
</script>

{#snippet countsFailed(what: string)}
 <p><span role="status">{what}</span> <Button variant="ghost" size="sm" ariaDisabled={retrying} onclick={() => void retry()}>{#if retrying}<Spinner />{/if}Retry</Button></p>
 {#if failed?.reference}<ErrorReference reference={failed.reference} />{/if}
{/snippet}
{#snippet listProblem(id: ListId, problem: { reference?: string; all: boolean }, what: string)}
 <div class="problem" transition:unfold>
  <p>{#key problem}<span role="alert">{what}</span>{/key} <Button variant="ghost" size="sm" ariaDisabled={!!busy[id]} onclick={() => { if (!busy[id]) void reveal(id, problem.all); }}>{#if busy[id]}<Spinner />{/if}Retry</Button></p>
  {#if problem.reference}<ErrorReference reference={problem.reference} />{/if}
 </div>
{/snippet}

<section class="mistakes" aria-labelledby="corrected-title" data-testid="measurement-corrected-mistakes" bind:this={root}>
 <div class="sh">
  <h3 id="corrected-title" tabindex="-1">Mistakes you corrected</h3>
  <p class="refreshing" class:on={refreshing} aria-hidden="true">Refreshing…</p>
  <p class="sr-only" role="status">{refreshing ? 'Refreshing…' : ''}</p>
 </div>
 <div class="swap">
  {#if !shown && !failed}<div class="skeleton" role="status" aria-label="Loading mistakes you corrected" out:peerFade></div>
  {:else if !shown}
   <div in:peerFade>{@render countsFailed('Couldn’t load your corrections.')}</div>
  {:else}
   <div class="loaded" in:peerFade>
    {#if failed}<div class="problem" transition:unfold>{@render countsFailed('Couldn’t refresh. These are the last counts loaded.')}</div>{/if}
    {#if !lines.length}
     <p>{shown.counts.any_recorded ? 'No agent has been asked to sort a correction' : 'No corrections recorded'}{scopeName ? ` for ${scopeName}` : ''}.</p>
    {:else}
     {#if shown.counts.since}<p class="note">Since {dayLabel(shown.counts.since)}:</p>{/if}
     {#each lines as line (line.id)}
      {@const page = rows[line.id]}
      {@const problem = listFailed[line.id]}
      {@const rest = !!problem && !!page && problem.all && !full[line.id]}
      {@const folds = !!page && (page.items.length > OPENING || page.next_offset !== null)}
      {@const visible = !page ? [] : folds && !full[line.id] ? page.items.slice(0, FIRST) : cut?.id === line.id ? page.items.slice(0, cut.rows) : page.items}
      <div class="group" data-list={line.id} out:goes>
       <p class="line"><button class="link count press-tint" type="button" data-opener={line.id} aria-expanded={open[line.id]} aria-controls={`corrected-${line.id}`} aria-busy={busy[line.id] === 'opening'} onclick={() => toggle(line.id)}>{line.count}</button>{line.rest}{#if busy[line.id] === 'opening' && !problem}{' '}<Spinner />{/if}</p>
       <div id={`corrected-${line.id}`} class="under">
        {#if problem && !rest}{@render listProblem(line.id, problem, page ? 'Couldn’t refresh this list.' : 'Couldn’t load this list.')}{/if}
        {#if open[line.id] && page}
         <div transition:unfold>
         <ul aria-label={`${line.count}${line.rest}`}>{#each visible as item (keyOf(item))}{@const row = `${line.id}:${keyOf(item)}`}<MeasurementCorrectedPoint {item} list={line.id} {goes} bind:all={names[row]} opener={row} opening={opening === null ? null : opening === row ? 'this' : 'another'} failed={failure?.row === row ? { why: FAILED[failure.why], reference: failure.reference } : null} onopen={(event) => void openPoint(event, line.id, item)} />{/each}</ul>
         {#if folds && !rest}<button class="link all press-tint" type="button" aria-busy={busy[line.id] === 'all'} aria-disabled={busy[line.id] === 'all'} onclick={() => { if (!busy[line.id]) void (full[line.id] ? showFewer(line.id) : reveal(line.id, true)); }}>{#if busy[line.id] === 'all' && !problem}<Spinner />{/if}{full[line.id] ? 'Show fewer' : `Show all ${num(line.total)}`}</button>{/if}
         </div>
        {/if}
        {#if problem && rest}{@render listProblem(line.id, problem, 'Couldn’t load the rest of this list.')}{/if}
       </div>
      </div>
     {/each}
     <p class="note">This counts the corrections CORSIA recognized. A point is one thing you said was wrong, so one correction can make several. Each one opens where you made it.</p>
    {/if}
   </div>
  {/if}
 </div>
</section>

<style>
 /* Flat on the page: DESIGN-SYSTEM 0.2 item 1 rules out a box around content in anything added, the cards beside it included. */
 .mistakes{container:corrected / inline-size;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-4);min-width:0}
 .sh{display:flex;align-items:baseline;justify-content:space-between}
 h3,p,ul{margin:0;overflow-wrap:anywhere} h3{color:var(--text-primary);font-size:var(--text-body)} p{color:var(--text-primary);font-size:var(--text-subhead)}
 h3:focus{outline:none} h3:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 /* It takes no width, so it never pushes the heading onto a second line, and is always laid out so it can fade both ways. */
 .refreshing{color:var(--text-secondary);width:0;display:flex;justify-content:flex-end;white-space:nowrap;opacity:0;visibility:hidden;transition:opacity calc(var(--dur-tight) * 0.7) var(--ease-snap),visibility 0s calc(var(--dur-tight) * 0.7)} .refreshing.on{opacity:1;visibility:visible;transition:opacity var(--dur-tight) var(--ease-snap)}
 /* As tall as one count with its notes: none is shorter, three are taller, so what is below moves least whichever comes. */
 .swap{position:relative;min-width:0} .skeleton{height:calc(5 * var(--touch-target) / 2);border-radius:var(--radius-xs);background:var(--bg-hover)}
 /* Set in change(): out of the layout while it fades. */
 .swap > :global(.skeleton.leaving){position:absolute;inset:0 0 auto 0}
 .loaded{display:grid;grid-template-columns:minmax(0,1fr);min-width:0}
 p.note{color:var(--text-secondary);font-size:var(--text-footnote)} .group + .note{margin-top:var(--space-3)}
 .sr-only{position:absolute;width:var(--space-px-2);height:var(--space-px-2);overflow:hidden;clip-path:inset(50%);white-space:nowrap}
 /* The first line's middle sits half a touch target down, so the count's tap area stays in its own row however the line wraps. */
 .line{min-height:var(--touch-target);padding-top:calc((var(--touch-target) - 1lh) / 2)}
 .mistakes :global(:where(button.link)){position:relative;font:inherit;color:var(--accent-text);text-decoration:underline;background:none;border:0;padding:0;text-align:start;cursor:pointer;overflow-wrap:anywhere} button.count{font-weight:var(--fw-semibold)}
 .mistakes :global(:where(button.link)::after){content:'';position:absolute;top:50%;left:50%;width:max(100%, var(--touch-target));height:var(--touch-target);transform:translate(-50%,-50%)}
 .mistakes :global(:where(button.link):focus-visible){outline:2px solid var(--accent);outline-offset:2px;border-radius:var(--radius-2xs)}
 button.all{display:inline-flex;align-items:center;gap:var(--space-2);min-height:var(--touch-target);font-size:var(--text-subhead)}
 .under{padding-inline-start:var(--space-4)} .problem{padding-bottom:var(--space-3)}
 ul{list-style:none;padding:0;display:grid;grid-template-columns:minmax(0,1fr)}
 @container corrected (max-width:30rem){ .under{padding-inline-start:var(--space-3)} }
</style>
