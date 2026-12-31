// Opens the page for the checks: a built folder, served here, or an address.
import { createServer } from 'node:http';
import { existsSync, readFileSync } from 'node:fs';
import { extname, join, normalize } from 'node:path';
import { chromium } from 'playwright';

const types = {
  '.html': 'text/html', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png',
  '.woff2': 'font/woff2', '.txt': 'text/plain', '.xml': 'application/xml',
};

/** The page's address with a final slash, and how to stop serving it. */
export async function open(where) {
  if (/^https?:\/\//.test(where)) return { base: where.replace(/\/*$/, '/'), close() {} };
  if (!existsSync(join(where, 'index.html'))) throw new Error(`${where} isn't a built page or an address`);
  const server = createServer((request, response) => {
    const path = normalize(new URL(request.url, 'http://x').pathname);
    let file = join(where, path === '/' ? 'index.html' : path);
    const found = existsSync(file) && extname(file) in types;
    if (!found) file = join(where, '404.html');
    response.writeHead(found ? 200 : 404, { 'Content-Type': types[extname(file)] });
    response.end(readFileSync(file));
  });
  await new Promise((ready) => server.listen(0, '127.0.0.1', ready));
  return { base: `http://127.0.0.1:${server.address().port}/`, close: () => server.close() };
}

// CHROMIUM names another browser than the one Playwright installs.
export const launch = () => chromium.launch({ executablePath: process.env.CHROMIUM || undefined });
