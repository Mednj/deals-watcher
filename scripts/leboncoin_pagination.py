"""Bounded pagination and canonical listing deduplication."""
import re
from urllib.parse import urlencode, urlsplit

def search_url(name, budget, sort, order, page, minimum=0):
    return 'https://www.leboncoin.fr/recherche?' + urlencode({
        'text': name, 'price': f"{minimum // 100 or 'min'}-{(budget + 99) // 100}",
        'sort': sort, 'order': order, 'page': page})

def listing_selector(games_only):
    return 'a[href*="/ad/jeux_video/"]' if games_only else 'a[href*="/ad/"]'

def canonical_listing(url, games_only=True):
    parts=urlsplit(url)
    if parts.scheme!='https' or parts.hostname not in ('www.leboncoin.fr','leboncoin.fr'):
        return None
    matched=re.fullmatch(r'/ad/([a-z0-9_-]+)/(\d+)/?',parts.path)
    if not matched or (games_only and matched.group(1)!='jeux_video'):
        return None
    return f'https://www.leboncoin.fr/ad/{matched.group(1)}/{matched.group(2)}'

class PageTracker:
    def __init__(self, games_only=True):
        self.games_only=games_only
        self.fingerprints=set()

    def collect(self, rows, items):
        normalized={}
        for row in rows:
            url=canonical_listing(row['url'],self.games_only)
            if url:normalized[url]={**row,'url':url}
        fingerprint=frozenset(normalized)
        if not fingerprint:return 'empty'
        if fingerprint in self.fingerprints:return 'repeated'
        self.fingerprints.add(fingerprint)
        items.update(normalized)
        return None
