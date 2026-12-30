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

type Spec = [cause: string | null, outcome: Point['outcome'], wrong: string | null, about: string | null];
type Correction = [date: string, agent: keyof typeof FILE_BY_AGENT, ...points: [Spec] | [Spec, Spec] | [null] | [null, null]];
const nf = 'not_followed', rg = 'rule_gap', pg = 'process_gap', nd = 'not_delivered', wr = 'wrong_rule';
const i = 'instruction', f = 'fixed';
/** The remaining 26 corrections, newest first. Each has one agent and either public or Local only points. */
const CORRECTIONS: Correction[] = [
	['12-04', WRITER,
		[nf, i, 'I left the order number off the cover letter.', 'Supplier cover letter'],
		[nf, f, 'I signed for the team when you had asked for your own name.', 'Thank-you note to the caterer']],
	['12-02', PLANNER,
		[nf, i, 'I put two visits in the same hour.', 'Autumn visit schedule'],
		[nf, f, 'I moved the meeting without telling the second room holder.', 'Room bookings']],
	['11-28', BUYER,
		[nf, i, 'I compared prices with and without tax side by side.', 'Paper supplier comparison'],
		[nf, i, 'I left the delivery charge out of one of three quotes.', 'Quote comparison']],
	['11-27', AGENT,
		[nf, f, 'I quoted a figure without naming the report it came from.', 'Delivery times research'],
		[nf, 'watch', 'I summarized the whole filing when you asked for the changes only.', 'Annual filing']],
	['11-25', WRITER,
		[nf, f, 'I sent the draft as a list when you asked for a letter.', 'Building manager letter'],
		[null, i, null, 'Welcome letters']],
	['11-24', PLANNER,
		[nf, i, 'I used the old opening hours in the rota.', 'Weekend rota'],
		[rg, i, 'I planned deliveries on a public holiday.', 'Delivery calendar']],
	['11-23', BUYER,
		[rg, i, 'I counted a sample pack as part of the order.', 'Stationery order'],
		[rg, 'watch', 'I assumed last year’s discount still applied.', 'Print shop order']],
	['11-21', WRITER,
		[rg, i, 'I answered a complaint as if it were a question.', 'Reply to the florist'],
		[nf, f, 'I kept the long closing paragraph you had asked me to cut.', 'Courier reminder']],
	['11-20', AGENT,
		[rg, null, 'I treated a draft policy as the one in force.', 'Policy research note'],
		[rg, f, 'I mixed figures from two different years in one table.', 'Membership figures note']],
	['11-19', PLANNER, null, null],
	['11-18', AGENT, [pg, i, 'I filed the form without checking the page count.', 'Annual filing']],
	['11-17', WRITER, [pg, f, 'I posted the letter before the attachment was added.', 'Welcome letters']],
	['11-16', PLANNER, [pg, 'workflow', 'I sent invites before the room was confirmed.', 'Volunteer evening']],
	['11-14', BUYER, [pg, null, 'I ordered without comparing a second quote.', 'Toner order']],
	['11-13', AGENT, [nd, 'lesson', 'I rounded the totals, against your rule for reports.', 'Spending summary']],
	['11-12', WRITER, [nd, i, 'I used the formal greeting for a long-time client.', 'Renewal letters']],
	['11-11', BUYER, [nd, 'dropped', 'I chose the cheapest quote over the usual supplier.', 'Cleaning supplies quote']],
	['11-10', AGENT, [wr, f, 'I gave the old filing deadline from the guide.', 'Filing checklist']],
	['11-09', PLANNER, [wr, 'workflow', 'I used a room that no longer exists from the room list.', 'Room bookings']],
	['11-08', WRITER, [null, 'watch', 'I wrote the date with the day first.', 'Courier reminder']],
	['11-07', PLANNER, [rg, 'lesson', 'I booked the hall before the deposit terms were checked.', 'Spring event venue']],
	['11-06', AGENT, [null, i, null, 'Membership figures note']],
	['11-05', PLANNER, null],
	['11-04', PLANNER, [null, f, 'I wrote 14:00 where you write 2 pm.', 'Weekend rota']],
	['11-03', BUYER, [null, null, null, 'Stationery order']],
	['11-02', AGENT, [null, f, 'I renamed a setting in the booking script that you had asked me to keep.', 'Booking page script']],
];

export function idealSorted(): Item[] {
	const first: Item[] = [
		made('letters', '12-18', WRITER, { doc: 'letter', point: 1, points: 2, cause: nf, went_wrong: 'I opened with the name on the account and not the one the supplier signs with.', about: [task('Q3 supplier letter'), task('Q3 reminder letter')], instruction_file: STANDARD, outcome: i }),
		made('letters', '12-18', WRITER, { doc: 'letter', point: 2, points: 2, cause: pg, went_wrong: 'I quoted the price from the first offer and not the revised one.', about: [task('Q3 reminder letter', 'Draft')], outcome: f }),
		made('sources', '12-13', AGENT, { cause: rg, went_wrong: 'I listed six sources without saying when each was published.', about: [task('Delivery times research')] }),
		hidden('clinic', '12-12', AGENT),
		made('copy-me', '12-10', WRITER, { doc: 'quotes', about: [task('Quote comparison')], instruction_file: PURCHASING, outcome: i }),
		made('early', '12-05', WRITER, { outcome: f }),
	];
	const rest = CORRECTIONS.flatMap(([date, agent, ...specs], index) => {
		const key = `p-${index}`;
		const points = specs.length;
		return specs.map((spec, index): Item => {
			const point = index + 1;
			if (spec === null) return { ...hidden(key, date, agent, point), points };
			const [cause, outcome, wrong, about] = spec;
			return made(key, date, agent, { point, points, cause: cause ?? undefined, outcome, went_wrong: wrong, about: about ? [task(about)] : null, instruction_file: outcome === i ? FILE_BY_AGENT[agent] : null });
		});
	});
	return [...first, ...rest];
}
export const idealWaiting = (): Item[] => [
	made('w-greeting', '12-21', WRITER, { point: null }),
	made('w-dates', '12-19', AGENT, { point: null }),
	made('w-quotes', '12-11', WRITER, { point: null, doc: 'quotes' }),
];
export const idealAside = (): Item[] => [made('blue', '12-16', WRITER), made('green', '12-01', PLANNER)];
