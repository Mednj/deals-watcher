"""Read-only feed of the current deals, for other programs such as the MCP server and Agent Pay Guard.

Off unless DEALS_API_TOKEN is set. It never changes data and never exposes seller descriptions or locations.
"""
import hmac
import json
import os
import time

from fastapi import APIRouter, HTTPException, Request

from . import db

FRESH_SECONDS=21600 # Same limit as the Telegram alerts.
MIN_TOKEN_LENGTH=32
router=APIRouter()

def authorize(request):
    token=os.environ.get('DEALS_API_TOKEN','')
    if len(token)<MIN_TOKEN_LENGTH:raise HTTPException(404)
    if not hmac.compare_digest(request.headers.get('authorization','').encode(),f'Bearer {token}'.encode()):
        raise HTTPException(401,'Missing or wrong token.')

@router.get('/api/deals')
def deals(request:Request):
    authorize(request)
    username=os.environ.get('DEALS_API_USER','') or 'admin'
    with db.connect() as conn:
        rows=conn.execute('''SELECT l.id,l.data,l.last_at,m.total_cents,w.data watch,
            (SELECT MIN(o.item_cents) FROM observations o WHERE o.listing_id=l.id) lowest_cents
            FROM matches m JOIN listings l ON l.id=m.listing_id JOIN watches w ON w.id=m.watch_id JOIN users u ON u.id=w.owner_id
            WHERE u.username=? AND u.active=1 AND (l.owner_id IS NULL OR l.owner_id=w.owner_id)
            AND m.state='qualified' AND m.hidden=0 AND m.total_cents>0 AND l.last_at>?
            ORDER BY m.total_cents,l.id''',(username,time.time()-FRESH_SECONDS)).fetchall()
    found={}
    for row in rows:
        listing=json.loads(row['data']);watch=json.loads(row['watch'])
        # A listing can match several watches. The cheapest total comes first.
        if row['id'] in found or not watch['active']:continue
        found[row['id']]={'id':f"deal-{row['id']}",'title':listing['title'],'game':watch['name'],'source':listing['source'],
            'url':listing['url'],'condition':listing['condition'],'price_cents':row['total_cents'],
            'shipping_known':listing.get('shipping_cents') is not None,'budget_cents':watch['max_cents'],
            'lowest_seen_cents':row['lowest_cents'],'seen_at':int(row['last_at'])}
    return {'deals':list(found.values())}
