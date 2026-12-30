import type { About, Point } from '../../src/lib/components/correctedPoints';

// The made-up sample of the design's "ordinary size": 36 corrections since Monday, Nov 2. 31 were sorted into 42 points,
// 3 wait and 2 were set aside. Counts, groups and the trend are all worked out from these rows, so they cannot disagree.

export const WRITER = 'Correspondence agent';
export const AGENT = 'Research agent';
export const PLANNER = 'Scheduling agent';
export const BUYER = 'Purchasing agent';
export const STANDARD = { path: 'standards/client-letters.md', name: 'client-letters.md' };
export const SCHEDULING = { path: 'standards/visit-scheduling.md', name: 'visit-scheduling.md' };
export const PURCHASING = { path: 'standards/quote-comparison.md', name: 'quote-comparison.md' };
export const RESEARCH = { path: 'standards/research-reports.md', name: 'research-reports.md' };
const FILE_BY_AGENT = { [WRITER]: STANDARD, [PLANNER]: SCHEDULING, [BUYER]: PURCHASING, [AGENT]: RESEARCH };
const IDS: Record<string, string> = { [WRITER]: 'sample-agent-1', [AGENT]: 'sample-agent-2', [PLANNER]: 'sample-agent-3', [BUYER]: 'sample-agent-4' };
export const sampleAgentId = (name: string) => IDS[name];

/** A miss can predate cause recording. A detail can have a cause, but is excluded from cause groups. */
export type Item = Point & { doc?: 'letter' | 'quotes'; missed?: boolean; cause?: string };

export const at = (date: string) => `2026-${date}T17:20:00+00:00`;
export const task = (title: string | null, step: string | null = null, extra: Partial<About> = {}): About => ({ task_id: `task-${title}`, title, step_id: step ? `step-${step}` : null, step_title: step, ...extra });
export function made(id: string, date: string, agent: string, extra: Partial<Item> = {}): Item {
	return { subject_key: id, point: 1, made_at: at(date), agent_id: sampleAgentId(agent), agent_name: agent, private: false, went_wrong: null, about: null, instruction_file: null, outcome: null, missed: !!extra.cause, ...extra };
}
const hidden = (id: string, date: string, agent: string, point = 1): Item => ({ subject_key: id, point, made_at: at(date), agent_id: sampleAgentId(agent), agent_name: agent, private: true });

