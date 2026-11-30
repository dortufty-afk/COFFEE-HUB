"""Integration checks only in the dedicated coffee_qa schema."""
import os,json,sys,uuid
from pathlib import Path
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
values={k:v.strip('"') for l in (ROOT/'data/neon.env').read_text(encoding='utf8').splitlines() if l and not l.startswith('#') and '=' in l for k,v in [l.split('=',1)]}
parts=urlsplit(values['DATABASE_URL']);q=dict(parse_qsl(parts.query));q['options']='-csearch_path=coffee_qa'
if os.getenv('COFFEE_QA_RELAY')=='1':q.update(hostaddr='127.0.0.1',port='15433')
os.environ['DATABASE_URL']=urlunsplit(parts._replace(query=urlencode(q)))
from backend.app import app
from fastapi.testclient import TestClient
c=TestClient(app);accounts=json.loads((ROOT/'data/vercel-test-access.json').read_text(encoding='utf8'))
def auth(a):
 r=c.post('/api/login',json={k:a[k] for k in ['login','password']});assert r.status_code==200,r.text;return {'X-Token':r.json()['token']}
admin=auth(accounts[0]);staff=auth(accounts[1])
for path in ['products','ingredients','recipes','ingredients/documents','stock/documents','stock/movements','imported/recipe-drafts','reports/summary','control']:
 r=c.get('/api/'+path,headers=admin);assert r.status_code==200,(path,r.text)
assert len(c.get('/api/recipes',headers=staff).json())==48
assert c.post('/api/shift',headers=staff,json={'amount':1000}).status_code==200
for method in ['cash','card','mixed']:
 body={'request_key':str(uuid.uuid4()),'method':method,'lines':[{'product_id':1,'quantity':1}]}
 if method=='mixed':body['payments']=[{'method':'cash','amount':5000},{'method':'card','amount':10000}]
 r=c.post('/api/sales',headers=staff,json=body);assert r.status_code==200,r.text
 assert c.post('/api/sales',headers=staff,json=body).json()==r.json()
 assert c.get('/api/sales/'+str(r.json()['id'])+'/details',headers=staff).status_code==200
before=c.get('/api/ingredients',headers=staff).json()
r=c.post('/api/sales',headers=staff,json={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':236,'quantity':1}]})
assert r.status_code==409,r.text
assert before==c.get('/api/ingredients',headers=staff).json()
report=c.get('/api/shift/report',headers=staff).json();assert report['orders']==3 and report['cash']==20000 and report['card']==25000
assert c.post('/api/shift/close',headers=staff,json={'amount':report['expected']}).status_code==200
assert c.get('/api/products').status_code==401
assert c.post('/api/setup',json={'login':'outsider','password':'outsider-password'}).status_code==403
assert c.post('/api/products/1/approval',headers=staff,json={'approved':False}).status_code==403
assert c.post('/api/backups',headers=admin,json={}).status_code==501
print('PostgreSQL: catalogue, 48 recipes, roles, cash/card/mixed sales, idempotency, rollback, shift totals and closing passed')
