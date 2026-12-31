// Checks the page in Chromium. Usage:
//   node checks.mjs FOLDER_OR_ADDRESS [SCREENSHOT_FOLDER]
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { launch, open } from './page.mjs';

const [where, shots] = process.argv.slice(2);
if (!where) throw new Error('name a built folder or an address');
if (shots) mkdirSync(shots, { recursive: true });
const { base, close } = await open(where);
const settled = (page) => page.evaluate(() => document.fonts.ready.then(() => {}));
const overflows = (page) => page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
const sizes = [[320, 800], [390, 844], [600, 900], [768, 1024], [1440, 1000]];
// The stamp must fit its card's art at each width, in its own font and in the widest
// fallback, Arial, for machines without Impact or Arial Narrow. 600 and 601 are either
// side of the one-column layout; cards are narrowest at 601.
const stampWidths = [390, 600, 601, 901, 1200, 1440];

async function withBrowser(run) {
  // Its own browser each time: pages of one browser share a clipboard.
  const browser = await launch();
  try {
    await run(browser);
  } finally {
    await browser.close();
  }
}

const atWidth = ([width, height]) => withBrowser(async (browser) => {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce', permissions: ['clipboard-read', 'clipboard-write'] });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
  page.on('response', (response) => response.status() >= 400 && errors.push(`${response.status()} ${response.url()}`));
  await page.goto(base);
  await settled(page);
  assert.equal(await overflows(page), false, 'sideways scrolling');
  if (shots) await page.screenshot({ path: join(shots, `${width}.png`), fullPage: true });

  // Keyboard: the skip link first, then a visible focus outline.
  await page.keyboard.press('Tab');
  assert.ok(await page.locator('.skip').evaluate((e) => e === document.activeElement && e.getBoundingClientRect().top >= 0), 'the skip link comes first and shows');
  await page.keyboard.press('Enter');
  assert.equal(new URL(page.url()).hash, '#main');
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle), 'solid', 'focus outline');

  // Anchors: an address with a receipt's id opens it, and so do the card's link and the keyboard.
  const receipts = await page.locator('.receipt').evaluateAll((all) => all.map((e) => e.id));
  assert.ok(receipts.length > 0);
  const isOpen = (on, id) => on.locator(`#${id}`).evaluate((e) => e.open);
  assert.deepEqual(await Promise.all(receipts.map((id) => isOpen(page, id))), receipts.map((_, i) => i === 0), 'only the first receipt starts open');
  for (const id of receipts) {
    const fresh = await context.newPage();
    await fresh.goto(`${base}#${id}`);
    await settled(fresh);
    assert.ok(await isOpen(fresh, id), `#${id} opens its receipt`);
    assert.ok(await fresh.locator(`#${id}`).evaluate((e) => { const { top } = e.getBoundingClientRect(); return top >= 0 && top < innerHeight; }), `#${id} is on screen`);
    await fresh.close();
    await page.locator(`#${id}`).evaluate((e) => { e.open = false; });
    // The page also opens the receipt on hashchange, which must be over before Enter closes it.
    await page.evaluate(() => { window.moved = new Promise((done) => addEventListener('hashchange', done, { once: true })); });
    await page.locator(`.products a[href="#${id}"]`).first().click();
    await page.evaluate(() => window.moved.then(() => {}));
    assert.ok(await isOpen(page, id), `the card's link opens #${id}`);
    await page.locator(`#${id} summary`).focus();
    await page.keyboard.press('Enter');
    assert.equal(await isOpen(page, id), false, 'Enter closes a receipt');
    await page.keyboard.press('Enter');
    assert.ok(await isOpen(page, id), 'Enter opens a receipt');
  }

  // Copy buttons, then a browser that refuses the clipboard.
  await page.bringToFront();
  const buttons = await page.locator('[data-copy]').all();
  assert.ok(buttons.length >= receipts.length);
  for (const button of buttons) {
    const code = await button.getAttribute('data-copy');
    await button.click();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), await page.locator(`#${code}`).textContent(), `copied ${code}`);
    assert.match(await button.locator('+ [role="status"]').textContent(), code === 'style-command' ? /^Copied.*Claude Code\.$/ : /^Copied.*terminal\.$/);
  }
  await page.evaluate(() => Object.defineProperty(navigator.clipboard, 'writeText', { value: async () => { throw new Error('refused'); } }));
  await buttons[0].click();
  await page.waitForFunction(() => /Automatic copy is unavailable/.test(document.querySelector('.copy-feedback').textContent));
  assert.equal(await page.evaluate(() => String(getSelection())), await page.locator(`#${await buttons[0].getAttribute('data-copy')}`).textContent(), 'a refused copy selects the text');
  assert.deepEqual(errors, []);

  const lost = await context.newPage();
  assert.equal((await lost.goto(`${base}some/deep/path`)).status(), 404);
  await settled(lost);
  assert.equal(await lost.locator('h1').innerText(), '404');
  assert.equal(await overflows(lost), false);
  if (shots) await lost.screenshot({ path: join(shots, `${width}-404.png`) });
  await lost.getByRole('link', { name: 'Go to Quickstop' }).click();
  assert.equal(lost.url(), base);
});

