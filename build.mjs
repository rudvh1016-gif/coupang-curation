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
