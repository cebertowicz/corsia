<script lang="ts">
 import { factsOf, num, placeOf, wentWrongText, type ListId, type Point } from './correctedPoints';
 import { dayName } from './workflowView';

 /** `opener`: this row's own name, by which a return finds it. `opening`: this row, or another, is being opened. */
 let { item, list, opener, opening, failed, onopen }: {
  item: Point; list: ListId; opener: string; opening: 'this' | 'another' | null; failed: string | null; onopen: (event: MouseEvent) => void;
 } = $props();
</script>

<li class="point" tabindex="-1">
 <p class="made">{dayName(item.made_at.slice(0, 10))} · {item.agent_name} · <button class="link press-tint" type="button" data-opener={opener} aria-disabled={opening !== null} onclick={onopen}>{placeOf(item)}</button>{#if item.point !== null && (item.points ?? 1) > 1}{' '}· point {num(item.point)}{/if}{#if opening === 'this'}<span role="status">{' '}· Opening…</span>{/if}</p>
 {#if failed}<p class="error-text" role="alert">{failed}</p>{/if}
 {#if item.private}<p class="muted">Open it to read it.</p>
 {:else if list === 'sorted'}
  <p class:muted={!item.went_wrong}>{wentWrongText(item)}</p>
  <dl>{#each factsOf(item) as fact (fact.label)}<div><dt>{fact.label}</dt><dd>{fact.value}</dd></div>{/each}</dl>
 {/if}
</li>

<style>
 /* The link's own look is the section's (MeasurementCorrectedMistakes), which draws its counts with it too. */
 p,dl,dd{margin:0;overflow-wrap:anywhere} p{color:var(--text-primary);font-size:var(--text-subhead)}
 .point{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-1);max-width:46rem} .point:focus{outline:none} .point:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 p.made{color:var(--text-secondary);font-size:var(--text-footnote)} p.muted{color:var(--text-secondary)} p.error-text{color:var(--red-text);font-size:var(--text-footnote)}
 /* Labels are one column and values the next, so a value that wraps hangs under itself. The label column holds the longest label, so values line up from row to row. */
 dl{display:grid;grid-template-columns:10em minmax(0,1fr);gap:var(--space-1) var(--space-3);font-size:var(--text-footnote)} dl > div{display:contents} dt{color:var(--text-secondary)} dd{color:var(--text-primary)}
</style>
