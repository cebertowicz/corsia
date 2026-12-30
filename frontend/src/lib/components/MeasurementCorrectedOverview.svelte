<script lang="ts">
 import { tick, untrack, type Snippet } from 'svelte';
 import { clipFade } from '$lib/actions/clipFade';
 import { peerFade } from '$lib/popoverMotion';
 import { dayLabel } from '$lib/time';
 import { emitProductEvent } from '$lib/product_events';
 import type { CorrectedLists } from './correctedLists.svelte';
 import { agentRows, BREAKDOWNS, causeSections, current, endedSections, foldsAgents, noCauseText, noteText, offered, recentText, shownAgents, type Breakdown, type Groups, type Row, type Section } from './correctedOverview';
 import { easeHeight } from './correctedMistakesRead';
 import { num } from './correctedPoints';
 import Spinner from './ui/Spinner.svelte';

 /** `grain`: the one the groups were read with. `under`: the group's rows, drawn as the counts draw theirs. */
 let { groups, since, agent, grain, chosen = $bindable(), lists, under, onseen }: {
  groups: Groups; since: string; agent: string | null; grain: 'days' | 'weeks'; chosen: Breakdown; lists: CorrectedLists;
  under: Snippet<[string, string, number]>; onseen: () => void;
 } = $props();

 let views = $state<HTMLElement>();
 /** Set while "Show all" or "Show fewer" moves agents' rows in or out. */
 let moving = false;
 const view = $derived(current(chosen, agent, groups));
 const options = $derived(offered(agent, groups));
 const noCause = $derived(noCauseText(groups));
 const agents = $derived(agentRows(groups));
 const sections = (of: Breakdown): Section[] => of === 'cause' ? causeSections(groups) : of === 'ended' ? endedSections(groups)
  : [{ head: null, rows: shownAgents(agents, !!lists.full.agents) }];
 const fold = (node: HTMLElement) => moving ? clipFade(node) : lists.closes(node);
 /** A part's causes add up to it, so it has no bar beside theirs. */
 const barred = (key: string) => key !== 'cause/miss';
 /** The largest row with a bar in a breakdown, whose bar is full length and which the others are measured against. */
 const largest = (of: Section[]) => Math.max(...of.flatMap((section) => [...(section.head ? [section.head] : []), ...section.rows]).filter((row) => barred(row.key)).map((row) => row.count));

 // The words on each row's recent points can come or go with Days and Weeks, which on a phone changes every row's height.
 $effect.pre(() => {
  grain;
  const from = untrack(() => views?.offsetHeight);
  void tick().then(() => easeHeight(views, from, (views?.lastElementChild as HTMLElement | null)?.offsetHeight));
 });

 /** The tables crossfade and the space they take eases from one height to the other. */
 async function choose(next: Breakdown) {
  if (next === view) return;
  emitProductEvent('measurement', 'corrected_grouped', { breakdown: next });
  if (!views) { chosen = next; return; }
  const from = views.offsetHeight;
  chosen = next;
  await tick();
  easeHeight(views, from, (views.lastElementChild as HTMLElement | null)?.offsetHeight);
 }

 function watchHeading(node: HTMLElement) {
  if (typeof IntersectionObserver === 'undefined') return;
  const observer = new IntersectionObserver((entries) => {
   if (!entries.some((entry) => entry.isIntersecting)) return;
   observer.disconnect();
   onseen();
  });
  observer.observe(node);
  return { destroy: () => observer.disconnect() };
 }

 async function showAgents(all: boolean) {
  moving = true;
  lists.full.agents = all;
  await tick();
  moving = false;
 }

 /** The whole row opens its group; the count keeps the keyboard's focus and the spoken name. */
 function pressRow(event: MouseEvent, key: string) {
  if ((event.target as Element).closest('button')) return;
  (event.currentTarget as HTMLElement).querySelector('button')?.focus({ preventScroll: true });
  lists.toggle(key);
 }

 /** As "Sort models" does: an arrow chooses the next or the previous option, round the ends, and takes the focus there. */
 function arrows(event: KeyboardEvent) {
  const step = ['ArrowRight', 'ArrowDown'].includes(event.key) ? 1 : ['ArrowLeft', 'ArrowUp'].includes(event.key) ? -1 : 0;
  if (!step) return;
  event.preventDefault();
  const next = options[(options.findIndex((option) => option.id === view) + step + options.length) % options.length].id;
  const group = (event.currentTarget as HTMLElement).parentElement;
  void choose(next);
  group?.querySelector<HTMLButtonElement>(`[data-option="${next}"]`)?.focus();
 }
</script>

