import { expect, type Page, type APIRequestContext } from '@playwright/test';
import { loginByUrl, openSettings } from '../support/corsia';
import { setDebugVersionOverlay } from '../support/heldComments';
import { mockServers, REFUSED_KEY } from '../support/omlxKeyJourneyFixtures';

// Settings > Providers with oMLX servers on other computers, and the gear's Advanced tab where their API key is changed.
// Every state lists the same six servers (two needing a key, one of them with a long name and host; one refused; one
// unreachable; one online; CORSIA's own oMLX); a state picks which row is in view or which gear is open. The servers are
// route mocks (`support/omlxKeyJourneyFixtures.ts`), so no oMLX is contacted and nothing is stored.
interface State {
  target: string;
  /** Open the gear on its Advanced tab. */
  gear?: boolean;
  typed?: string;
  /** Press Save. With `pending`, the answer never arrives. */
  save?: 'pending' | 'answer';
  /** Press Delete key; with `confirm`, also confirm it. */
  deleteKey?: 'ask' | 'confirm';
}
const GOOD_KEY = 'omlx-key-example-1234';
const STATES: Record<string, State> = {
  'row-needs-key': { target: 'ns-needs' },
  'row-key-refused': { target: 'ns-refused' },
  'row-unreachable': { target: 'ns-offline' },
  'row-online': { target: 'ns-online' },
  'gear-no-key': { target: 'ns-needs-short', gear: true },
  'gear-long-name': { target: 'ns-needs', gear: true },
  'gear-key-saved': { target: 'ns-refused', gear: true },
  'gear-key-typed': { target: 'ns-needs-short', gear: true, typed: GOOD_KEY },
  // Save pressed and its answer not yet back: Save shows it is working.
  'gear-saving': { target: 'ns-needs-short', gear: true, typed: GOOD_KEY, save: 'pending' },
  'gear-key-refused': { target: 'ns-needs-short', gear: true, typed: REFUSED_KEY, save: 'answer' },
  // The key was accepted: the gear has closed, and the row is what answers.
  'gear-saved': { target: 'ns-needs-short', gear: true, typed: GOOD_KEY, save: 'answer' },
  'gear-delete-confirm': { target: 'ns-refused', gear: true, deleteKey: 'ask' },
  // The key was deleted: the gear has closed, and the row says the server needs one.
  'gear-removed': { target: 'ns-refused', gear: true, deleteKey: 'confirm' },
  'gear-own-omlx': { target: 'ns-own', gear: true },
};

// All 14 states at every width take longer than the sheet's 30-minute limit, so OMLX_KEY_STATES=name,name captures just those.
const only = (process.env.OMLX_KEY_STATES ?? '').split(',').filter(Boolean);
export const states = Object.keys(STATES).filter((state) => !only.length || only.includes(state));
// The first match in document order: a server row, or (once a dialog is open and the rows are unmarked) the gear's body.
export const scrollAnchor = '[data-server-card], .modal-layer .body';

export async function seed(page: Page, api: APIRequestContext) {
  await setDebugVersionOverlay(api, false);
  async function open(target: Page, state: string = states[0]) {
    const { target: id, gear, typed, save, deleteKey } = STATES[state];
    await mockServers(target, { putDelayMs: save === 'pending' ? Infinity : 0 });
    await loginByUrl(target, { waitForComposer: false });
    await openSettings(target);
    await target.getByRole('button', { name: 'Providers' }).click();
    const card = target.locator(`[data-server-card="${id}"]`);
    await expect(card).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    if (!gear) return;
    await card.getByRole('button', { name: 'Settings' }).click();
    await target.getByRole('button', { name: 'Advanced' }).click();
    if (typed) await target.locator('#omlx-server-key').fill(typed);
    if (save) await target.getByRole('button', { name: 'Save', exact: true }).click();
    if (deleteKey) {
      await target.getByRole('button', { name: 'Delete key' }).click();
      if (deleteKey === 'confirm') await target.getByRole('alertdialog').getByRole('button', { name: 'Delete key' }).click();
    }
    const accepted = save === 'answer' && typed === GOOD_KEY;
    if (accepted || deleteKey === 'confirm') {
      // The gear closes on success; the row behind it shows the result.
      await expect(target.locator('.modal-layer')).toHaveCount(0);
      await card.scrollIntoViewIfNeeded();
      return;
    }
    if (save === 'answer') await expect(target.locator('.err.error-text')).toBeVisible();
    // With a dialog open the screen is its body; unmark the rows behind it so the scroll anchor finds the dialog.
    await target.evaluate(() => document.querySelectorAll('[data-server-card]').forEach((el) => el.removeAttribute('data-server-card')));
  }
  await open(page);
  return open;
}
