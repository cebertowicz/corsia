<script lang="ts">
 import { tick, untrack, type Snippet } from 'svelte';
 import { get } from 'svelte/store';
 import { emitProductEvent } from '$lib/product_events';
 import { prefersReducedMotion } from '$lib/stores/viewport';
 import { peerFade } from '$lib/popoverMotion';
 import MeasurementBarChart from './MeasurementBarChart.svelte';
 import { MIN_N } from './measurementSize';
 import type { CorrectedLists } from './correctedLists.svelte';
 import type { ShownTrend } from './correctedMistakesKept';
 import { periodKey } from './correctedOverview';
 import { easeHeight, inView } from './correctedMistakesRead';
 import { num } from './correctedPoints';
 import { bars, breaksOf, caption, disclosureText, figure, heading, keptLine, narrowPerOutcome, noChart, periodsName, tableRows, unitOf, type Grain } from './correctedTrend';
 import Spinner from './ui/Spinner.svelte';

 /** `shown`: the last periods read. `grain`: the page's. `failed`: the latest read did not answer and there is nothing to show. */
 let { shown, grain, failed, open = $bindable(), lists, under, unfold }: {
  shown: ShownTrend | null; grain: Grain; failed: Snippet | null; open: boolean; lists: CorrectedLists;
  under: Snippet<[string, string, number]>; unfold: (node: HTMLElement) => { duration?: number };
 } = $props();

 const drawn = $derived(shown?.grain ?? grain);
 const stand = $derived(shown ? noChart(shown.trend, drawn) : null);
 const rows = $derived(shown ? tableRows(shown.trend, drawn) : []);
 const points = $derived(shown ? bars(shown.trend) : []);

 let shell = $state<HTMLElement>();
 let space = $state<HTMLElement>();
 /** Which chart is drawn: another takes its place when Days or Weeks, or the selection, has been read. */
 const drawing = $derived(shown ? `${shown.key}:${shown.grain}` : null);
 let was: string | null = null;
 let wasFailed = false;
 /** The first read failed with this part in the window: it keeps its loading height until a chart is drawn, so nothing around it moves. */
 let kept = $state(false);
 const inWindow = () => { const box = shell?.closest<HTMLElement>('.measurement-scroller'); return !!box && inView(box)(shell!); };
 const holds = new WeakMap<HTMLElement, object>();
 $effect.pre(() => {
  const next = drawing;
  const failing = !next && !!failed;
  untrack(() => {
   // During recovery the period disclosure appears with the chart, so hold the entire trend. Out of sight there is nothing to ease.
   if (shell && wasFailed && next) { if (inWindow()) void hold(shell); }
   else if (space && was && next && next !== was) void hold(space);
   if (failing !== wasFailed) kept = failing && inWindow();
   was = next;
   wasFailed = failing;
  });
 });
 /** Hold the current size until the chart's width observer has had a frame to update its layout. */
 async function hold(node: HTMLElement) {
  if (get(prefersReducedMotion)) return;
  const mine = {};
  holds.set(node, mine);
  const from = node.offsetHeight;
  node.style.height = `${from}px`;
  node.style.overflow = 'clip';
  await tick();
  for (let frame = 0; frame < 2; frame++) await new Promise<void>((done) => requestAnimationFrame(() => done()));
  if (holds.get(node) !== mine) return;
  const to = (node.lastElementChild as HTMLElement | null)?.offsetHeight;
  node.style.height = node.style.overflow = '';
  easeHeight(node, from, to);
 }

 function togglePeriods() {
  open = !open;
  if (open) emitProductEvent('measurement', 'corrected_periods_opened');
 }
</script>