const withoutScript = () => withBrowser(async (browser) => {
  const page = await (await browser.newContext({ javaScriptEnabled: false, viewport: { width: 320, height: 800 } })).newPage();
  await page.goto(base);
  assert.equal(await page.locator('[data-copy]:visible').count(), 0, 'copy buttons without JavaScript');
  for (const receipt of await page.locator('.receipt').all()) {
    if (!(await receipt.evaluate((e) => e.open))) await receipt.locator('summary').click();
    assert.ok(await receipt.locator('pre').first().isVisible(), 'a receipt opens without JavaScript');
  }
  assert.equal(await overflows(page), false);
});

const largeText = () => withBrowser(async (browser) => {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  await page.goto(base);
  // The page sets its sizes in pixels, so double each one, as a browser's text-only zoom does.
  await page.evaluate(() => {
    const all = [...document.querySelectorAll('body, body *')].map((e) => [e, parseFloat(getComputedStyle(e).fontSize)]);
    for (const [e, size] of all) e.style.fontSize = `${size * 2}px`;
  });
  assert.equal(await overflows(page), false, '200% text');
});

const stamps = (width) => withBrowser(async (browser) => {
  for (const font of [undefined, 'Arial']) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    await page.goto(base);
    if (font) await page.addStyleTag({ content: `.stamp { font-family: ${font} !important; }` });
    await settled(page);
    const label = `${width}px, ${font ?? 'page fonts'}`;
    for (const card of await page.locator('.product-retired').all()) {
      const found = await card.evaluate((card) => {
        const stamp = card.querySelector('.stamp');
        stamp.scrollIntoView({ block: 'center', behavior: 'instant' });
        const box = stamp.getBoundingClientRect(), art = card.querySelector('.product-art').getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(stamp);
        const { fontSize, fontFamily, pointerEvents } = getComputedStyle(stamp);
        const under = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        return {
          text: stamp.textContent.trim(),
          onArt: box.left >= art.left && box.right <= art.right && box.top >= art.top && box.bottom <= art.bottom,
          centred: Math.abs(box.top + box.height / 2 - art.top - art.height / 2) <= 1 && Math.abs(box.left + box.width / 2 - art.left - art.width / 2) <= 1,
          lines: new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size,
          letsClicksThrough: pointerEvents === 'none' && card.contains(under) && !stamp.contains(under),
          fontSize, fontFamily,
        };
      });
      assert.deepEqual([found.text, found.onArt, found.centred, found.lines, found.letsClicksThrough], ['OUT OF STOCK', true, true, 1, true], `the stamp at ${label}`);
      if (font) assert.equal(found.fontFamily, font);
      else if (width === 1440) assert.equal(found.fontSize, '66px', 'the stamp stays large');
    }
    await page.close();
  }
});

try {
  await Promise.all(sizes.map(atWidth));
  await Promise.all([withoutScript(), largeText(), ...stampWidths.map(stamps)]);
  console.log(`The page passed at ${sizes.map(([width]) => width).join(', ')} px, without JavaScript, at 200% text, and its stamps at ${stampWidths.join(', ')} px.`);
} finally {
  close();
}
