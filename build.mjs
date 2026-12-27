// Cloudflare Pages assigns each preview a unique subdomain. Always share the production URL.
import {deflateSync} from 'node:zlib';
import {readFile, writeFile, copyFile, mkdir, cp, rm} from 'node:fs/promises';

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
// Keep the 80-file deployment limit. Inline one small JPEG without re-encoding it.
const inlinePhoto = 'img/8330725092.jpg';
const bytes = await readFile(inlinePhoto);
const html = head + source.slice(end).replaceAll('src="' + inlinePhoto + '"',
  'src="data:image/jpeg;base64,' + bytes.toString('base64') + '"');
const sitemap = [
  '<?xml version="1.0" encoding="UTF-8"?>',
  '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
  '  <url><loc>' + home + '</loc></url>',
  '</urlset>', ''
].join('\n');
// Draw the shopping bag at each target resolution so small icons stay crisp.
// Coordinates are on a 100-unit square. The G is cut out of the white bag.
function letterG(x, y) {
  const r = Math.hypot(x, y);
  return (r <= 1 && r >= .61 && (x < 0 || y < -.34 || y > .02)) ||
    (x >= 0 && r <= 1 && y >= -.055 && y <= .275);
}
function bag(x, y) {
  const handle = Math.abs(Math.hypot(x-50, Math.min(0,y-30))-15) <= 3.6;
  const dx = Math.max(0, Math.abs(x-50) - 26 - (y-32)*.072);
  const dy = Math.max(0, 37-y, y-82);
  return (dx*dx + dy*dy <= 36 || (handle && y < 38)) &&
    !letterG((x-50)/19, (y-59)/19);
}
function word(n) {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n);
  return b;
}
function chunk(name, data) {
  const body = Buffer.concat([Buffer.from(name), data]);
  let crc = -1;
  for (const byte of body) {
    crc ^= byte;
    for (let i=0; i<8; i++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  return Buffer.concat([word(data.length),body,word(~crc >>> 0)]);
}
function png(w,h,inside) {
  const rows = Buffer.alloc(h*(w+1));
  // 8 x 8 coverage samples per pixel.
  for (let y=0; y<h; y++) for (let x=0; x<w; x++) {
    let hits = 0;
    for (let j=.5; j<8; j++) for (let i=.5; i<8; i++) {
      if (inside(x+i/8, y+j/8)) hits++;
    }
    rows[y*(w+1)+x+1] = Math.round(255*hits/64);
  }
  return Buffer.concat([Buffer.from('89504e470d0a1a0a','hex'),
    chunk('IHDR',Buffer.concat([word(w),word(h),Buffer.from([8,0,0,0,0])])),
    chunk('IDAT',deflateSync(rows,{level:9})),chunk('IEND',Buffer.alloc(0))]);
}
const icon = size => png(size,size,(x,y)=>bag(x*100/size,y*100/size));
function favicon(sizes) {
  const images = sizes.map(icon);
  const dir = Buffer.alloc(6+16*sizes.length);
  dir.writeUInt16LE(1,2);
  dir.writeUInt16LE(sizes.length,4);
  let offset = dir.length;
  images.forEach((image,i)=>{
    const pos = 6+16*i;
    dir[pos] = dir[pos+1] = sizes[i];
    dir.writeUInt16LE(1,pos+4);
    dir.writeUInt16LE(8,pos+6);
    dir.writeUInt32LE(image.length,pos+8);
    dir.writeUInt32LE(offset,pos+12);
    offset += image.length;
  });
  return Buffer.concat([dir,...images]);
}

await mkdir('dist', {recursive:true});
await Promise.all([
  writeFile('dist/index.html', html),
  writeFile('dist/sitemap.xml', sitemap),
  writeFile('dist/robots.txt', 'User-agent: *\nAllow: /\nSitemap: ' + home + 'sitemap.xml\n'),
  copyFile('og.png', 'dist/og.png'),
  writeFile('dist/favicon.ico', favicon([16,32,48])),
  writeFile('dist/favicon-32x32.png', icon(32)),
  writeFile('dist/apple-touch-icon.png', icon(180)),
  writeFile('dist/icon-192.png', icon(192)),
  cp('img', 'dist/img', {recursive:true})
]);
// Older local builds may still have a copy of the now embedded thumbnail.
await rm('dist/' + inlinePhoto, {force:true});
console.log('Built static site in dist/ for ' + home);
