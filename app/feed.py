"""What the pages show: deals with their price position, source health and headline numbers."""
import json
from statistics import median
from urllib.parse import urlsplit

from . import db
from .matching import normalize

PAGE_SIZE = 30
STATES = ('qualified', 'candidate', 'over-budget', 'excluded')
WORKING = ('verified working', 'experimental')
NAMES = {'dealabs': 'Dealabs', 'leboncoin': 'Leboncoin', 'vinted': 'Vinted', 'easycash': 'Easy Cash'}
CHART = (600, 120, 10)


def uncertainties(listing, is_game):
    """What the site did not confirm. Each entry is something to check before paying."""
    found = []
    manual = listing.get('provenance') == 'manual entry'
    if is_game and listing.get('platform') == 'unknown':
        found.append('That it is the PS5 version')
    if is_game and listing.get('physical') is not True:
        found.append('That it is a disc, not a download')
    if listing.get('delivery') is None:
        found.append('Whether it can be delivered')
    if listing.get('delivery') is True and listing.get('shipping_cents') is None:
        found.append('The delivery cost')
    if listing.get('fees_cents') is None:
        found.append('Buyer fees')
    if listing.get('availability') != 'confirmed':
        found.append('That it is still available')
    if not manual:
        found.append('The final price on the site')
    return found


def safe_image(listing):
    image = urlsplit(listing.get('image', ''))
    ok = image.scheme == 'https' and image.hostname == 'static-pepper.dealabs.com' and not image.username and not image.password
    return listing['image'] if ok else ''


def price_history(conn, listing_ids, since):
    history = {}
    marks = ','.join('?' for _ in listing_ids)
    for row in conn.execute(f'SELECT listing_id,at,item_cents FROM observations WHERE listing_id IN ({marks}) AND at>=? ORDER BY listing_id,at', (*listing_ids, since)):
        points = history.setdefault(row['listing_id'], [])
        if not points or points[-1][1] != row['item_cents']:
            points.append((row['at'], row['item_cents']))
    return history


def chart(points, now):
    """A price holds until it changes, so the line is made of steps."""
    width, height, pad = CHART
    start, prices = points[0][0], [p for _, p in points]
    low, high, end = min(prices), max(prices), max(now, points[0][0] + 1)
    x = lambda at: round((at - start) / (end - start) * width, 1)
    y = lambda price: round(height - pad - (price - low) / (high - low) * (height - 2 * pad), 1) if high > low else height / 2
    line, last = [], None
    for at, price in points[-120:]:
        if last is not None:
            line.append(f'{x(at)},{y(last)}')
        line.append(f'{x(at)},{y(price)}')
        last = price
    line.append(f'{width},{y(last)}')
    return ' '.join(line)


