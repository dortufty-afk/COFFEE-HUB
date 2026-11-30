"""End-to-end checks on an explicitly isolated copy, never coffee.db."""
import os,sys,sqlite3,json,uuid
from pathlib import Path
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1]
db=Path(sys.argv[1]).resolve()
assert db.name not in ['coffee.db','local.db']
os.environ['DATABASE_URL']='sqlite:///'+str(db)
sys.path.insert(0,str(ROOT))
from backend.app import app,password
from fastapi.testclient import TestClient
from scripts.adopt_source_data import run
client=TestClient(app)
before=sqlite3.connect(db)
snap=lambda: list(before.execute('SELECT id,COALESCE(stock_exact,stock) FROM ingredients ORDER BY id'))
state=snap()
r=run(db,1,True,'9',True)
assert not r['recipes'] and not r['opening'],r
assert state==snap(),'Repeat import changed balances'
salt=uuid.uuid4().hex;login='qa-'+uuid.uuid4().hex
with before:
    before.execute("INSERT INTO users(login,salt,password,role,active) VALUES (?,?,?,'barista',1)",(login,salt,password('source-check-password',salt)))
h={'X-Token':client.post('/api/login',json=dict(login=login,password='source-check-password')).json()['token']}
assert client.post('/api/shift',headers=h,json={'amount':0}).status_code==200
recipes=client.get('/api/recipes',headers=h).json();success=[];blocked=[]
assert len(recipes)==48
for recipe in recipes:
    baseline=snap();stock=dict(baseline)
    expected=all(Decimal(stock[l['ingredient_id']])>=Decimal(l['quantity']) for l in recipe['lines'])
    request=dict(request_key=str(uuid.uuid4()),method='cash' if len(success)%2==0 else 'card',lines=[dict(product_id=recipe['product_id'],quantity=1)])
    response=client.post('/api/sales',headers=h,json=request)
    if expected:
        assert response.status_code==200,(recipe['name'],response.text)
        assert client.post('/api/sales',headers=h,json=request).json()==response.json()
        after=dict(snap())
        for line in recipe['lines']:
            assert Decimal(after[line['ingredient_id']])==Decimal(stock[line['ingredient_id']])-Decimal(line['quantity'])
        success.append(recipe['name'])
    else:
        assert response.status_code==409,(recipe['name'],response.text)
        assert baseline==snap(),'Failed sale changed stock'
        blocked.append(recipe['name'])
products=client.get('/api/products',headers=h).json()
assert not next(p for p in products if p['name']=='Эспрессо')['sale_block_reason']
assert next(p for p in products if p['name']=='Кранч')['sale_block_reason']
assert client.get('/api/ingredients/documents',headers=h).status_code==200
assert before.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
result=dict(recipes_checked=len(recipes),successful=success,blocked_by_source_stock=blocked,repeat_import='unchanged',integrity='ok')
(ROOT/'data/imports/source-verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(result,ensure_ascii=False))