{#snippet group(row: Row, level: 'part' | 'cause' | 'plain', scope: 'row' | 'rowgroup', most: number)}
 <!-- The count is the row's button, for the keyboard and by name; the rest of the row only takes a press for it. -->
 <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
 <tr class={`group ${level}`} data-line={row.key} data-hold onclick={(event) => pressRow(event, row.key)}>
  <th {scope}><div class="cell" transition:fold|global><span>{row.label}{#if row.recent !== undefined}{' '}<span class="recent">{recentText(row.recent, grain)}</span>{/if}</span>{#if barred(row.key)}<span class="bar" aria-hidden="true"><i style:width={`${row.count / most * 100}%`}></i></span>{/if}</div></th>
  <td class="num"><div class="cell" transition:fold|global>{#if lists.busy[row.key] === 'opening' && !lists.failed[row.key]}<Spinner />{/if}<button class="link count press-tint" type="button" data-opener={row.key} aria-label={row.spoken} aria-expanded={!!lists.open[row.key]} aria-controls={`corrected-${row.key}`} aria-busy={lists.busy[row.key] === 'opening'} onclick={() => lists.toggle(row.key)}>{num(row.count)}</button></div></td>
 </tr>
 <tr class="holder"><td colspan="2"><div data-list={row.key} out:lists.closes|global>{@render under(row.key, row.spoken, row.count)}</div></td></tr>
{/snippet}

<div class="overview" data-testid="corrected-overview">
 <div class="head">
  <h4 id="corrected-points" data-hold use:watchHeading>Points sorted since {dayLabel(since)}</h4>
  <div class="segmented" role="radiogroup" aria-label="Group points by">
   {#each options as option (option.id)}<button type="button" class="segment" class:active={view === option.id} role="radio" data-option={option.id} aria-checked={view === option.id} tabindex={view === option.id ? 0 : -1} onkeydown={arrows} onclick={() => void choose(option.id)}>{option.option}</button>{/each}
  </div>
 </div>
 <div class="views" bind:this={views}>
  {#key view}
   {@const parts = sections(view)}
   {@const most = largest(parts)}
   <div class="view" in:peerFade out:peerFade>
    {#if view === 'cause' && noCause}<p class="note">{noCause}</p>{/if}
    <table aria-labelledby="corrected-points">
     <thead><tr><th scope="col">{BREAKDOWNS.find((item) => item.id === view)?.column}</th><th scope="col" class="num">Points</th></tr></thead>
     {#each parts as section, index (section.head?.key ?? index)}
      <tbody>
       {#if section.head}{@render group(section.head, 'part', 'rowgroup', most)}{/if}
       {#each section.rows as row (row.key)}{@render group(row, section.head ? 'cause' : 'plain', 'row', most)}{/each}
      </tbody>
     {/each}
    </table>
    {#if view === 'agent' && foldsAgents(agents)}<button class="link all press-tint" type="button" onclick={() => void showAgents(!lists.full.agents)}>{lists.full.agents ? 'Show fewer' : `Show all ${num(agents.length)}`}</button>{/if}
    {#if noteText(view, groups)}<p class="note">{noteText(view, groups)}</p>{/if}
   </div>
  {/key}
 </div>
</div>

<style>
 /* As wide as a row of the list, so a label and its count stay close. */
 .overview{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-3);max-width:46rem;min-width:0}
 h4,p{margin:0;overflow-wrap:anywhere} h4{color:var(--text-primary);font-size:var(--text-subhead);font-weight:var(--fw-semibold)}
 .head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--space-2)}
 .segmented .segment{position:relative}
 /* The tables lie over each other while one gives way to the next. */
 .views{display:grid;grid-template-columns:minmax(0,1fr);overflow:clip;overflow-clip-margin:var(--space-1)}
 /* Each keeps its own height while they overlap, which is what the ease is measured from. */
 .view{grid-area:1 / 1;align-self:start;display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-2);align-content:start;min-width:0}
 table{width:100%;border-collapse:collapse;table-layout:auto}
 th,td{padding:0;text-align:start;vertical-align:top}
 .group > th,.group > td{vertical-align:baseline}
 thead th{color:var(--text-tertiary);font-size:var(--text-footnote);font-weight:var(--fw-semibold)}
 /* A count is set at its row's own size, so each row reads as one line. */
 tbody td{font-size:var(--text-subhead)}
 tbody th{color:var(--text-primary);font-size:var(--text-subhead);font-weight:var(--fw-regular);overflow-wrap:anywhere}
 .part th{font-weight:var(--fw-semibold)} .cause th{padding-inline-start:var(--space-4)}
 .num{text-align:end;white-space:nowrap;width:var(--space-8);font-variant-numeric:tabular-nums}
 .cell{display:flex;align-items:center;min-height:var(--list-row-min-height);padding-block:var(--space-1)}
 /* The label cell sets the row's height. A first-line count adds no extra descent. */
 .group .num{position:relative}
 .num .cell{justify-content:flex-end;gap:var(--space-2);min-height:0}
 .count{min-width:var(--space-5)}
 /* The list's links start their text; a count ends it, so the digits add up down the column. */
 .num .count{position:static;text-align:end}
 /* Anchor the hit area to the cell so a count on a wrapped label's first line cannot reach into the row above. */
 .num :global(button.link)::after{height:var(--list-row-min-height);top:0;left:auto;right:0;transform:none}
 .note{color:var(--text-secondary);font-size:var(--text-footnote)}
 .group{cursor:pointer}
 /* A group with nothing open under it has no row for it, on screen or to a screen reader. */
 .holder:not(:has(:global(.under > *))){display:none}
 /* The bars share one track at the end of the label's column, so their lengths can be compared. */
 th .cell{display:grid;grid-template-columns:minmax(0,1fr) 12rem;align-content:center;column-gap:var(--space-3);padding-inline-end:var(--space-3)}
 .recent{color:var(--text-secondary);font-weight:var(--fw-regular);white-space:nowrap}
 .bar{display:flex;height:var(--space-2)} .bar i{background:var(--mm-bar,var(--text-tertiary));border-radius:var(--radius-2xs)}
 button.all{justify-self:start}
 @media (pointer:coarse){ .cell{min-height:var(--touch-target)} .num :global(button.link)::after{height:var(--touch-target)} }
 /* On phones, as "Sort models", and on any touch screen: the options' touch area reaches past what is drawn. */
 @media (max-width:48rem),(pointer:coarse){ .segment::after{content:'';position:absolute;inset-inline:0;top:50%;height:var(--touch-target);transform:translateY(-50%)} }
 @container corrected (max-width:30rem){
  .segmented{display:flex;width:100%} .segment{flex:1}
  .cause th{padding-inline-start:var(--space-3)}
  th .cell{grid-template-columns:minmax(0,1fr)} .recent{display:block}
  /* Under its label a bar is a line the row's width, which reads as a divider, not a quantity. */
  .bar{display:none}
 }
</style>
