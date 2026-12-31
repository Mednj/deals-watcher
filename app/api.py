"""Read-only feed of an account's current deals, for its AI agent: the MCP server and Agent Pay Guard.

Each account creates its own key in Settings. The feed never changes data and never exposes seller descriptions or locations.
"""
import json
import secrets
import time

from fastapi import APIRouter, HTTPException, Request

from . import db, recovery

FRESH_SECONDS=21600 # Same limit as the Telegram alerts.
KEY='agent_key_hash'
router=APIRouter()

def new_key(user_id):
    """Replaces the account's previous key."""
    key=secrets.token_urlsafe(32)
    with db.connect() as conn:db.user_setting(conn,user_id,KEY,recovery.digest(key))
    return key

def owner(conn,request):
    scheme,_,key=request.headers.get('authorization','').partition(' ')
    row=conn.execute('SELECT u.id FROM user_settings s JOIN users u ON u.id=s.user_id WHERE s.key=? AND s.value=? AND u.active=1',(KEY,recovery.digest(key))).fetchone() if scheme=='Bearer' and key else None
    if not row:raise HTTPException(401,'Missing or wrong key.')
    return row['id']

@router.get('/api/deals')
def deals(request:Request):
    with db.connect() as conn:
        user_id=owner(conn,request)
        rows=conn.execute('''SELECT l.id,l.data,l.last_at,m.total_cents,w.data watch,
            (SELECT MIN(o.item_cents) FROM observations o WHERE o.listing_id=l.id) lowest_cents
            FROM matches m JOIN listings l ON l.id=m.listing_id JOIN watches w ON w.id=m.watch_id
            WHERE w.owner_id=? AND (l.owner_id IS NULL OR l.owner_id=w.owner_id)
            AND m.state='qualified' AND m.hidden=0 AND m.total_cents>0 AND l.last_at>?
            ORDER BY m.total_cents,l.id''',(user_id,time.time()-FRESH_SECONDS)).fetchall()
    found={}
    for row in rows:
        listing=json.loads(row['data']);watch=json.loads(row['watch'])
        # A listing can match several watches. The cheapest total comes first.
        if row['id'] in found or not watch['active']:continue
        found[row['id']]={'id':f"deal-{row['id']}",'title':listing['title'],'watch':watch['name'],'source':listing['source'],
            'url':listing['url'],'condition':listing['condition'],'price_cents':row['total_cents'],
            'shipping_known':listing.get('shipping_cents') is not None,'budget_cents':watch['max_cents'],
            'lowest_seen_cents':row['lowest_cents'],'seen_at':int(row['last_at'])}
    return {'deals':list(found.values())}
