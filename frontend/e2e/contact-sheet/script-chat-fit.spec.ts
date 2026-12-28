import { expect } from '@playwright/test';
import { test } from '../support/test';
import { seed } from './script-approval-drawer';

test.use({ seedPerTest: true });
test('copying a chat caption selects the visible sentence once', async ({ page, request }) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 393, height: 900 });
  const open = await seed(page, request);
  for (const state of ['one', 'long']) {
    const shown = await page.context().newPage();
    await shown.setViewportSize({ width: 393, height: 900 });
    await open(shown, state);
    const caption = shown.locator('.named-chat').first();
    const name = caption.locator('.chat-name');
    if (state === 'one') await expect(name).toHaveText('Set up in the chat “Release checks”');
    else await expect(name).toHaveText(/^Set up in the chat “Northwind(?: \S+)*…audit”$/);
    const visible = await name.textContent();
    const selected = await caption.evaluate(element => {
      const selection = window.getSelection()!;
      const range = document.createRange();
      range.selectNodeContents(element);
      selection.removeAllRanges();
      selection.addRange(range);
      return selection.toString();
    });
    expect(selected).toBe(visible);
    console.log(`${state} copied: ${JSON.stringify(selected)}`);
    await shown.close();
  }
});
test('long chat fits and refits; fallback names fit at phone width', async ({ page, request }) => {
  test.setTimeout(120000);
  await page.setViewportSize({ width: 393, height: 900 });
  const open = await seed(page, request);
  const shown = await page.context().newPage();
  await shown.setViewportSize({ width: 393, height: 900 });
  await open(shown, 'long');
  await page.close();
  const caption = shown.locator('.named-chat');
  const name = caption.locator('.chat-name');
  const full = await caption.getAttribute('title');
  expect(full).toBeTruthy();
  const sentence = (chat: string) => `Each time it runs, it acts as the agent in the chat “${chat}”, where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.`;
  // The sentence is written twice: whole for screen readers, and drawn with the chat's name shortened to fit.
  expect(await shown.locator('.explainer .sr-only').textContent()).toBe(sentence(full!));
  const drawn = await shown.locator('.explainer > span:not(.sr-only)').evaluate((el) => ({ text: el.textContent, chat: el.querySelector('.explainer-chat')!.textContent! }));
  expect(drawn.text).toBe(sentence(drawn.chat));
  // The action fits after the drawer is mounted and ResizeObserver delivers its first measurement.
  await expect(name).toHaveText(/^Set up in the chat “Northwind(?: \S+)*…audit”$/);
  expect(await caption.locator('.sr-only').textContent()).toBe(`Set up in the chat “${full}”`);
  console.log('393 chat line:', await caption.locator('span:not(.sr-only)').allTextContents());
  const narrow = await name.textContent();
  await shown.setViewportSize({ width: 1440, height: 900 });
  await expect.poll(async () => (await name.textContent())!.length).toBeGreaterThan(narrow!.length);
  await expect(name).toHaveText(/^Set up in the chat “Northwind(?: \S+)*…audit”$/);
  expect(await name.evaluate((el) => el.scrollWidth <= Math.ceil(el.getBoundingClientRect().width))).toBe(true);
  await shown.setViewportSize({ width: 380, height: 900 });
  await expect(name).toHaveText(/^Set up in the chat “Northwind(?: \S+)*…audit”$/);
  await expect.poll(() => name.evaluate((el) => el.scrollWidth <= Math.ceil(el.getBoundingClientRect().width))).toBe(true);
  for (const value of ['SupercalifragilisticexpialidociousSupercalifragilisticexpialidocious', 'Chat SupercalifragilisticexpialidociousSupercalifragilisticexpialidocious']) {
    const result = await shown.evaluate(async (value) => {
      const modulePath = '/src/lib/actions/middleEllipsis.ts';
      const { fitMiddleEllipsis } = await import(/* @vite-ignore */ modulePath);
      const source = document.querySelector('.chat-name') as HTMLElement;
      const parent = document.createElement('div');
      const node = document.createElement('span');
      parent.style.cssText = `width:${source.getBoundingClientRect().width}px;font:${getComputedStyle(source).font}`;
      node.style.cssText = 'display:block;overflow:hidden;white-space:pre';
      parent.append(node); document.body.append(parent);
      const action = fitMiddleEllipsis(node, { text: value, wholeWords: true });
      const result = { text: node.textContent!, width: node.getBoundingClientRect().width, scroll: node.scrollWidth };
      action.destroy?.(); parent.remove();
      return result;
    }, value);
    expect(result.text).not.toBe('…');
    expect(result.text).toContain('…');
    expect(result.scroll).toBeLessThanOrEqual(Math.ceil(result.width));
  }
});
