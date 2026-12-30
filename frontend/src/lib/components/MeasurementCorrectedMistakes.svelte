<script lang="ts">
 import { onDestroy, onMount, tick, untrack } from 'svelte';
 import { get } from 'svelte/store';
 import { ms, peerFade } from '$lib/popoverMotion';
 import { emitProductEvent } from '$lib/product_events';
 import { measurementScope, writeMeasurementScope } from '$lib/stores/measurement';
 import { measurementAgents } from '$lib/stores/measurementAgents';
 import { measurementGrain, viewerTimeZone } from '$lib/stores/measurementGrain';
 import { measurementAgentName } from '$lib/stores/measurementScopeTitle';
 import { projects } from '$lib/stores/projects';
 import { threads } from '$lib/stores/threads';
 import { dayLabel } from '$lib/time';
 import MeasurementCorrectedOverview from './MeasurementCorrectedOverview.svelte';
 import MeasurementCorrectedPoint from './MeasurementCorrectedPoint.svelte';
 import MeasurementCorrectedTrend from './MeasurementCorrectedTrend.svelte';
 import MeasurementCorrectedTrendFailed from './MeasurementCorrectedTrendFailed.svelte';
 import MeasurementReadFailed, { type Failed } from './MeasurementReadFailed.svelte';
 import Spinner from './ui/Spinner.svelte';
 import { BUCKETS, countLines, keyOf, num, type ListId, type Point } from './correctedPoints';
 import { countsKept, keepCounts, keepTrend, keyFor, trendKept, type Shown, type ShownTrend } from './correctedMistakesKept';
 import { focusSeen, glideTo, holdLookedAt, holdPlace, inView, keepFocus, lookedAt, movedOn, offer, pressOnce, read, readCounts, referenceOf, retryIn, takeReturn, untilRead, type Watch } from './correctedMistakesRead';
 import { CorrectedLists, FIRST, OPENING, type Problem, type Renewed } from './correctedLists.svelte';
 import { hasList, isOverviewList, isPeriod, type Breakdown, type Overview } from './correctedOverview';
 import { hasPeriod, type Trend } from './correctedTrend';

 /** `workflows`: whether the page's Workflows table has rows. */
 let { workflows = false }: { workflows?: boolean } = $props();

 // Read before the first render, so what is drawn first is already what was left.
 const saved = takeReturn();
 if (saved) { writeMeasurementScope(saved.scope); if (saved.grain) measurementGrain.set(saved.grain); }
 const firstKey = keyFor(saved?.scope ?? get(measurementScope));

 let shown = $state.raw<Shown | null>(countsKept(firstKey));
 /** Counts or an open list could not be refreshed. */
 let failed = $state<Failed | null>(null);
 let periodsFailed = $state<Failed | null>(null);
 /** The counts read by a try nobody pressed for, or is still there for, which the press on "Show your corrections" draws. */
 let countsReady: Overview | null = null;
 /** Whether the person is still there for what they pressed for, until every read of that press is in. */
 let press: Watch | null = null;
 /** What the person pressed for is being read, so nothing else starts a read over it. */
 let retrying = $state(false);
 let refreshing = $state(false), refreshingSince = 0;
 let trend = $state.raw<ShownTrend | null>(trendKept(firstKey, get(measurementGrain)));
 /** The trend's last read failed, and how many times in a row. */
 let trendFailed = $state<Failed & { tries: number } | null>(null);
 let trendRetrying = $state(false);
 /** The chart read by a try nobody pressed for, or is still there for, which the press on "Show the chart" draws. */
 let trendReady: ShownTrend | null = null;
 /** The last read of the trend failed with an earlier chart still drawn. */
 let trendOld = $state<Failed | null>(null);
 let chosen = $state<Breakdown>(saved?.breakdown ?? 'cause');
 let periodsOpen = $state(saved?.periodsOpen ?? false);
 let overviewSeen = false;
 function seeOverview() {
  if (overviewSeen) return;
  overviewSeen = true;
  emitProductEvent('measurement', 'corrected_overview_seen');
 }
 let root = $state<HTMLElement>();
 let controller: AbortController | null = null, trying: AbortController | null = null, trendController: AbortController | null = null;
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
 /** What is on screen is from an earlier read, because the last one of the counts or of the drawn chart failed. */
 const stale = $derived((shown ? failed : null) ?? (!shown || lines.length ? trendOld ?? periodsFailed : null));

 /** Drawn figures are still those of the project or agent chosen before. */
 const behind = $derived(!!shown && shown.key !== scopeKey || (!shown || !!lines.length) && !!trend && trend.key !== scopeKey);
 // "Refreshing…" is for a change of project or agent; a later visit reads again quietly. It stays long enough to be read, so a quick read does not flash it.
 $effect(() => {
  if (behind) { if (!untrack(() => refreshing)) refreshingSince = performance.now(); refreshing = true; }
  else { const ends = setTimeout(() => { refreshing = false; }, Math.max(0, ms('--dur-hero-plus') - (performance.now() - refreshingSince))); return () => clearTimeout(ends); }
 });

 const scroller = () => root?.closest<HTMLElement>('.measurement-scroller') ?? null;
 const heading = () => root?.querySelector<HTMLElement>('#corrected-title') ?? null;
 const chartHeading = () => root?.querySelector<HTMLElement>('.trend h4') ?? heading();

 const lists = new CorrectedLists({
  from: (id) => isPeriod(id) ? trend : shown,
  root: () => root,
  scroller,
  change: (apply, pressed, instead) => change(apply, pressed, instead),
  reload: async () => { await pressing(root, async () => { await load('row'); await loadTrend('row'); }); },
  exists: (id) => isPeriod(id) ? !!trend && hasPeriod(trend.trend, trend.grain, id) : !!shown && hasList(shown.counts, id),
  fallback: (id) => root?.querySelector<HTMLElement>(isPeriod(id) ? '[data-periods]' : id.includes('/') ? '.segment.active' : '#corrected-title') ?? heading(),
  place: () => ({ breakdown: chosen, periodsOpen }),
 }, saved, firstKey);
 const unfold = lists.unfold;
 const { comes, goes, closes } = lists;

 /**
  * Puts what a read brought on the page without moving what the person is looking at. `pressed`: they asked for it with
  * Retry. `instead` takes the focus if the change removed what had it; with none, what stands in for the list it was in,
  * and the heading for what was in no list.
  */
 const change = (...how: Parameters<typeof draw>) => press ? press.ours(() => draw(...how)) : draw(...how);
 async function draw(apply: () => void, pressed = false, instead?: () => HTMLElement | null | undefined) {
  const had = document.activeElement as HTMLElement | null;
  const list = had?.closest<HTMLElement>('[data-list]')?.dataset.list ?? had?.dataset.opener?.split(':')[0];
  const stand = instead ?? (list ? () => lists.standIn(list) : heading);
  const box = scroller();
  const point = lists.opening ? lists.rowOf(lists.opening)?.closest('li.point') : null;
  const points = point ? [...root!.querySelectorAll('li.point')] : [];
  const holds = point ? points.slice(0, points.indexOf(point) + 1).reverse() : [box && root ? lookedAt(root, box, pressed) : null];
  const places = holds.map((el) => ({ el, from: el?.getBoundingClientRect().top ?? 0 }));
  lists.still = true;
  // It fades over what replaces it, so it gives up its height then and not once its fade has started. The chart alone replaces nothing.
  await keepFocus(root, () => { apply(); if (shown || failed) root?.querySelector('.skeleton')?.classList.add('leaving'); }, stand);
  lists.still = false;
  // A return holds its own place.
  const held = places.find(({ el }) => el?.isConnected);
  if (box && held && !stopHolding) box.scrollTop += held.el!.getBoundingClientRect().top - held.from;
 }

 /** `scope`: page or filter changed. `press`: Retry. `row`: a row they pressed was gone, or a list emptied. */
 async function load(by: 'scope' | 'press' | 'row' = 'scope', held: Overview | null = null) {
  controller?.abort(); trying?.abort(); countsReady = null;
  const left = by === 'scope' ? null : press;
  const next = new AbortController(); controller = next; retrying = !!left;
  const scope = get(measurementScope), key = keyFor(scope);
  // A line that says a read failed stays while it is read again, and Retry with it.
  if (by === 'scope') failed = null;
  try {
   const grain = get(measurementGrain);
   const counts = held ?? await readCounts(scope, next.signal, grain, viewerTimeZone());
   // What a Retry reads is all in before it is asked, once, whether they are still there: then all of it is drawn, or offered.
   const rows = by === 'press' ? await lists.readWith((id) => hasList(counts, id), scope, next.signal) : null;
   if (controller !== next) return;
   const pressed = !!left && !left.gone(), had = !!shown;
   // It would replace what they have gone on to, or open over it, so it waits for a press, as when nobody pressed.
   if (failed && !pressed && (!shown || by === 'press')) return await late(failed, next.signal, false, counts, rows);
   await change(() => {
    if (shown && shown.key !== key) lists.close(isOverviewList);
    shown = { counts, scope, key, grain };
    keepCounts(shown);
    if (rows) failed = lists.put(rows);
    else if (!lists.stale(isOverviewList).length) failed = null;
   }, pressed, rows ? () => had && stale ? retryIn(root) : heading() : undefined);
   restore();
   const problem = rows ? null : await lists.renewAll(isOverviewList);
   if (controller !== next) return;
   if (!rows) await change(() => { failed = problem; }, pressed, () => stale ? retryIn(root) : heading());
   restoreFocus(isOverviewList);
  } catch (problem) {
   if (controller !== next) return;
   console.warn('[corrected-mistakes] load failed', problem);
   // Counts read for another selection would sit under this one's name, so they go. The same selection's stay.
   await change(() => {
    if (shown?.key !== key) { shown = null; lists.close(isOverviewList); }
    failed = { reference: referenceOf(problem) };
   }, !!left && !left.gone(), () => retryIn(root));
  } finally {
   if (controller === next) retrying = false;
  }
 }

 /** The trend is read on its own, so a slow or failed one holds up neither the counts nor the breakdown. Returns whether a press drew it with the person still there. */
 async function loadTrend(by: 'scope' | 'press' | 'row' | 'again' = 'scope', held: ShownTrend | null = null) {
  trendController?.abort(); trendReady = null;
  const left = by === 'press' || by === 'row' ? press : null;
  const next = new AbortController(); trendController = next; trendRetrying = !!left;
  const scope = get(measurementScope), grain = get(measurementGrain);
  const key = keyFor(scope);
  if (by === 'scope') trendFailed = trendOld = periodsFailed = null;
  try {
   const found = held?.trend ?? await read<Trend>('/trend', scope, next.signal, { grain, timezone: viewerTimeZone() });
   if (!Array.isArray(found?.periods) || !Array.isArray(found.breaks)) throw new Error('corrected mistakes trend shape');
   const rows = by === 'press' || by === 'again' ? await lists.readWith((id) => hasPeriod(found, grain, id), scope, next.signal) : null;
   if (trendController !== next) return false;
   const pressed = !!left && !left.gone(), had = !!trend;
   const old = trendOld ?? periodsFailed;
   if (trend && old && !pressed && by !== 'row') { await late(old, next.signal, true, found, rows); return false; }
   const box = scroller();
   if (!pressed && !trend && trendFailed && root && box) {
    // Drawing it would move what is on screen, so it waits for a press there, as the lists do. Out of sight it takes its place unseen.
    const part = root.querySelector('.trend-shell');
    if (inView(box)(part ?? root)) { trendReady = { trend: found, scope, grain, key }; trendRetrying = false; await offer(trendFailed, part); return false; }
    stopHolding ??= holdLookedAt(root, box, () => { stopHolding = null; });
   }
   await change(() => {
    lists.close((id) => isPeriod(id) && (!!trend && trend.key !== key || !id.startsWith(grain === 'days' ? 'day/' : 'week/')));
    trend = { trend: found, scope, grain, key };
    keepTrend(trend);
    trendFailed = trendOld = null;
    if (rows) periodsFailed = lists.put(rows);
   }, pressed, !had ? chartHeading : rows ? () => stale ? retryIn(root) : heading() : undefined);
   const problem = rows ? null : await lists.renewAll(isPeriod);
   if (trendController !== next) return false;
   if (!rows) await change(() => { periodsFailed = problem; }, pressed, () => stale ? retryIn(root) : heading());
   restoreFocus(isPeriod);
   return pressed;
  } catch (problem) {
   if (trendController !== next || next.signal.aborted) return false;
   console.warn('[corrected-mistakes] trend failed', problem);
   await change(() => {
    // The old chart stays only for the selection it was read for. A switch of Days or Weeks that fails keeps it, under its own unit.
    if (trend && trend.key !== key) { trend = null; lists.close(isPeriod); }
    trendFailed = { reference: referenceOf(problem), tries: (trendFailed?.tries ?? 0) + 1 };
    // The chart's own failure speaks for its open periods too, so one try reads it, not two.
    periodsFailed = null;
    if (!trend) trendOld = null;
    else if (by !== 'again' || !trendOld) trendOld = { reference: trendFailed.reference };
   }, !!left && !left.gone(), () => retryIn(root));
   return false;
  } finally {
   if (trendController === next) trendRetrying = false;
  }
 }

 const topOf = (box: HTMLElement, of = root) => (of?.getBoundingClientRect().top ?? 0) - box.getBoundingClientRect().top;
 function restore() {
  if (!returning) return;
  const { opener, top, sectionTop } = returning; returning = null;
  const box = scroller();
  const page = root?.parentElement;
  if (!box || !page) return;
  const apply = () => { const row = lists.rowOf(opener); const off = row ? topOf(box, row) - top : topOf(box) - sectionTop; if (Math.abs(off) >= 0.5) box.scrollTop += off; };
  apply();
  lists.rowOf(opener)?.focus({ preventScroll: true });
  // What is above can still change height as it is read again: the row, or the section once the row is gone, keeps its place until the person moves.
  stopHolding = holdPlace(page, box, apply, () => { stopHolding = null; });
 }
 // Drawn from the last read, a return takes its place before the first paint.
 onMount(() => { if (shown || saved && lists.rowOf(saved.opener)) restore(); });
 function restoreFocus(includes: (id: string) => boolean) {
  if (!returnedTo || !includes(returnedTo.split(':')[0])) return;
  const row = returnedTo; returnedTo = undefined;
  if (document.activeElement === document.body) (lists.rowOf(row) ?? lists.standIn(row.split(':')[0]))?.focus({ preventScroll: true });
 }

 async function tryAgain() {
  if (retrying || trendRetrying) return;
  trying?.abort();
  const { signal } = trying = new AbortController();
  const periods = periodsFailed && !periodsFailed.ready ? periodsFailed : null;
  // Stopped with loadTrend's, whose answer then counts.
  if (periods) { trendController?.abort(); trendController = new AbortController(); }
  await Promise.allSettled([
   failed && !failed.ready && tryRefresh(failed, signal, false),
   periods && tryRefresh(periods, trendController!.signal, true),
   lists.tryFailed(signal),
  ]);
 }
 /** What was read after the person had gone on, or without a press. Its lists may still fail to be read: then the line stays as it is. */
 const late = (...what: Parameters<typeof tryRefresh>) => tryRefresh(...what).catch((problem) => { console.warn('[corrected-mistakes] late refresh failed', problem); });
 /** Clears the line when nothing has changed; else it offers what was read, and the figures stay as they are. */
 async function tryRefresh(problem: Failed, signal: AbortSignal, period: boolean, found?: Overview | Trend, pages?: Renewed | null) {
  const before = period ? trend : shown;
  const scope = get(measurementScope), grain = get(measurementGrain), timezone = viewerTimeZone();
  const fresh = found ?? (period ? await read<Trend>('/trend', scope, signal, { grain, timezone }) : await readCounts(scope, signal, grain, timezone));
  const rows = lists.against(pages ?? await lists.readWith((id) => 'periods' in fresh ? hasPeriod(fresh, grain, id) : hasList(fresh, id), scope, signal));
  if (signal.aborted || problem !== (period ? trendOld ?? periodsFailed : failed) || rows === 'failed') return;
  const previous = before && ('counts' in before ? before.counts : before.trend);
  if (rows === 'same' && previous && (!period || before.grain === grain) && JSON.stringify(previous) === JSON.stringify(fresh)) {
   await change(() => { if (period) trendFailed = trendOld = periodsFailed = null; else failed = null; });
  } else {
   if (!period && !shown) countsReady = fresh as Overview;
   if (period) trendRetrying = false; else retrying = false;
   await offer(problem, shown || period ? root?.querySelector('.old') : root?.querySelector('.none'));
  }
 }
 const unread = $derived(!!failed && !failed.ready || !!periodsFailed && !periodsFailed.ready || lists.unread);
 $effect(() => unread ? untilRead(tryAgain) : undefined);
 const trendUnread = $derived(!!trendFailed && !trendFailed.ready && !trendOld?.ready);
 $effect(() => trendUnread ? untilRead(async () => { if (!trendRetrying) await loadTrend('again'); }) : undefined);
 $effect(() => { scopeKey; $measurementGrain; untrack(() => { void load(); void loadTrend(); }); });
 onDestroy(() => { controller?.abort(); controller = null; trendController?.abort(); trendController = null; trying?.abort(); press?.stop(); lists.leave(); stopHolding?.(); });

 /** Runs what a press reads. `line`: what they pressed in. Returns whether they are still there. */
 async function pressing(line: Element | null | undefined, reads: () => Promise<unknown>) {
  press?.stop();
  const mine = press = movedOn(scroller(), line); returnedTo = undefined;
  await reads(); await tick();
  mine.stop(); if (press === mine) press = null;
  return !mine.gone();
 }
 /** One outage is one press: whichever line it is on, Retry reads again every part that failed. `chart`: the line in the chart's place. */
 async function retry(chart = false) {
  let drew: unknown = false;
  const stayed = await pressing(chart ? root?.querySelector('.trend-shell') : root, () => Promise.all([
   failed && load('press', shown ? null : countsReady),
   (trendFailed || trendOld || periodsFailed) && loadTrend('press', trendReady).then((did) => { drew = did; }),
  ]));
  if (stayed && chart) { if (drew) focusSeen(scroller(), chartHeading()); }
  else if (stayed && !stale && !failed) heading()?.focus({ preventScroll: true });
 }
