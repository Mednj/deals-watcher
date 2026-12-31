import json

import httpx
import pytest

from app import db, sources
from app.matching import HOT_FEED, match
from app.models import Listing, Watch
from scripts.leboncoin_pagination import PageTracker, canonical_listing, search_url

ELECTRO='https://www.leboncoin.fr/ad/electromenager/1'

def watch(**kw):
    return Watch(**{**dict(kind='product',name='Dyson V8',max_cents=20000,sources=['leboncoin','vinted','dealabs']),**kw})

def listing(**kw):
    return Listing(**{**dict(source='leboncoin',external_id='1',url=ELECTRO,title='Aspirateur Dyson V8 Absolute',item_cents=12000,provenance='search'),**kw})

def add(*watches):
    with db.connect() as conn:
        for value in watches:
            conn.execute('INSERT INTO watches(data,next_at,created_at) VALUES(?,0,0)',(value if isinstance(value,str) else value.model_dump_json(),))

def mock(monkeypatch,respond):
    real=httpx.Client
    monkeypatch.setattr(sources.httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))

def test_product_is_searched_as_written_and_old_watches_stay_ps5_games(monkeypatch):
    old=json.loads(Watch(name='Elden Ring',max_cents=3000,sources=['leboncoin']).model_dump_json())
    del old['kind'],old['min_cents']
    add(watch(min_cents=8000),json.dumps(old))
    sent=[]
    def respond(request):
        sent.extend(json.loads(request.content)['queries'])
        return httpx.Response(200,json={'status':'experimental','items':[{'url':ELECTRO,'text':'Dyson V8\nPrix: 120 €'}],'searches':[]})
    mock(monkeypatch,respond)
    assert len(sources.check_leboncoin().listings)==1
    assert sent==[{'name':'Dyson V8','budget':20000,'minimum':8000,'games_only':False},
                  {'name':'Elden Ring PS5','budget':3000,'minimum':0,'games_only':True}]

def test_vinted_sends_the_product_and_price_range(monkeypatch):
    add(watch(min_cents=8000))
    params=[]
    def respond(request):
        if request.url.host=='api.vinted.fr':params.append(dict(request.url.params))
        return httpx.Response(200,json={'items':[]})
    mock(monkeypatch,respond)
    assert sources.check_vinted().status=='experimental'
    assert {(p['search_text'],p['price_from'],p['price_to']) for p in params}=={('Dyson V8','80.00','200.00')}

def test_same_search_covers_the_widest_price_range():
    add(watch(min_cents=8000),watch(min_cents=5000,max_cents=30000))
    assert sources.watch_queries('vinted')==[('Dyson V8',30000,5000,False)]

def test_leboncoin_links_from_every_category_only_for_products():
    assert canonical_listing(ELECTRO+'?x=1',games_only=False)==ELECTRO
    assert canonical_listing(ELECTRO) is None
    assert canonical_listing('https://evil.test/ad/electromenager/1',games_only=False) is None
    items={};PageTracker(games_only=False).collect([{'url':ELECTRO}],items)
    assert list(items)==[ELECTRO]
    assert 'price=80-200' in search_url('Dyson V8',20000,'price','asc',1,8000)

def test_browser_reads_all_categories_for_a_product(monkeypatch):
    from tests.test_leboncoin_pagination import setup_browser
    browser,_=setup_browser(monkeypatch,lambda sort,page:[{'url':ELECTRO,'text':'Dyson V8\nPrix: 120 €'}])
    query={'name':'Dyson V8','budget':20000}
    assert len(browser.search(browser.Searches(queries=[{**query,'games_only':False}]))['items'])==1
    assert browser.search(browser.Searches(queries=[query]))['items']==[]

@pytest.mark.parametrize('mode',['name-price','strict'])
def test_minimum_price_and_exclusions_skip_accessories(mode):
    rules=dict(qualification=mode,min_cents=5000,excluded=['batterie pour'])
    assert match(watch(**rules),listing(item_cents=1500)).state=='excluded'
    assert match(watch(**rules),listing(title='Batterie pour Dyson V8',item_cents=6000)).state=='excluded'
    assert match(watch(**rules),listing()).state in ('qualified','candidate')

def test_detailed_mode_ignores_disc_and_platform_rules_for_products():
    offer=listing(title='Manette Xbox compte neuf',shipping_cents=500,fees_cents=0,delivery=True,condition='new',platform='other',physical=False)
    result=match(watch(name='Manette Xbox',qualification='strict',condition='new'),offer)
    assert result.state=='qualified' and result.total==12500 and 'disc' not in result.reason

