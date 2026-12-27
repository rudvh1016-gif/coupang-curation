// Cloudflare Pages assigns each preview a unique subdomain. Always share the production URL.
import {readFile, writeFile, copyFile, mkdir, cp} from 'node:fs/promises';

if (process.env.CF_PAGES && !process.env.CF_PAGES_URL) {
  throw new Error('Cloudflare Pages did not provide a deployment URL');
}
const deployment = new URL(process.env.CF_PAGES_URL || 'http://localhost:8080/');
if (deployment.hostname.endsWith('.pages.dev')) {
  deployment.hostname = deployment.hostname.split('.').slice(-3).join('.');
}
const home = deployment.origin + '/';
const source = await readFile('index.html', 'utf8');
// Refuse to publish a stale badge, a duplicate product or a changed wordmark.
for (const marker of ['<button id="home" aria-label="개오 상품 추천 홈">GAEO</button>',
  '<div class="signature">GAEO</div>']) {
  if (!source.includes(marker)) throw new Error('Unexpected GAEO wordmark');
}
const anchorCount = (source.match(/<a\b[^>]*\bhref="/g) || []).length;
if (anchorCount > 100) throw new Error('Too many static links');
const ids = new Set();
for (const [, id, attrs] of source.matchAll(/<article id="p(\d+)" class="card"([^>]+)>/g)) {
  const field = key => attrs.match(new RegExp(' data-' + key + '="([^"]*)"'))?.[1];
  if (ids.has(id) || field('pid') !== id) throw new Error('Invalid or repeated product ID');
  ids.add(id);
  const price = Number(field('price'));
  if (!Number.isSafeInteger(price) || price <= 0) throw new Error('Invalid price');
  if ((field('gold') === '1') !== (Number(field('position')) > 0)) {
    throw new Error('Goldbox membership missing its source position');
  }
  if (field('best') && (!/^(?:[1-9]|10)$/.test(field('best')) || !/^\d+$/.test(field('feed') || ''))) {
    throw new Error('Invalid bestseller evidence');
  }
}
const graph = JSON.parse(source.match(/<script type="application\/ld\+json">([\s\S]+?)<\/script>/)[1]);
const list = graph['@graph'].find(node => node['@type'] === 'ItemList');
if (list.numberOfItems !== ids.size || list.itemListElement.length !== ids.size ||
    [...ids].some((id, index) => list.itemListElement[index].url !== './#p' + id)) {
  throw new Error('Catalog does not match its structured data');
}
const end = source.indexOf('</head>');
if (end < 0 || !source.includes('<link rel="canonical" href="./">')) {
  throw new Error('Expected a relative canonical URL in the page head');
}
// Resolve only relative metadata, never rewrite product or review links.
const head = source.slice(0, end).replaceAll('"./', '"' + home);
const html = head + source.slice(end);
const sitemap = [
  '<?xml version="1.0" encoding="UTF-8"?>',
  '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
  '  <url><loc>' + home + '</loc></url>',
  '</urlset>', ''
].join('\n');
await mkdir('dist', {recursive:true});
await Promise.all([
  writeFile('dist/index.html', html),
  writeFile('dist/sitemap.xml', sitemap),
  writeFile('dist/robots.txt', 'User-agent: *\nAllow: /\nSitemap: ' + home + 'sitemap.xml\n'),
  copyFile('og.png', 'dist/og.png'),
  cp('img', 'dist/img', {recursive:true})
]);
console.log('Built static site in dist/ for ' + home);