</script>

{#snippet listProblem(id: string, problem: Problem, what: string, show: string, of?: string)}
 <div class="problem" transition:unfold><MeasurementReadFailed {problem} {what} {show} {of} again={!!lists.busy[id]} onpress={() => void lists.reveal(id, problem.all)} /></div>
{/snippet}
{#snippet points(id: string, items: Point[], kind: ListId)}
 {#each items as item (keyOf(item))}{@const row = `${id}:${keyOf(item)}`}<MeasurementCorrectedPoint {item} list={kind} {comes} {goes} bind:all={lists.names[row]} opener={row} opening={lists.opening} failed={lists.failedRow()} onopen={(event, opens) => void lists.openPoint(event, id, kind, item, opens)} />{/each}
{/snippet}
<!-- The rows a count opens: one of the three counts, a group or a period. -->
{#snippet under(id: string, label: string, total: number, countText = label)}
 {@const page = lists.rows[id]}
 {@const problem = lists.failed[id]}
 {@const rest = !!problem && !!page && problem.all && !lists.full[id]}
 {@const folds = !!page && (page.items.length > OPENING || page.next_offset !== null)}
 {@const visible = !page ? [] : folds && !lists.full[id] ? page.items.slice(0, FIRST) : page.items.filter((item, index) => index < FIRST || lists.cut?.id !== id || lists.cut.openers.has(`${id}:${keyOf(item)}`))}
 <div id={`corrected-${id}`} class="under">
  {#if problem && !rest}{@render listProblem(id, problem, 'Couldn’t load this list.', 'Show this list', countText)}{/if}
  {#if lists.open[id] && page}
   <div transition:unfold>
   {#if isPeriod(id)}
    {#each BUCKETS as bucket (bucket.id)}{@const items = visible.filter((item) => (item.bucket ?? 'sorted') === bucket.id)}{#if items.length}<h5>{bucket.label}</h5><ul aria-label={`${bucket.label}, ${label}`}>{@render points(id, items, bucket.id)}</ul>{/if}{/each}
   {:else}<ul aria-label={label}>{@render points(id, visible, id.includes('/') ? 'sorted' : id as ListId)}</ul>{/if}
   {#if folds && !rest}<button class="link all press-tint" type="button" aria-busy={lists.busy[id] === 'all'} aria-disabled={lists.busy[id] === 'all'} onclick={() => { if (!lists.busy[id]) void (lists.full[id] ? lists.showFewer(id) : lists.reveal(id, true)); }}>{#if lists.busy[id] === 'all' && !problem}<Spinner />{/if}{lists.full[id] ? 'Show fewer' : `Show all ${num(total)}`}</button>{/if}
   </div>
  {/if}
  {#if problem && rest}{@render listProblem(id, problem, 'Couldn’t load the rest of this list.', `Show all ${num(total)}`)}{/if}
 </div>
{/snippet}
{#snippet trendProblem()}{#if trendFailed}<MeasurementCorrectedTrendFailed problem={trendFailed} again={trendRetrying} onpress={() => void retry(true)} />{/if}{/snippet}

<section class="mistakes" aria-labelledby="corrected-title" data-testid="measurement-corrected-mistakes" bind:this={root} use:pressOnce>
 <div class="sh">
  <h3 id="corrected-title" tabindex="-1">Mistakes you corrected</h3>
  <p class="refreshing" class:on={refreshing} aria-hidden="true">Refreshing…</p>
  <p class="sr-only" role="status">{refreshing ? 'Refreshing…' : ''}</p>
  <div class="old" class:on={!!stale}>{#if stale}<MeasurementReadFailed problem={stale} what="Couldn’t refresh." show="Show updates" of="Mistakes you corrected" brief again={retrying || trendRetrying} onpress={() => void retry()} />{/if}</div>
 </div>
 <div class="swap">
  {#if !shown && !failed}<div class="skeleton" role="status" aria-label="Loading mistakes you corrected" out:peerFade></div>
  {:else if !shown}
   <div class="none" class:under-old={!!stale} in:peerFade>{#if failed}<MeasurementReadFailed problem={failed} what="Couldn’t load your corrections." show="Show your corrections" again={retrying} onpress={() => void retry()} />{/if}</div>
  {:else}
   <div class="loaded" in:peerFade>
    {#if !lines.length}
     <p class="nothing">{shown.counts.any_recorded ? 'No agent has been asked to sort a correction' : 'No corrections recorded'}{scopeName ? ` for ${scopeName}` : ''}.</p>
    {:else}
     {#if shown.counts.since}<p class="note">Since {dayLabel(shown.counts.since)}:</p>{/if}
     {#each lines as line (line.id)}
      <div class="group" data-list={line.id} out:closes>
       <p class="line" data-line={line.id}><button class="link count press-tint" type="button" data-opener={line.id} aria-expanded={!!lists.open[line.id]} aria-controls={`corrected-${line.id}`} aria-busy={lists.busy[line.id] === 'opening'} onclick={() => lists.toggle(line.id)}>{line.count}</button>{line.rest}{#if lists.busy[line.id] === 'opening' && !lists.failed[line.id]}{' '}<Spinner />{/if}</p>
       {@render under(line.id, `${line.count}${line.rest}`, line.total, line.count)}
      </div>
     {/each}
     <p class="note">This counts the corrections CORSIA recognized. A point is one thing you said was wrong, so one correction can make several. The link on each point’s first line opens the chat, document or decision you made it in.</p>
    {/if}
   </div>
  {/if}
 </div>
 {#if shown && shown.counts.sorted_points > 0 && shown.counts.since}
  <div transition:unfold><div in:peerFade><MeasurementCorrectedOverview groups={shown.counts.groups} since={shown.counts.since} agent={shown.scope.agent} grain={shown.grain} bind:chosen {lists} {under} onseen={seeOverview} /></div></div>
 {/if}
 {#if (shown ? lines.length : !failed || trend || !trendFailed) && trend?.trend.since !== null}
  <div transition:unfold><MeasurementCorrectedTrend shown={trend} grain={$measurementGrain} failed={trendFailed ? trendProblem : null} bind:open={periodsOpen} {lists} {under} {unfold} /></div>
 {/if}
 <!-- Last in the section, so nothing being read moves when it arrives. -->
 {#if workflows && shown && shown.counts.sorted_points > 0 && shown.counts.since}<p class="note by-workflow">For corrections by workflow, see Your corrections per run in <button class="link press-tint" type="button" onclick={() => void glideTo('#workflows-title')}>Workflows</button>. It also counts work you sent back, so its figures differ from these.</p>{/if}
</section>

<style>
 /* Flat on the page: DESIGN-SYSTEM 0.2 item 1 rules out a box around content in anything added, the cards beside it included. */
 .mistakes{container:corrected / inline-size;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-4);min-width:0}
 .sh{position:relative;display:flex;align-items:baseline;justify-content:space-between}
 h3,p,ul{margin:0;overflow-wrap:anywhere} h3{color:var(--text-primary);font-size:var(--text-body)} p{color:var(--text-primary);font-size:var(--text-subhead)}
 h3:focus{outline:none} h3:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 /* It takes no width, so it never pushes the heading onto a second line, and is always laid out so it can fade both ways. */
 .refreshing{color:var(--text-secondary);width:0;display:flex;justify-content:flex-end;white-space:nowrap;opacity:0;visibility:hidden;transition:opacity calc(var(--dur-tight) * 0.7) var(--ease-snap),visibility 0s calc(var(--dur-tight) * 0.7)} .refreshing.on{opacity:1;visibility:visible;transition:opacity var(--dur-tight) var(--ease-snap)}
 /* Over the heading's row and the gap under it, so it moves nothing when it comes or goes. */
 .old{position:absolute;z-index:1;inset-block:0;inset-inline-end:0;text-align:end;white-space:nowrap;opacity:0} .old.on{opacity:1;transition:opacity var(--dur-tight) var(--ease-snap)}
 @container corrected (max-width:22.5rem){ .old{inset-block:100% -100%} .nothing{margin-top:var(--space-7)} .none.under-old{padding-top:var(--space-7)} }
 /* As tall as one count with its notes: none is shorter, three are taller, so what is below moves least whichever comes. */
 .swap{position:relative;min-width:0} .none{min-height:calc(5 * var(--touch-target) / 2)} .skeleton{height:calc(5 * var(--touch-target) / 2);border-radius:var(--radius-xs);background:var(--bg-hover)}
 /* Set in change(): out of the layout while it fades. */
 .swap > :global(.skeleton.leaving){position:absolute;inset:0 0 auto 0}
 .loaded{display:grid;grid-template-columns:minmax(0,1fr);min-width:0}
 p.note{color:var(--text-secondary);font-size:var(--text-footnote)} .group + .note{margin-top:var(--space-3)} .by-workflow{max-width:46rem}
 .sr-only{position:absolute;width:var(--space-px-2);height:var(--space-px-2);overflow:hidden;clip-path:inset(50%);white-space:nowrap}
 /* The first line's middle sits half a touch target down, so the count's tap area stays in its own row however the line wraps. */
 .line{min-height:var(--touch-target);padding-top:calc((var(--touch-target) - 1lh) / 2)}
 .mistakes :global(:where(button.link)){position:relative;font:inherit;color:var(--accent-text);text-decoration:underline;background:none;border:0;padding:0;text-align:start;cursor:pointer;overflow-wrap:anywhere}
 /* Every count, those the parts below draw too: the reset above would take a weight they set themselves. */
 .mistakes :global(button.count){font-weight:var(--fw-semibold)}
 @media (hover:hover){ .mistakes :global(button.count:hover),.mistakes :global(tr.group:hover button.count){background:color-mix(in srgb, var(--press-bg) 50%, transparent)} }
 .mistakes :global(button.count:active),.mistakes :global(tr.group:active button.count){background:var(--press-bg)}
 .mistakes :global(:where(button.link)::after){content:'';position:absolute;top:50%;left:50%;width:max(100%, var(--touch-target));height:var(--touch-target);transform:translate(-50%,-50%)}
 .mistakes :global(:where(button.link):focus-visible){outline:2px solid var(--accent);outline-offset:2px;border-radius:var(--radius-2xs)}
 .mistakes :global(button.all){display:inline-flex;align-items:center;gap:var(--space-2);min-height:var(--touch-target);font-size:var(--text-subhead)}
 h5{margin:0;color:var(--text-secondary);font-size:var(--text-footnote);font-weight:var(--fw-semibold)}
 .under{padding-inline-start:var(--space-4)} .problem{padding-bottom:var(--space-3)}
 ul{list-style:none;padding:0;display:grid;grid-template-columns:minmax(0,1fr)}
 @container corrected (max-width:30rem){ .under{padding-inline-start:var(--space-3)} }
</style>
