// Renders the share card's PNG from its SVG, after an edit to the SVG.
import { fileURLToPath } from 'node:url';
import { launch } from './page.mjs';

const card = new URL('../page/static/quickstop/social.svg', import.meta.url);
const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1200, height: 630 } });
await page.goto(card.href);
await page.screenshot({ path: fileURLToPath(card).replace(/svg$/, 'png') });
await browser.close();