def test_product_results_do_not_reach_ps5_game_watches():
    game=Watch(name='Elden Ring',max_cents=5000)
    assert match(game,listing(title='Figurine Elden Ring',item_cents=2000)).state=='excluded'
    assert match(game,listing(title='Elden Ring',item_cents=2000,url='https://www.leboncoin.fr/ad/jeux_video/1')).state=='qualified'
    hot=dict(source='dealabs',url='https://www.dealabs.com/bons-plans/x-1',title='Elden Ring',item_cents=2000)
    assert match(game,listing(**hot,provenance=HOT_FEED,platform='other')).state=='excluded'
    assert match(game,listing(**hot,provenance=HOT_FEED,platform='ps5')).state=='qualified'

def test_easycash_is_for_ps5_games_only():
    assert watch(sources=['easycash','vinted']).sources==['vinted']
    with pytest.raises(ValueError,match='PS5 games only'):watch(sources=['easycash'])
    with pytest.raises(ValueError,match='minimum price'):watch(min_cents=30000)

def rss(title,link):
    return f'<rss xmlns:p="http://www.pepper.com/rss"><channel><item><title>{title}</title><p:merchant price="1 199,99€"/><description>x</description><link>{link}</link></item></channel></rss>'

def test_hot_feed_titles_and_links_are_cleaned():
    entry,=sources.parse_dealabs(rss('341° - Dyson V8','https://www.dealabs.com/bons-plans/dyson-v8-99?utm_source=rss&amp;utm_campaign=a-b').encode(),HOT_FEED)
    assert (entry.title,entry.external_id,entry.item_cents)==('Dyson V8','99',119999)
    assert entry.url=='https://www.dealabs.com/bons-plans/dyson-v8-99' and entry.provenance==HOT_FEED

def dealabs(monkeypatch,hot_status=200):
    fetched=[]
    def respond(request):
        path=request.url.path
        if path=='/robots.txt':return httpx.Response(200,text='User-agent: *\nAllow: /')
        fetched.append(path)
        return httpx.Response(hot_status if 'hot' in path else 200,text=rss('Deal','https://www.dealabs.com/bons-plans/deal-'+('1' if 'hot' in path else '2')))
    mock(monkeypatch,respond)
    return fetched

def test_dealabs_reads_only_the_feeds_that_watches_need(monkeypatch):
    fetched=dealabs(monkeypatch);add(watch())
    assert sources.check('dealabs').status=='verified working' and fetched==['/rss/hot.xml']
    add(Watch(name='Elden Ring',max_cents=3000));fetched.clear()
    assert len(sources.check('dealabs').listings)==2 and len(fetched)==2

def test_refused_hot_feed_keeps_ps5_feed_and_is_paused(monkeypatch):
    fetched=dealabs(monkeypatch,403);add(watch(),Watch(name='Elden Ring',max_cents=3000))
    first=sources.check('dealabs')
    assert first.status=='verified working' and len(first.listings)==1 and 'Not read this time: hot deals' in first.message
    fetched.clear();sources.check('dealabs')
    assert fetched==['/rss/groupe/jeux-playstation-5']

def test_tracking_parameters_are_removed_from_stored_deal_numbers():
    with db.connect() as conn:
        db.put_listing(conn,listing(source='dealabs',external_id='99?utm_source=rss',url='https://www.dealabs.com/bons-plans/a-99'),1)
    db.init()
    with db.connect() as conn:assert conn.execute('SELECT external_id FROM listings').fetchone()[0]=='99'

def test_product_watch_form_round_trip():
    import re
    from fastapi.testclient import TestClient
    from app.web import app
    with TestClient(app) as client:
        page=client.get('/watches/new').text
        assert 'Any product' in page and 'PS5 Deal Watcher' not in page
        form=dict(csrf=re.search(r'name="csrf" value="([^"]+)"',page)[1],watch_id='',kind='product',name='Dyson V8',budget='200',min_price='80',qualification='name-price',basis='all-in',condition='any',sources=['vinted','easycash'],delivery='on',radius_km='25',interval_minutes='5',timezone='Europe/Paris',checking_start='00:00',checking_end='00:00',active='on')
        home=client.post('/watches/save',data=form).text
        assert 'Dyson V8' in home and 'from €80.00' in home and 'Physical disc' not in home
    with db.connect() as conn:saved=json.loads(conn.execute('SELECT data FROM watches').fetchone()[0])
    assert (saved['kind'],saved['min_cents'],saved['sources'])==('product',8000,['vinted'])
