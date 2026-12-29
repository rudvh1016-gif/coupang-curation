"""Refresh the static store from Coupang Partners. Only the CI runner calls the API."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import io
import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image, ImageOps

KST = timezone(timedelta(hours=9))
API = 'api-gateway.coupang.com'
BASE = '/v2/providers/affiliate_open_api/apis/openapi/v1/products/'
CATEGORIES = (1016, 1012, 1013, 1015, 1010, 1011, 1024, 1029, 1014, 1001, 1002, 1017, 1020, 1018, 1025, 1026)
TAXONOMY = {
    '로켓프레시': 'food', '식품': 'food', '가전디지털': 'digital', '가전/디지털': 'digital',
    '생활용품': 'living', '가구/홈인테리어': 'living', '홈인테리어': 'living', '주방용품': 'kitchen',
    '출산/유아': 'baby', '반려/애완용품': 'pet',
    '뷰티': 'beauty', '유아동패션': 'baby', '출산/유아동': 'baby', '반려동물용품': 'pet',
    '패션의류': 'fashion', '패션잡화': 'fashion', '패션의류/잡화': 'fashion',
}
CARDS = re.compile(r'<article id="p([0-9]+)" class="card"[^>]*>.*?</article>', re.S)
PRODUCT_LINK = re.compile(r'class="cta" (?:href|data-shop)="([^"]+)"')
STATIC_LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"')
STAMP = re.compile(r'<time datetime="([^"]+)">[^<]*</time>')
MARKER = '    <!-- CARDS:END -->'
LIMIT = 12


class Unavailable(Exception):
    """Never include the request headers or raw response in logs."""


def request(host, path, maximum, headers=None, photo_redirects=0):
    # Only public photos can follow redirects, always through the photo host allowlist.
    conn = HTTPSConnection(host, timeout=12)
    try:
        conn.request('GET', path, headers=headers or {})
        response = conn.getresponse()
        if photo_redirects and headers is None and response.status in (301, 302, 303, 307, 308):
            return photo_bytes(response.getheader('Location'), photo_redirects - 1)
        if response.status != 200:
            raise Unavailable('HTTP ' + str(response.status))
        data = response.read(maximum + 1)
        if len(data) > maximum:
            raise Unavailable('large response')
        return data
    except (OSError, HTTPException, ValueError) as e:
        raise Unavailable(type(e).__name__) from None
    finally:
        conn.close()


def fetch(endpoint, **params):
    path = BASE + endpoint
    # GAEO 채널 아이디(2026-12-28 등록). 새로 발급되는 제휴 링크에 subid=kyholgaeo 가 붙는다.
    params.setdefault('subId', 'kyholgaeo')
    query = urlencode(params)
    now = datetime.now(timezone.utc)
    date = now.strftime('%y%m%dT%H%M%SZ')
    digest = hmac.new(os.environ['COUPANG_SECRET_KEY'].encode(),
                      (date + 'GET' + path + query).encode(), hashlib.sha256).hexdigest()
    authorization = ('CEA algorithm=HmacSHA256, access-key=' + os.environ['COUPANG_ACCESS_KEY']
                     + ', signed-date=' + date + ', signature=' + digest)
    raw = request(API, path + ('?' + query if query else ''), 2_000_000,
                  {'Authorization': authorization, 'Accept': 'application/json'})
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        raise Unavailable('invalid JSON') from None
    if not isinstance(payload, dict) or str(payload.get('rCode')) != '0':
        raise Unavailable('API error')
    rows = payload.get('data')
    if endpoint == 'search' and isinstance(rows, dict):
        rows = rows.get('productData')
    if not isinstance(rows, list):
        raise Unavailable('missing products')
    stamp = now.astimezone(KST).isoformat(timespec='seconds')
    return [dict(row, checked=stamp) for row in rows if isinstance(row, dict)]


def option(url):
    """The listing alone is ambiguous. Match the product, variant and seller offer."""
    if not isinstance(url, str) or len(url) > 4000 or re.search(r'[\s\\<>"\x00-\x1f]', url):
        return None
    try:
        u = urlsplit(url)
        q = parse_qs(u.query, keep_blank_values=True, max_num_fields=48)
    except ValueError:
        return None
    if (u.scheme != 'https' or u.netloc != 'link.coupang.com' or u.path != '/re/AFFSDP'
            or u.fragment or q.get('lptag') != ['AF0461137']):
        return None
    keys = ('pageKey', 'itemId', 'vendorItemId')
    if any(len(q.get(k, ())) != 1 or not re.fullmatch('[0-9]{1,20}', q[k][0]) for k in keys):
        return None
    return tuple(q[k][0] for k in keys)


def verified(rows):
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = option(row.get('productUrl'))
        price = row.get('productPrice')
        if not key or key[0] != str(row.get('productId')):
            continue
        if type(price) not in (int, float) or not 0 < price < 10**9 or int(price) != price:
            continue
        name = row.get('productName')
        if not isinstance(name, str) or not name.strip() or len(name) > 280 or not name.isprintable():
            continue
        yield key, dict(row, productPrice=int(price))


def photo_bytes(url, redirects=2):
    if not isinstance(url, str):
        raise Unavailable('missing photo')
    u = urlsplit(url)
    if (u.scheme not in ('https', 'http') or not (
            re.fullmatch(r'[a-z0-9-]+\.coupangcdn\.com', u.netloc)
            or u.netloc == 'ads-partners.coupang.com' and u.path.startswith('/image'))
            or not u.path.startswith('/') or u.fragment):
        raise Unavailable('unknown photo host')
    return request(u.netloc, u.path + ('?' + u.query if u.query else ''), 6_000_000,
                   photo_redirects=redirects)


def thumbnail(url):
    raw = photo_bytes(url)
    with Image.open(io.BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as original:
        if max(original.size) > 5000 or min(original.size) < 120:
            raise Unavailable('unexpected photo dimensions')
        photo = ImageOps.exif_transpose(original).convert('RGBA')
        photo.thumbnail((360, 360), Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', (360, 360), 'white')
        canvas.paste(photo, ((360-photo.width)//2, (360-photo.height)//2), photo)
        output = io.BytesIO()
        canvas.save(output, 'WEBP', quality=78)
        if output.tell() > 45000:
            raise Unavailable('oversize thumbnail')
        return 'data:image/webp;base64,' + base64.b64encode(output.getvalue()).decode('ascii')


def stamp_text(stamp):
    return datetime.fromisoformat(stamp).astimezone(KST).strftime('%m/%d %H:%M')


def evidence(card, row, previous=None):
    """Only carry a baseline across identical listing, item and seller option IDs."""
    prev = previous or card
    card = re.sub(r' data-(?:best|feed|position)="[^"]*"', '', card, count=3)
    if not row:
        return card
    card = re.sub(r' data-(?:prior|prior-day|opening|opened)="[^"]*"', '', card, count=2)
    attrs = []
    if row.get('best'):
        attrs.extend([('best', row['best']), ('feed', row['feed'])])
    if row.get('position'):
        attrs.append(('position', row['position']))
    key = option(link(card))
    day = datetime.fromisoformat(row['checked']).astimezone(KST).date()
    if key and key == option(link(prev)) and key == option(row['productUrl']):
        old = datetime.fromisoformat(STAMP.search(prev)[1]).astimezone(KST).date()
        amount = int(re.search(r'data-price="(\d+)"', prev)[1])
        if old == day:
            # Preserve the day's first observation through repeated intraday refreshes.
            opened = STAMP.search(prev)[1]
            opening = re.search(r'data-opening="(\d+)" data-opened="([^"]+)"', prev)
            if opening and opening[2][:10] == day.isoformat():
                amount, opened = int(opening[1]), opening[2]
            prior = re.search(r'data-prior="(\d+)" data-prior-day="([0-9-]+)"', prev)
            if prior:
                amount, old = int(prior[1]), datetime.fromisoformat(prior[2]).date()
            elif amount > 0 and opened < row['checked']:
                attrs.extend([('opening', amount), ('opened', opened)])
        if (day - old).days == 1 and amount > 0:
            attrs.extend([('prior', amount), ('prior-day', old.isoformat())])
    extra = ''.join(f' data-{k}="{html.escape(str(v))}"' for k, v in attrs)
    return card.replace('class="card"', 'class="card"' + extra, 1)


def update_card(card, row, gold):
    card = evidence(card, row)
    card = re.sub(r'data-gold="[01]"', f'data-gold="{int(gold)}"', card, count=1)
    if not row:
        return card
    price, stamp = row['productPrice'], row['checked']
    card = re.sub(r'data-price="\d+"', f'data-price="{price}"', card, count=1)
    card = re.sub(r'<strong>[\d,]+원</strong>', f'<strong>{price:,}원</strong>', card, count=1)
    return STAMP.sub(f'<time datetime="{stamp}">{stamp_text(stamp)} 기준</time>', card, count=1)


def icon(name):
    return f'<svg aria-hidden="true" viewBox="0 0 24 24"><use href="#icon-{name}"/></svg>'


def daily_card(key, row, picture):
    pid, price, stamp = key[0], row['productPrice'], row['checked']
    title = ' '.join(row['productName'].split())
    name = re.sub(r'^\[로켓프레시\]\s*', '', title)
    cat = TAXONOMY[row['categoryName']]
    ship = '로켓배송' if row.get('isRocket') is True else ''
    point = html.escape(' · '.join(filter(None, [row['categoryName'], ship])))
    full, label, href = map(html.escape, [title, name, row['productUrl']])
    return f'''<article id="p{pid}" class="card" data-pid="{pid}" data-cat="{cat}" data-price="{price}" data-first="{stamp[:10]}" data-gold="1" data-daily="1" data-moods="" data-ship="{ship}" data-reviews="">
      <div class="photo">
        <button class="show" data-action="detail" aria-label="{full} 상세 보기" aria-haspopup="dialog">
          <span class="thumb"><img class="single" src="{picture}" width="360" height="360" alt="{full}" loading="lazy" decoding="async"></span>
        </button>
        <button class="save" data-action="save" aria-pressed="false" aria-label="{label} 찜">{icon('heart')}</button>
        <button class="compare" data-action="compare" aria-pressed="false" aria-label="{label} 비교">{icon('compare')}비교</button>
      </div>
      <h3><button data-action="detail" aria-haspopup="dialog">{label}</button></h3>
      <p class="point">{point}</p>
      <p class="price"><strong>{price:,}원</strong> 확인가</p>
      <time datetime="{stamp}">{stamp_text(stamp)} 기준</time>
      <button type="button" class="cta" data-shop="{href}" aria-label="{label} 쿠팡에서 보기 (새 창)">쿠팡에서 보기 {icon('out')}</button>
    </article>'''



def get_cards(source):
    return {m[1]: m[0] for m in CARDS.finditer(source)}


def link(card):
    return html.unescape(PRODUCT_LINK.search(card)[1])


# Search on the runner only. Never substitute another option for an existing offer.
def brand_prices(prices, manual=False):
    # 6회 슬롯마다 다른 브랜드·기기 검색 3개(검색 API 최대 3회). 슬롯 기준으로 고른다.
    slot_hour = refresh_slot(datetime.now(KST)).hour
    schedules = {
        2: ['맥북 프로 16 M5 Pro', '갤럭시 S26 자급제', '삼성전자 갤럭시북6 프로'],
        6: ['아이폰 자급제', '갤럭시 버즈 프로', '에어팟 맥스'],
        10: ['카누 바리스타 페블', '다이슨 에어랩 id', '갤럭시 S26 자급제'],
        14: ['아이폰 자급제', '갤럭시 S26 자급제', '삼성전자 갤럭시북6 프로'],
        18: ['커피믹스', '간식', '다이슨 에어랩 id'],
        22: ['맥북 프로 16 M5 Pro', '에어팟 맥스', '갤럭시 버즈 프로'],
    }
    keywords = schedules.get(slot_hour, schedules[2])
    if manual:
        keywords = ['갤럭시 S26 자급제', '아이폰 17 프로 자급제']
    for keyword in keywords:
        time.sleep(1)
        try:
            rows = fetch('search', keyword=keyword, limit=10)
        except Unavailable as exc:
            print(f'Brand search unavailable ({exc})')
            return False
        for key, product in verified(rows):
            prices.setdefault(key, product)
    return True


def add_devices(fixed, prices, existing):
    patterns = {
        'galaxy-phone': r'^삼성(?:전자)?\s*(?:20\d{2}\s+)?갤럭시\s*S\d{2}.*자급제',
        'galaxy-book': r'^삼성(?:전자)?\s*(?:20\d{2}\s+)?갤럭시\s*북\s*\d+',
        'iphone': r'^Apple\s+(?:정품\s+)?(?:\d{4}\s+)?(?:아이폰|iPhone)\s*\d{2}.*자급제',
    }
    used = {m[1] for c in fixed.values() if (m := re.search(r'data-device="([a-z-]+)"', c))}
    for key, row in prices.items():
        if key[0] in existing or key[0] in fixed or row.get('position'):
            continue
        title = row['productName']
        kind = next((k for k, pat in patterns.items() if k not in used and re.search(pat, title, re.I)), None)
        if not kind or len(title) > 110:
            continue
        if re.search(r'케이스|보호|필름|파우치|거치|키스킨|충전|배터리|호환|중고|리퍼|공기계|해외|렌탈|가개통|약정|개통|박스만|모형|특가|최저가|할인|%|수수료|홍보|https?://', title):
            continue
        try:
            picture = thumbnail(row.get('productImage'))
        except (OSError, Unavailable, ValueError, Image.DecompressionBombError) as exc:
            reason = str(exc) if isinstance(exc, Unavailable) else type(exc).__name__
            print('Device thumbnail skipped:', kind, reason, urlsplit(row.get('productImage') or '').hostname)
            continue
        card = daily_card(key, dict(row, categoryName='가전디지털'), picture)
        description = {'iphone': '아이폰 자급제', 'galaxy-book': '갤럭시북', 'galaxy-phone': '갤럭시 자급제'}[kind]
        card = card.replace('class="point">가전디지털', 'class="point">' + description)
        card = card.replace('data-gold="1" data-daily="1"', f'data-gold="0" data-device="{kind}"')
        fixed[key[0]] = card
        used.add(kind)
        print('Verified new device:', kind, key[0])


def update_brands(source):
    existing = get_cards(source)
    prices = {}
    brand_prices(prices, manual=True)
    if not prices:
        raise Unavailable('no verified brand results')
    fixed = dict(existing)
    add_devices(fixed, prices, existing)
    changed = 0
    for pid, card in existing.items():
        row = prices.get(option(link(card)))
        if row and 'data-gold="0"' in card and 'data-best=' not in card:
            fixed[pid] = update_card(card, row, False)
            changed += 1
    body = ''.join('\n    ' + card for card in fixed.values())
    start = source.index('    <!-- CARDS:BEGIN -->') + len('    <!-- CARDS:BEGIN -->')
    result = metadata(source[:start] + body + '\n' + source[source.index(MARKER):], len(existing))
    final = get_cards(result)
    if (len(result.encode()) > 2_500_000 or STATIC_LINK.findall(source) != STATIC_LINK.findall(result)
            or any(PRODUCT_LINK.search(final[pid])[1] != PRODUCT_LINK.search(c)[1] for pid, c in existing.items())
            or any(os.environ[k] in result for k in ('COUPANG_ACCESS_KEY', 'COUPANG_SECRET_KEY'))):
        raise ValueError('Brand catalog validation failed')
    print(f'Exact matches: {changed}. Devices added: {len(final)-len(existing)}.')
    return result


def refresh_slot(now):
    # 2026-12-30: 하루 6회 (KST 02:45 · 06:45 · 10:45 · 14:45 · 18:45 · 22:45). 네 시간 간격.
    for hour in (22, 18, 14, 10, 6, 2):
        slot = now.replace(hour=hour, minute=45, second=0, microsecond=0)
        if now >= slot:
            return slot
    return (now - timedelta(days=1)).replace(hour=22, minute=45, second=0, microsecond=0)


def updated_in_slot(source, now):
    # A brand-only update never changes a Goldbox timestamp.
    times = [datetime.fromisoformat(STAMP.search(c)[1]) for c in get_cards(source).values()
             if 'data-gold="1"' in c and 'data-position=' in c]
    return sum(refresh_slot(now) <= t <= now for t in times) >= 2


def catalog_prices(cards, gold):
    # Goldbox has priority if a bestseller feed also contains the same option.
    prices = dict(gold)
    feed_count = 0
    rate_limited = False
    for category in CATEGORIES:
        time.sleep(.45)
        try:
            rows = fetch('bestcategories/' + str(category), limit=100)
        except Unavailable as exc:
            print(f'Category {category} unavailable ({exc})')
            if str(exc) in ('HTTP 401', 'HTTP 403', 'HTTP 429'):
                rate_limited = True
                break
            continue
        feed_count += 1
        for key, product in verified(rows):
            current = prices.setdefault(key, product)
            rank = product.get('rank')
            if (key not in gold and type(rank) is int and 1 <= rank <= 10
                    and rank < current.get('best', 11)):
                # Position in this specific API list, never a site-wide sales ranking.
                prices[key] = dict(product, best=rank, feed=category)
    if not rate_limited:
        rate_limited = not brand_prices(prices)
    # Reserve most of the shared hourly search budget for the account's other clients.
    slot = refresh_slot(datetime.now(KST))
    # Rotate tie breaks on every run, instead of repeating the same failed search all day.
    seed = slot.isoformat()
    pending = [c for c in cards.values() if option(link(c)) and option(link(c)) not in prices]
    pending.sort(key=lambda c: (STAMP.search(c)[1][:10], hashlib.sha256(
        (seed + link(c)).encode()).hexdigest()))
    for card in pending[:0 if rate_limited else 1]:
        keyword = html.unescape(re.search(r'<h3><button[^>]*>([^<]+)</button>', card)[1])
        time.sleep(.5)
        try:
            rows = fetch('search', keyword=keyword, limit=10)
        except Unavailable as exc:
            print(f'Optional search unavailable ({exc})')
            break
        for key, product in verified(rows):
            prices.setdefault(key, product)
    print(f'Category feeds received: {feed_count}/{len(CATEGORIES)}')
    return prices


def metadata(source, count_before):
    cards = get_cards(source)
    for prefix in ('전체 상품 <b>', '추천 상품 <small>'):
        source = source.replace(prefix + str(count_before) + '개', prefix + str(len(cards)) + '개')
    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', source, re.S)
    data = json.loads(match[1])
    item_list = next(node for node in data['@graph'] if node['@type'] == 'ItemList')
    item_list['numberOfItems'] = len(cards)
    item_list['itemListElement'] = [
        {'@type': 'ListItem', 'position': pos,
         'name': html.unescape(re.search(r'<img [^>]*alt="([^"]+)"', c)[1]), 'url': './#p' + pid}
        for pos, (pid, c) in enumerate(cards.items(), 1)
    ]
    encoded = json.dumps(data, ensure_ascii=False, indent=2).replace('<', r'\u003c')
    return source[:match.start(1)] + encoded + source[match.end(1):]


def gold_priority(pair, existing):
    # Compare like-for-like offers before deciding which rotating products get a thumbnail.
    key, row = pair
    prev = existing.get(key[0])
    if not prev or option(link(prev)) != key:
        return (1, 0, row['position'])
    checked = evidence(prev, row)
    match = re.search(r'data-(?:prior|opening)="(\d+)"', checked)
    base = int(match[1]) if match else 0
    diff = base - row['productPrice']
    if base and diff >= 1000 and diff * 100 >= 5 * base:
        return (0, -diff / base, row['position'])
    return (1, 0, row['position'])


def refreshed(source, keep_catalog=False):
    existing = get_cards(source)
    fixed = dict(existing) if keep_catalog else {pid: card for pid, card in existing.items() if 'data-daily="1"' not in card}
    if len(fixed) < 148 or source.count(MARKER) != 1 or len(existing) != source.count('class="card"'):
        raise ValueError('Unexpected source catalog')
    gold = {}
    for position, (key, row) in enumerate(verified(fetch('goldbox')), 1):
        gold.setdefault(key, dict(row, position=position))
    if not gold:
        raise Unavailable('no verified Goldbox products')
    prices = catalog_prices(fixed, gold)
    if not keep_catalog:
        add_devices(fixed, prices, existing)
    matched = {option(link(c)) for c in fixed.values()} & prices.keys()
    selected = {k for k in gold if k in matched}
    # Only the marked daily section rotates. Existing product links stay byte-for-byte intact.
    daily = {}
    categories = Counter(re.search(r'data-cat="([^"]+)"', fixed[k[0]])[1] for k in selected)
    failed = set()
    candidates = sorted(gold.items(), key=lambda pair: gold_priority(pair, existing))
    for cap in (() if keep_catalog else (2, LIMIT)):
        for key, product in candidates:
            if len(daily) + len(selected) >= LIMIT:
                break
            pid = key[0]
            category = TAXONOMY.get(product.get('categoryName'))
            title = product['productName']
            if not category or pid in fixed or pid in daily or key in failed or categories[category] >= cap:
                continue
            if re.search(r'최저가|특가|할인율|[0-9]+\s*%|성인용|19금|수수료|홍보문구|https?://', title):
                continue
            try:
                picture = thumbnail(product.get('productImage'))
            except (OSError, Unavailable, ValueError, Image.DecompressionBombError):
                failed.add(key)
                continue
            # Keep yesterday's exact affiliate URL when the offer is still identical.
            if pid in existing and option(link(existing[pid])) == key:
                product = dict(product, productUrl=link(existing[pid]))
            card = daily_card(key, product, picture)
            daily[pid] = evidence(card, product, existing.get(pid))
            categories[category] += 1
    if len(daily) + len(selected) < 2:
        raise Unavailable('insufficient verified Goldbox cards')
    if not keep_catalog:
        # 인기 식품: 로켓프레시·식품 베스트(1012) 상위 10위 중 카탈로그에 없는 상품을 매 회차 새로 받는다.
        # 이 데일리 카드들은 다음 회차에 다시 만들어지므로 식품 매대가 최신 베스트로 갱신된다.
        food_feed = [(k, p) for k, p in prices.items()
                     if p.get('best') and str(p.get('feed')) == '1012' and 1 <= p['best'] <= 10
                     and k[0] not in fixed and k[0] not in daily and k not in failed]
        food_feed.sort(key=lambda pair: pair[1]['best'])
        food_added = 0
        for key, product in food_feed:
            if food_added >= 4:
                break
            pid = key[0]
            title = product['productName']
            if re.search(r'최저가|특가|할인율|[0-9]+\s*%|성인용|19금|수수료|홍보문구|https?://', title):
                continue
            try:
                picture = thumbnail(product.get('productImage'))
            except (OSError, Unavailable, ValueError, Image.DecompressionBombError):
                failed.add(key)
                continue
            if pid in existing and option(link(existing[pid])) == key:
                product = dict(product, productUrl=link(existing[pid]))
            product = dict(product, categoryName=product['categoryName'] if product.get('categoryName') in TAXONOMY else '식품')
            card = daily_card(key, product, picture)
            card = card.replace('data-gold="1" data-daily="1"', 'data-gold="0" data-daily="1"')
            daily[pid] = evidence(card, product, existing.get(pid))
            food_added += 1
        if food_added:
            print(f'Food bests added to daily rotation: {food_added}')
    saved = []
    for card in fixed.values():
        key = option(link(card))
        saved.append(update_card(card, prices.get(key), key in selected))
    start = source.index('    <!-- CARDS:BEGIN -->') + len('    <!-- CARDS:BEGIN -->')
    end = source.index(MARKER)
    body = ''.join('\n    ' + card for card in saved + list(daily.values()))
    result = metadata(source[:start] + body + '\n' + source[end:], len(existing))
    final = get_cards(result)
    if len(final) != len(fixed) + len(daily) or len(result.encode()) > 2_500_000:
        raise ValueError('Catalog size guard')
    if not all(option(link(c)) and 'data-position="' in c
               for c in final.values() if 'data-gold="1"' in c):
        raise ValueError('Unverified Goldbox card')
    if any(PRODUCT_LINK.search(final[pid])[1] != PRODUCT_LINK.search(card)[1]
           for pid, card in fixed.items()):
        raise ValueError('Existing link changed')
    if STATIC_LINK.findall(source) != STATIC_LINK.findall(result) or len(STATIC_LINK.findall(result)) > 100:
        raise ValueError('Static link guard')
    if any(os.environ[k] in result for k in ('COUPANG_ACCESS_KEY', 'COUPANG_SECRET_KEY')):
        raise ValueError('Credential guard')
    print(f'Verified catalog prices: {len(matched)}/{len(fixed)}. Unmatched timestamps preserved.')
    print(f'Goldbox: {len(selected)} existing + {len(daily)} rotating. Total {len(final)} cards.')
    return result


if __name__ == '__main__':
    if not all(os.getenv(k) for k in ('COUPANG_ACCESS_KEY', 'COUPANG_SECRET_KEY')):
        raise SystemExit('Missing Actions secrets')
    path = Path('index.html')
    try:
        source = path.read_text('utf-8')
        if os.getenv('GITHUB_EVENT_NAME') == 'schedule' and updated_in_slot(source, datetime.now(KST)):
            # 같은 슬롯(또는 38분 뒤 재시도)이 이미 발행됐으면 API 를 부르지 않고 깔끔하게 건너뛴다.
            # 2026-12-30 이전에는 exit 1 로 끝나 GitHub Actions 가 빨간 실패 메일을 보냈다.
            print('This slot already has a published snapshot. No duplicate API calls.')
            raise SystemExit(0)
        if os.getenv('BRANDS_ONLY') == 'true':
            updated = update_brands(source)
        else:
            updated = refreshed(source, keep_catalog=os.getenv('KEEP_CATALOG') == 'true')
    except Unavailable as exc:
        raise SystemExit(f'No publication. Previous snapshot retained ({exc}).') from None
    path.write_text(updated, encoding='utf-8', newline='\n')