type Spec = [agent: string, cause: string | null, outcome: Point['outcome'], wrong: string | null, about: string | null];
const nf = 'not_followed', rg = 'rule_gap', pg = 'process_gap', nd = 'not_delivered', wr = 'wrong_rule';
const i = 'instruction', f = 'fixed';
/** The 33 public points after the first ones: 27 that missed, 6 small details or stated rules. */
const SPECS: Spec[] = [
	[WRITER, nf, i, 'I left the order number off the cover letter.', 'Supplier cover letter'],
	[WRITER, nf, f, 'I signed for the team when you had asked for your own name.', 'Thank-you note to the caterer'],
	[PLANNER, nf, i, 'I put two visits in the same hour.', 'Autumn visit schedule'],
	[PLANNER, nf, f, 'I moved the meeting without telling the second room holder.', 'Room bookings'],
	[BUYER, nf, i, 'I compared prices with and without tax side by side.', 'Paper supplier comparison'],
	[AGENT, nf, f, 'I quoted a figure without naming the report it came from.', 'Delivery times research'],
	[BUYER, nf, i, 'I left the delivery charge out of one of three quotes.', 'Quote comparison'],
	[WRITER, nf, f, 'I sent the draft as a list when you asked for a letter.', 'Building manager letter'],
	[AGENT, nf, 'watch', 'I summarized the whole filing when you asked for the changes only.', 'Annual filing'],
	[PLANNER, nf, i, 'I used the old opening hours in the rota.', 'Weekend rota'],
	[WRITER, nf, f, 'I kept the long closing paragraph you had asked me to cut.', 'Courier reminder'],
	[BUYER, rg, i, 'I counted a sample pack as part of the order.', 'Stationery order'],
	[AGENT, rg, f, 'I mixed figures from two different years in one table.', 'Membership figures note'],
	[PLANNER, rg, 'lesson', 'I booked the hall before the deposit terms were checked.', 'Spring event venue'],
	[WRITER, rg, i, 'I answered a complaint as if it were a question.', 'Reply to the florist'],
	[AGENT, rg, null, 'I treated a draft policy as the one in force.', 'Policy research note'],
	[BUYER, rg, 'watch', 'I assumed last year’s discount still applied.', 'Print shop order'],
	[PLANNER, rg, i, 'I planned deliveries on a public holiday.', 'Delivery calendar'],
	[AGENT, pg, i, 'I filed the form without checking the page count.', 'Annual filing'],
	[WRITER, pg, f, 'I posted the letter before the attachment was added.', 'Welcome letters'],
	[PLANNER, pg, 'workflow', 'I sent invites before the room was confirmed.', 'Volunteer evening'],
	[BUYER, pg, null, 'I ordered without comparing a second quote.', 'Toner order'],
	[AGENT, nd, 'lesson', 'I rounded the totals, against your rule for reports.', 'Spending summary'],
	[WRITER, nd, i, 'I used the formal greeting for a long-time client.', 'Renewal letters'],
	[BUYER, nd, 'dropped', 'I chose the cheapest quote over the usual supplier.', 'Cleaning supplies quote'],
	[AGENT, wr, f, 'I gave the old filing deadline from the guide.', 'Filing checklist'],
	[PLANNER, wr, 'workflow', 'I used a room that no longer exists from the room list.', 'Room bookings'],
	[WRITER, null, 'watch', 'I wrote the date with the day first.', 'Courier reminder'],
	[WRITER, null, i, null, 'Welcome letters'],
	[AGENT, null, i, null, 'Membership figures note'],
	[PLANNER, null, f, 'I wrote 14:00 where you write 2 pm.', 'Weekend rota'],
	[BUYER, null, null, null, 'Stationery order'],
	[AGENT, null, f, 'I renamed a setting in the booking script that you had asked me to keep.', 'Booking page script'],
];
/** One date for each further correction, newest first; with the first ones each week holds 7, 6, 6, 5, 4, 4 and 3. */
const DATES = ['12-04', '12-02', '11-28', '11-27', '11-25', '11-24', '11-23', '11-21', '11-20', '11-19', '11-18', '11-17', '11-16',
	'11-14', '11-13', '11-12', '11-11', '11-10', '11-09', '11-08', '11-07', '11-06', '11-05', '11-04', '11-03', '11-02'];

export function idealSorted(): Item[] {
	const first: Item[] = [
		made('letters', '12-18', WRITER, { doc: 'letter', point: 1, points: 2, cause: nf, went_wrong: 'I opened with the name on the account and not the one the supplier signs with.', about: [task('Q3 supplier letter'), task('Q3 reminder letter')], instruction_file: STANDARD, outcome: i }),
		made('letters', '12-18', WRITER, { doc: 'letter', point: 2, points: 2, cause: pg, went_wrong: 'I quoted the price from the first offer and not the revised one.', about: [task('Q3 reminder letter', 'Draft')], outcome: f }),
		made('sources', '12-13', AGENT, { cause: rg, went_wrong: 'I listed six sources without saying when each was published.', about: [task('Delivery times research')] }),
		hidden('clinic', '12-12', AGENT),
		made('copy-me', '12-10', WRITER, { doc: 'quotes', about: [task('Quote comparison')], instruction_file: PURCHASING, outcome: i }),
		made('early', '12-05', WRITER, { outcome: f }),
	];
	// Ten further corrections make two points each, so the 36 further points belong to 26 corrections.
	const slots = DATES.flatMap((date, index) => Array.from({ length: index < 10 ? 2 : 1 }, (_, point) => ({ date, key: `p-${index}`, point: point + 1, points: index < 10 ? 2 : 1 })));
	let spec = 0;
	const rest = slots.map((slot, index): Item => {
		const { date, key, point, points } = slot;
		if (index % 13 === 6) return { ...hidden(key, date, PLANNER, point), points };
		const [agent, cause, outcome, wrong, about] = SPECS[spec++];
		return made(key, date, agent, { point, points, cause: cause ?? undefined, outcome, went_wrong: wrong, about: about ? [task(about)] : null, instruction_file: outcome === i ? FILE_BY_AGENT[agent as keyof typeof FILE_BY_AGENT] : null });
	});
	return [...first, ...rest];
}
export const idealWaiting = (): Item[] => [
	made('w-greeting', '12-21', WRITER, { point: null }),
	made('w-dates', '12-19', AGENT, { point: null }),
	made('w-quotes', '12-11', WRITER, { point: null, doc: 'quotes' }),
];
export const idealAside = (): Item[] => [made('blue', '12-16', WRITER), made('green', '12-01', PLANNER)];