<div class="trend-shell" bind:this={shell}>
<div class="trend" class:holding={!shown && (!failed || kept)} class:by-day={grain === 'days'} data-testid="corrected-trend">
 <h4 data-hold tabindex="-1">{heading(shown?.trend ?? null, drawn).replace(/\b([A-Z][a-z]{2}) (\d)/g, '$1\u00a0$2')}</h4>
 <div class="space" bind:this={space}>
  {#if !shown && !failed}<div class="skeleton" role="status" aria-label="Loading corrections over time" out:peerFade></div>
  {:else if !shown}<div in:peerFade>{@render failed?.()}</div>
  {:else}
   {#key `${shown.key}:${shown.grain}`}
    <div class="view" in:peerFade out:peerFade>
     {#if stand}<p class="stand">{stand}</p>
     {:else if points.length}
      {@const said = figure(shown.trend, drawn)}
      <p class="figure">{#if said.rate}<strong>{said.rate}</strong>{' '}{/if}{said.text}</p>
      <MeasurementBarChart {points} unit={unitOf(drawn)} axisTitle="Corrections per accepted outcome" averageName="moving average" caption={caption(drawn)} minN={MIN_N} minNText={`fewer than ${MIN_N} outcomes`} ariaLabel={heading(shown.trend, drawn)} tickFormat={(value, decimals) => value.toFixed(decimals)} valueFormat={(value) => value.toFixed(2)} breaks={breaksOf(shown.trend, drawn)} />
     {/if}
    </div>
   {/key}
  {/if}
 </div>
 {#if shown && rows.length}
  <button class="link all press-tint" type="button" data-periods aria-expanded={open} onclick={togglePeriods}>{disclosureText(drawn, open)}</button>
  {#if open}
   <!-- A scrollable region needs focus for keyboard panning, as in MeasurementAgentsTable. -->
   <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
   <div class="table-wrap" role="region" aria-label={periodsName(drawn)} tabindex="0" transition:unfold>
    <table>
     <thead><tr><th scope="col">{drawn === 'days' ? 'Day' : 'Week'}</th><th scope="col" class="num">Corrections</th><th scope="col" class="num wide">Accepted outcomes</th><th scope="col" class="num">Per outcome</th></tr></thead>
     <tbody>
      {#each rows as row (row.start)}
       {@const key = periodKey(drawn, row.start)}
       <tr data-line={key} data-hold>
        <th scope="row"><div class="cell"><span>{#each row.label.split(' to ') as date, i}{#if i}{' to '}{/if}<span class="date">{date}</span>{/each}{#if row.few}<span class="few">{row.few}</span>{/if}</span></div></th>
        <td class="num"><div class="cell">{#if lists.busy[key] === 'opening' && !lists.failed[key]}<Spinner />{/if}{#if row.corrections}<button class="link count press-tint" type="button" data-opener={key} aria-label={`${row.label}, ${num(row.corrections)} ${row.corrections === 1 ? 'correction' : 'corrections'}`} aria-expanded={!!lists.open[key]} aria-controls={`corrected-${key}`} aria-busy={lists.busy[key] === 'opening'} onclick={() => lists.toggle(key)}>{num(row.corrections)}</button>{:else}0{/if}</div></td>
        <td class="num wide"><div class="cell">{num(row.outcomes)}</div></td>
        <td class="num"><div class="cell"><span class="wide">{row.perOutcome}</span><span class="narrow">{narrowPerOutcome(row)}</span></div></td>
       </tr>
       <tr class="holder"><td colspan="4">{#if row.note}<p class="note" data-since>{row.note}</p>{/if}{#if row.corrections}<div data-list={key} out:lists.closes|global>{@render under(key, row.label, row.rows)}</div>{/if}</td></tr>
      {/each}
     </tbody>
    </table>
    <p class="note kept">{keptLine(drawn)}</p>
   </div>
  {/if}
 {/if}
</div>
</div>

<style>
 .trend{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-2);min-width:0}
 h4,p{margin:0;overflow-wrap:anywhere} h4{color:var(--text-primary);font-size:var(--text-subhead);font-weight:var(--fw-semibold)}
 h4{justify-self:start} h4:focus{outline:none} h4:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 .space{display:grid;grid-template-columns:minmax(0,1fr);position:relative}
 /* The skeleton and what replaces it share one place while they cross. */
 .space > :global(*){grid-area:1 / 1}
 .view{align-self:start;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-2);align-content:start;min-width:0}
 /* While the first read is out: the height the chart draws at for the unit being read, so little below moves when it
  * arrives. Wide, days and weeks draw alike. A failure keeps it if this part was in the window, else takes its own height. */
 .holding{--chart-loading-block-size:402px;min-height:var(--chart-loading-block-size);grid-template-rows:auto 1fr}
 @container corrected (max-width:30rem){ .holding{--chart-loading-block-size:674px} .holding.by-day{--chart-loading-block-size:613px} }
 .skeleton{border-radius:var(--radius-xs);background:var(--bg-hover)}
 .note{color:var(--text-secondary);font-size:var(--text-footnote)}
 .figure,.stand{color:var(--text-primary);font-size:var(--text-subhead)}
 /* As the figures of the sections either side. */
 .figure strong{font-size:var(--text-title2);font-weight:var(--fw-bold)}
 @media (max-width:48rem){ .figure strong{font-size:var(--text-title3)} }
 .kept{padding-block-start:var(--space-2)}
 /* A group with nothing open under a period has no row for it, on screen or to a screen reader. */
 .holder:not(:has(.note, :global(.under > *))){display:none}
 button.all{justify-self:start}
 .table-wrap{overflow-x:auto;min-width:0;max-width:46rem}
 table{width:100%;border-collapse:collapse}
 th,td{padding:0;text-align:start;vertical-align:top}
 /* As the breakdown above: the figures sit on the first line of the period's label, which sets the row's height. */
 tr[data-line] > *{vertical-align:baseline} tr[data-line] > .num{position:relative}
 thead th{color:var(--text-tertiary);font-size:var(--text-footnote);font-weight:var(--fw-semibold);padding-inline-end:var(--space-2)}
 tbody th,tbody td{color:var(--text-primary);font-size:var(--text-subhead);font-weight:var(--fw-regular)}
 .num{text-align:end;font-variant-numeric:tabular-nums}
 thead .num{padding-inline-end:0;padding-inline-start:var(--space-2)}
 .cell{display:flex;align-items:center;min-height:var(--list-row-min-height);padding-block:var(--space-1)}
 .date{white-space:nowrap}
 .num .cell{justify-content:flex-end;gap:var(--space-2);padding-inline-start:var(--space-2)}
 tr[data-line] .num .cell{min-height:0}
 .count{min-width:var(--space-5)}
 .num .count{position:static;text-align:end}
 .num :global(button.link)::after{height:var(--list-row-min-height);top:0;left:auto;right:0;transform:none}
 .narrow,.few{display:none}
 @media (pointer:coarse){ .cell{min-height:var(--touch-target)} .num :global(button.link)::after{height:var(--touch-target)} }
 /* Three columns: accepted outcomes stands beside the rate. */
 @container corrected (max-width:30rem){ .wide{display:none} .narrow{display:inline} .few{display:block;white-space:nowrap;color:var(--text-secondary);font-size:var(--text-footnote)} }
</style>