def deals(conn, user_id, params, now):
    state = params.get('state', 'all')
    # 'game' keeps older bookmarks working.
    chosen = {'state': state if state in STATES else 'all', 'source': params.get('source', 'all'),
              'watch': params.get('watch') or params.get('game', 'all'), 'review': params.get('review', 'all'),
              'sort': params.get('sort', 'newest'), 'q': params.get('q', '').strip()[:100]}
    try:
        page = max(1, int(params.get('page', '1')))
    except ValueError:
        page = 1
    counts = {row['state']: row['n'] for row in conn.execute(
        'SELECT m.state,count(*) n FROM matches m JOIN watches w ON w.id=m.watch_id JOIN listings l ON l.id=m.listing_id '
        'WHERE w.owner_id=? AND (l.owner_id IS NULL OR l.owner_id=?) AND m.hidden=0 GROUP BY m.state', (user_id, user_id))}
    wanted = ('qualified', 'candidate') if chosen['state'] == 'all' else (chosen['state'],)
    marks = ','.join('?' for _ in wanted)
    rows = conn.execute(
        'SELECT m.*,l.data,l.last_at,l.first_at,w.data watch FROM matches m JOIN listings l ON l.id=m.listing_id JOIN watches w ON w.id=m.watch_id '
        f'WHERE w.owner_id=? AND (l.owner_id IS NULL OR l.owner_id=?) AND m.hidden=0 AND m.state IN ({marks})', (user_id, user_id, *wanted)).fetchall()
    items, words = [], normalize(chosen['q']).split()
    for row in rows:
        if chosen['watch'] != 'all' and str(row['watch_id']) != chosen['watch']:
            continue
        listing = json.loads(row['data'])
        if chosen['source'] != 'all' and listing['source'] != chosen['source']:
            continue
        if words and not all(word in normalize(listing['title']) for word in words):
            continue
        watch = json.loads(row['watch'])
        is_game = watch.get('kind', 'ps5-game') == 'ps5-game'
        to_check = uncertainties(listing, is_game)
        if chosen['review'] == 'yes' and not to_check and row['state'] != 'candidate':
            continue
        items.append({**listing, **{key: row[key] for key in ('watch_id', 'listing_id', 'state', 'reason', 'total_cents', 'route', 'first_at', 'last_at')},
                      'watch_name': watch['name'], 'budget': watch['max_cents'], 'is_game': is_game, 'by_item_price': watch['qualification'] == 'name-price',
                      'to_check': to_check, 'photo': safe_image(listing), 'is_new': row['first_at'] > now - 86400})
    if chosen['sort'] == 'price':
        items.sort(key=lambda item: item['item_cents'])
    elif chosen['sort'] == 'saving':
        items.sort(key=lambda item: item['item_cents'] / max(1, item['budget']))
    else:
        items.sort(key=lambda item: -item['first_at'])
    total = len(items)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(page, pages)
    new = sum(item['is_new'] for item in items)
    shown = items[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    if shown:
        ids = sorted({item['listing_id'] for item in shown})
        since = now - int(db.user_settings(conn, user_id).get('retention_days', '730')) * 86400
        history = price_history(conn, ids, since)
        marks = ','.join('?' for _ in ids)
        alerts = {(row['watch_id'], row['listing_id']): row['state'] for row in conn.execute(
            f'SELECT watch_id,listing_id,state FROM events WHERE listing_id IN ({marks}) ORDER BY id', ids)}
        for item in shown:
            points = history.get(item['listing_id'], [])
            item['alert'] = alerts.get((item['watch_id'], item['listing_id']), '')
            item['low'] = min([price for _, price in points] + [item['item_cents']])
            item['before'] = points[-2][1] if len(points) > 1 else None
            item['change'] = round((item['item_cents'] - item['before']) * 100 / item['before']) if item['before'] else 0
            item['chart'] = chart(points, now) if points else ''
            item['since'] = points[0][0] if points else None
            # A detailed watch compares the full cost with the budget, once every part of it is known.
            item['compared'] = item['item_cents'] if item['by_item_price'] or item['total_cents'] is None else item['total_cents']
            # Position on a line that ends at the budget.
            item['at'] = min(100, round(item['compared'] * 100 / max(1, item['budget'])))
            item['low_at'] = min(100, round(item['low'] * 100 / max(1, item['budget'])))
    return {'items': shown, 'total': total, 'new': new, 'page_number': page, 'pages': pages, 'chosen': chosen, 'counts': counts}


def source_health(conn):
    rows = []
    for row in conn.execute('SELECT * FROM sources').fetchall():
        latest = conn.execute('SELECT status,count FROM runs WHERE source=? AND ended_at IS NOT NULL ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone()
        status = row['status']
        if status in ('challenge', 'blocked'):
            label, kind = 'Blocked by the site', 'bad'
        elif status == 'format-change':
            label, kind = 'The site changed its page', 'bad'
        elif status == 'rate-limited':
            label, kind = 'Slowed down by the site', 'warning'
        elif status not in WORKING:
            label, kind = 'Last check failed', 'warning'
        elif not latest:
            label, kind = 'Not checked yet', 'idle'
        else:
            label, kind = ('Working', 'good') if latest['count'] else ('Working, no results', 'good')
        if not row['enabled'] and kind != 'bad':
            label, kind = 'Off', 'idle'
        rows.append({**dict(row), 'name': NAMES.get(row['id'], row['id'].title()), 'label': label, 'kind': kind})
    return rows


def headline(conn, user_id, now):
    """The numbers on the status line."""
    day = now - 86400
    mine = "FROM matches m JOIN watches w ON w.id=m.watch_id JOIN listings l ON l.id=m.listing_id WHERE w.owner_id=? AND m.hidden=0 AND m.state='qualified'"
    delays = [row[0] for row in conn.execute(
        'SELECT a.at-e.created_at FROM attempts a JOIN events e ON e.id=a.event_id JOIN watches w ON w.id=e.watch_id '
        'WHERE w.owner_id=? AND a.success=1 AND a.at>? ORDER BY a.id DESC LIMIT 50', (user_id, now - 7 * 86400))]
    return {'new_today': conn.execute(f'SELECT count(*) {mine} AND l.first_at>?', (user_id, day)).fetchone()[0],
            'last_deal': conn.execute(f'SELECT max(l.first_at) {mine}', (user_id,)).fetchone()[0],
            'alert_delay': median(delays) if delays else None,
            'pending': conn.execute("SELECT count(*) FROM events e JOIN watches w ON w.id=e.watch_id WHERE w.owner_id=? AND e.state IN ('pending','sending')", (user_id,)).fetchone()[0],
            'last_success': conn.execute('SELECT max(last_success) FROM sources WHERE enabled=1').fetchone()[0]}


def watchlist(conn, user_id):
    found = {row['watch_id']: row for row in conn.execute(
        "SELECT m.watch_id,count(*) n,min(json_extract(l.data,'$.item_cents')) best FROM matches m JOIN watches w ON w.id=m.watch_id JOIN listings l ON l.id=m.listing_id "
        "WHERE w.owner_id=? AND m.hidden=0 AND m.state='qualified' GROUP BY m.watch_id", (user_id,))}
    return [{'kind': 'ps5-game', 'min_cents': 0, **json.loads(row['data']), 'id': row['id'], 'next_at': row['next_at'],
             'found': found[row['id']]['n'] if row['id'] in found else 0, 'best': found[row['id']]['best'] if row['id'] in found else None}
            for row in conn.execute('SELECT * FROM watches WHERE owner_id=? ORDER BY id DESC', (user_id,)).fetchall()]
