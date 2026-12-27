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
// Audit all active offers before publishing. Keep the review queue out of the public site.
const references = JSON.parse(source.match(/<script type="application\/json" id="priceSources">([\s\S]*?)<\/script>/)[1]);
const verified = new Map();
const today = new Date(Date.now()+9*3600000).toISOString().slice(0,10);
const ageDays = (end,start) => (Date.parse(end)-Date.parse(start))/86400000;
const types = new Map([['출시가',0],['본체 출시가',0],['도서 정가',0],['권장가',30],['공식몰가',7],['30일 평균',1]]);
for (const row of references) {
  const {pid,title,key,price,label,checked,days,url} = row;
  if (verified.has(pid) || !/^\d+$/.test(pid) || !title || !key || !row.source ||
      typeof row.feature!=='boolean' || (row.feature && ['공식몰가','30일 평균'].includes(label)) ||
      !Number.isSafeInteger(price) || price<=0 || !types.has(label) || types.get(label)!==days ||
      !/^\d{4}-\d{2}-\d{2}$/.test(checked) || !Number.isInteger(ageDays(today,checked)) ||
      ageDays(today,checked)<0 || new URL(url).protocol!=='https:') {
    throw new Error('Invalid price reference for '+pid);
  }
  verified.set(pid,row);
}
const audit = {sourced:0, history:0, missing:0, expired:0, changed:0};
const pending = [], catalog = source.matchAll(/<article id="p(\d+)" class="card"([^>]*)>([\s\S]*?)<\/article>/g);
const decode = text => text.replaceAll('&quot;','"').replaceAll('&#x27;',"'").replaceAll('&lt;','<').replaceAll('&gt;','>').replaceAll('&amp;','&');
for (const [,pid,attrs,body] of catalog) {
  const attr = k=>attrs.match(new RegExp(' data-'+k+'="([^"]*)"'))?.[1];
  const title=decode(body.match(/<img [^>]*alt="([^"]+)"/)[1]);
  const offer=new URL(decode(body.match(/class="cta" (?:href|data-shop)="([^"]+)"/)[1]));
  const key=offer.pathname.startsWith('/a/')?offer.pathname.slice(3):
    ['pageKey','itemId','vendorItemId'].map(k=>offer.searchParams.get(k)).join(':');
  const stamp=body.match(/<time datetime="([^"]+)"/)[1];
  const prior=Number(attr('prior')), opening=Number(attr('opening'));
  const history=(prior>0 && ageDays(stamp.slice(0,10),attr('prior-day'))===1) ||
    (opening>0 && attr('opened')?.slice(0,10)===stamp.slice(0,10) && Date.parse(attr('opened'))<Date.parse(stamp));
  const row=verified.get(pid);
  let reason='';
  if (row && (row.title!==title || row.key!==key || offer.origin!=='https://link.coupang.com')) {
    audit.changed++;
    reason='옵션 또는 상품명 변경';
  } else if (row && row.days && ageDays(today,row.checked)>=row.days) {
    audit.expired++;
    reason='기준일 만료';
  } else if (row && !(row.label==='30일 평균' && history)) {
    audit.sourced++;
    continue;
  }
  if (history) audit.history++;
  else audit.missing++;
  if (!history || reason || attr('gold')==='1' || attr('best')) {
    const rank=attr('gold')==='1'?0:attr('best')?1:2;
    pending.push({rank,line:[['골드박스','인기','일반'][rank],pid,title.replace(/[^\p{L}\p{N} .+-]/gu,' '),reason||'출시가 미등록',history?'가격 기록':'비교 불가'].join(' | ')});
  }
}
if (audit.sourced+audit.history+audit.missing!==ids.size) throw new Error('Incomplete price audit');
const report=['## 가격 근거 검수 · '+today,
  '전체 '+ids.size+'개 · 출처 등록 '+audit.sourced+'개 · 동일 옵션 기록 '+audit.history+'개 · 비교 불가 '+audit.missing+'개',
  '만료 '+audit.expired+'개 · 옵션 변경 '+audit.changed+'개','',
  '구분 | 상품 ID | 상품 | 검수 사유 | 표시 기준','--- | --- | --- | --- | ---',
  ...pending.sort((a,b)=>a.rank-b.rank).map(p=>p.line)].join('\n')+'\n';
console.log(report.split('\n').slice(0,3).join('\n'));
if (process.env.GITHUB_STEP_SUMMARY) await writeFile(process.env.GITHUB_STEP_SUMMARY,report,{flag:'a'});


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
