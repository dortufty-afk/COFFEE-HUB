import uuid

import os, tempfile

os.environ["DATABASE_URL"]="sqlite:///"+tempfile.mktemp(suffix=".db")

from fastapi.testclient import TestClient

from app import app

client=TestClient(app)

def test_public_test_mode_disables_registration(monkeypatch):
    monkeypatch.setenv('COFFEE_PUBLIC_TEST','1')
    assert client.get('/api/status').json()['mode']=='CAFE_TEST'
    assert client.post('/api/setup',json={'login':'blocked','password':'blocked-registration'}).status_code==403

def test_sale_atomic_idempotent():

    credentials={'login':'testadmin','password':'test-password-123'}

    client.post('/api/setup',json=credentials)

    token=client.post('/api/login',json=credentials).json()['token']

    h={'X-Token':token}

    assert client.get('/api/products').status_code==401

    client.post('/api/shift',json={'amount':0},headers=h)

    before=client.get('/api/products',headers=h).json()[0]

    body={'request_key':str(uuid.uuid4()),'lines':[{'product_id':before['id'],'quantity':1}],'method':'cash'}

    sale=client.post('/api/sales',json=body,headers=h)

    assert sale.status_code==200

    assert client.post('/api/sales',json=body,headers=h).json()['id']==sale.json()['id']

    assert client.get('/api/products',headers=h).json()[0]['stock']==before['stock']-1

    body['request_key']=str(uuid.uuid4());body['lines'].append({'product_id':9999,'quantity':1})

    assert client.post('/api/sales',json=body,headers=h).status_code==409

    assert client.get('/api/products',headers=h).json()[0]['stock']==before['stock']-1





def test_shift_close_validation_and_logout():

    credentials={'login':'testadmin','password':'test-password-123'}

    client.post('/api/setup',json=credentials)

    token=client.post('/api/login',json=credentials).json()['token']

    h={'X-Token':token}

    client.post('/api/shift',headers=h,json={'amount':0})

    report=client.get('/api/shift/report',headers=h).json()

    assert client.post('/api/shift/close',headers=h,json={'amount':report['expected']+1}).status_code==422

    assert client.post('/api/shift/close',headers=h,json={'amount':report['expected']}).status_code==200

    assert client.post('/api/shift/close',headers=h,json={'amount':0}).status_code==409

    assert client.post('/api/shift',headers=h,json={'amount':True}).status_code==422

    assert client.post('/api/shift',headers=h,json={'amount':1.5}).status_code==422

    assert client.post('/api/shift',headers=h,json={'amount':1000}).status_code==200

    body={'request_key':str(uuid.uuid4()),'lines':[{'product_id':1,'quantity':1}],'method':'cash'}

    assert client.post('/api/sales',headers=h,json=body).status_code==200

    body['method']='card'

    assert client.post('/api/sales',headers=h,json=body).status_code==409

    assert client.post('/api/logout',headers=h).status_code==200

    assert client.get('/api/products',headers=h).status_code==401





def test_staff_permissions_and_blocking():

    credentials={'login':'testadmin','password':'test-password-123'}

    client.post('/api/setup',json=credentials)

    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}

    staff={'login':'barista-'+uuid.uuid4().hex[:8],'password':'safe-password-123','role':'barista'}

    response=client.post('/api/users',headers=h,json=staff)

    assert response.status_code==200

    uid=response.json()['id']

    assert client.post('/api/users',headers=h,json=staff).status_code==409

    bh={'X-Token':client.post('/api/login',json=staff).json()['token']}

    assert client.get('/api/users',headers=bh).status_code==403

    assert client.post('/api/users',headers=bh,json=staff).status_code==403

    assert client.post('/api/users/'+str(uid)+'/state',headers=h,json={'active':False}).status_code==200

    assert client.get('/api/products',headers=bh).status_code==401

    assert client.post('/api/login',json=staff).status_code==401

    assert client.post('/api/users/'+str(uid)+'/state',headers=h,json={'active':True}).status_code==200

    bh={'X-Token':client.post('/api/login',json=staff).json()['token']}

    assert client.post('/api/shift',headers=bh,json={'amount':0}).status_code==200

    assert client.post('/api/users/'+str(uid)+'/state',headers=h,json={'active':False}).status_code==409

    me=client.get('/api/me',headers=h).json()

    assert client.post('/api/users/'+str(me['id'])+'/state',headers=h,json={'active':False}).status_code==409

    owner={**staff,'login':'owner-'+uuid.uuid4().hex[:8],'role':'owner'}

    assert client.post('/api/users',headers=h,json=owner).status_code==200

    oh={'X-Token':client.post('/api/login',json=owner).json()['token']}

    assert client.post('/api/shift',headers=oh,json={'amount':0}).status_code==403





def test_stock_posting_atomic_and_idempotent():

    credentials={'login':'testadmin','password':'test-password-123'}

    client.post('/api/setup',json=credentials)

    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}

    before=client.get('/api/products',headers=h).json()[0]['stock']

    body={'request_key':str(uuid.uuid4()),'kind':'receipt','reference':'Supplier invoice 1','lines':[{'product_id':1,'quantity':10,'unit_cost':12000}]}

    r=client.post('/api/stock/documents',headers=h,json=body)

    assert r.status_code==200

    assert client.post('/api/stock/documents',headers=h,json=body).json()==r.json()

    assert client.get('/api/products',headers=h).json()[0]['stock']==before+10

    body['lines'][0]['quantity']=11

    assert client.post('/api/stock/documents',headers=h,json=body).status_code==409

    body['request_key']=str(uuid.uuid4());body['kind']='writeoff';body['lines'][0]['quantity']=2;body['lines'][0]['unit_cost']=0

    assert client.post('/api/stock/documents',headers=h,json=body).status_code==200

    assert client.get('/api/products',headers=h).json()[0]['stock']==before+8

    body['request_key']=str(uuid.uuid4());body['lines'].append({'product_id':99999,'quantity':1,'unit_cost':0})

    assert client.post('/api/stock/documents',headers=h,json=body).status_code==404

    assert client.get('/api/products',headers=h).json()[0]['stock']==before+8

    body['lines']=[{'product_id':1,'quantity':100000,'unit_cost':0}]

    assert client.post('/api/stock/documents',headers=h,json=body).status_code==409

    assert client.get('/api/stock/movements',headers=h).json()[0]['document_id'] is not None





def test_recipe_sale_version_and_rollback():

    credentials={'login':'testadmin','password':'test-password-123'}

    client.post('/api/setup',json=credentials)

    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}

    client.post('/api/shift',headers=h,json={'amount':0})

    i=client.post('/api/ingredients',headers=h,json={'name':'Coffee '+uuid.uuid4().hex,'unit':'г','stock':100,'cost_per_unit':2}).json()['id']

    recipe={'lines':[{'ingredient_id':i,'quantity':18}]}

    assert client.post('/api/products/2/recipes',headers=h,json=recipe).json()['version']==1

    body={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':2,'quantity':2}]}

    assert client.post('/api/sales',headers=h,json=body).status_code==200

    assert client.post('/api/sales',headers=h,json=body).status_code==200

    def remaining(): return __import__('decimal').Decimal(next(r['stock'] for r in client.get('/api/ingredients',headers=h).json() if r['id']==i))

    assert remaining()==64

    recipe['lines'][0]['quantity']=30

    assert client.post('/api/products/2/recipes',headers=h,json=recipe).json()['version']==2

    body['request_key']=str(uuid.uuid4());body['lines'][0]['quantity']=3

    assert client.post('/api/sales',headers=h,json=body).status_code==409

    assert remaining()==64

    body['lines'][0]['quantity']=1

    assert client.post('/api/sales',headers=h,json=body).status_code==200

    assert remaining()==34



def test_returns_drafts_and_backups():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    client.post('/api/shift',headers=h,json={'amount':0})
    before=client.get('/api/shift/report',headers=h).json()['expected']
    sale=client.post('/api/sales',headers=h,json={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':6,'quantity':2}]}).json()
    stock=client.get('/api/products',headers=h).json()[-1]['stock']
    body={'request_key':str(uuid.uuid4()),'reason':'Test refund','lines':[{'product_id':6,'quantity':1}]}
    r=client.post('/api/sales/'+str(sale['id'])+'/returns',headers=h,json=body)
    assert r.status_code==200
    assert client.post('/api/sales/'+str(sale['id'])+'/returns',headers=h,json=body).json()==r.json()
    assert client.get('/api/products',headers=h).json()[-1]['stock']==stock
    assert client.get('/api/shift/report',headers=h).json()['expected']==before+sale['total']-r.json()['total']
    body['request_key']=str(uuid.uuid4());body['lines'][0]['quantity']=2
    assert client.post('/api/sales/'+str(sale['id'])+'/returns',headers=h,json=body).status_code==409
    assert client.post('/api/drafts',headers=h,json={'name':'Guest','lines':[{'product_id':1,'quantity':1}]}).status_code==200
    assert client.get('/api/drafts',headers=h).json()
    assert client.post('/api/backups',headers=h).json()['integrity']=='ok'


def test_menu_reports_and_control():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    product={'name':'New '+uuid.uuid4().hex,'category':'Test','price':12000}
    response=client.post('/api/products',headers=h,json=product)
    assert response.status_code==200
    pid=response.json()['id']
    assert client.post('/api/products',headers=h,json=product).status_code==409
    product['price']=15000
    assert client.post('/api/products/'+str(pid)+'/edit',headers=h,json=product).status_code==200
    assert next(p for p in client.get('/api/products',headers=h).json() if p['id']==pid)['price']==15000
    assert client.get('/api/reports/summary',headers=h).status_code==200
    assert 'issues' in client.get('/api/control',headers=h).json()


def test_mixed_payment_exact_total_and_retry():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    client.post('/api/shift',headers=h,json={'amount':0})
    before=client.get('/api/shift/report',headers=h).json()
    body={'request_key':str(uuid.uuid4()),'method':'mixed','lines':[{'product_id':6,'quantity':2}], 'payments':[{'method':'cash','amount':20000},{'method':'card','amount':24000}]}
    r=client.post('/api/sales',headers=h,json=body)
    assert r.status_code==200
    assert r.json()['total']==44000
    receipt=client.get('/api/sales/'+str(r.json()['id'])+'/details',headers=h).json()
    assert sorted((p['method'],p['amount']) for p in receipt['payments'])==[('card',24000),('cash',20000)]
    assert receipt['sale']['method']=='mixed'
    assert 'БЕЗ ФИСКАЛИЗАЦИИ' in receipt['fiscal_status']
    assert client.post('/api/sales',headers=h,json=body).json()==r.json()
    after=client.get('/api/shift/report',headers=h).json()
    assert after['cash']==before['cash']+20000
    assert after['card']==before['card']+24000
    body['payments'][0]['amount']=19999
    assert client.post('/api/sales',headers=h,json=body).status_code==409
    body['request_key']=str(uuid.uuid4())
    assert client.post('/api/sales',headers=h,json=body).status_code==422


def test_draft_publication_requires_all_lines_and_matching_units():
    from app import engine,text,json
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    iid=client.post('/api/ingredients',headers=h,json={'name':'Review '+uuid.uuid4().hex,'unit':'г','stock':100,'cost_per_unit':2}).json()['id']
    with engine.begin() as c:
        did=c.execute(text("INSERT INTO recipe_import_drafts(source_key,name,payload,status) VALUES (:k,'Review',:p,'REVIEW_REQUIRED')"),dict(k=str(uuid.uuid4()),p=json.dumps({'name':'Review','size':'','sheet':'Test','row':1,'lines':[{'name':'Coffee','source_quantity':'18 g'},{'name':'Other','source_quantity':'2 g'}],'instructions':''}))).lastrowid
    body={'product_id':1,'comment':'Checked source quantities','lines':[{'source_index':0,'ingredient_id':iid,'quantity':18,'unit':'г'}]}
    path='/api/imported/recipe-drafts/'+str(did)+'/publish'
    assert client.post(path,headers=h,json=body).status_code==422
    body['lines'].append({'source_index':1,'ingredient_id':iid,'quantity':2,'unit':'мл'})
    assert client.post(path,headers=h,json=body).status_code==422
    body['lines'][1]['unit']='г'
    response=client.post(path,headers=h,json=body)
    assert response.status_code==200
    assert client.post(path,headers=h,json=body).status_code==409
    with engine.connect() as c:
        assert c.execute(text('SELECT quantity FROM recipe_lines WHERE recipe_id=:r'),dict(r=response.json()['id'])).scalar()==20


def test_exact_recipe_cost_matches_specification():
    from app import engine,text
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    client.post('/api/shift',headers=h,json={'amount':0})
    recipe=[]
    for quantity,unit,cost in [(18,'г','129.8'),(200,'мл','8'),(1,'шт','590'),(1,'шт','208')]:
        iid=client.post('/api/ingredients',headers=h,json={'name':'Cost '+uuid.uuid4().hex,'unit':unit,'stock':1000,'cost_per_unit':0}).json()['id']
        with engine.begin() as c:c.execute(text('UPDATE ingredients SET cost_exact=:v WHERE id=:i'),dict(v=cost,i=iid))
        recipe.append({'ingredient_id':iid,'quantity':quantity})
    assert client.post('/api/products/3/recipes',headers=h,json={'lines':recipe}).status_code==200
    response=client.post('/api/sales',headers=h,json={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':3,'quantity':2}]})
    assert response.status_code==200
    with engine.connect() as c:
        assert c.execute(text('SELECT cost FROM sale_recipe_snapshots WHERE sale_id=:s'),dict(s=response.json()['id'])).scalar()==9468


def test_fractional_receipt_and_consumption():
    from decimal import Decimal
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    iid=client.post('/api/ingredients',headers=h,json={'name':'Fraction '+uuid.uuid4().hex,'unit':'г','stock':0,'cost_per_unit':0}).json()['id']
    body={'ingredient_id':iid,'request_key':str(uuid.uuid4()),'unit':'г','quantity':'10.125','total_cost':1000,'reference':'Supplier test'}
    r=client.post('/api/ingredients/receipts',headers=h,json=body)
    assert r.status_code==200
    assert client.post('/api/ingredients/receipts',headers=h,json=body).json()==r.json()
    assert client.post('/api/products/4/recipes',headers=h,json={'lines':[{'ingredient_id':iid,'quantity':'0.125'}]}).status_code==200
    client.post('/api/shift',headers=h,json={'amount':0})
    sale={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':4,'quantity':1}]}
    assert client.post('/api/sales',headers=h,json=sale).status_code==200
    row=next(i for i in client.get('/api/ingredients',headers=h).json() if i['id']==iid)
    assert Decimal(row['stock'])==Decimal('10')
    body['quantity']='9.5'
    assert client.post('/api/ingredients/receipts',headers=h,json=body).status_code==409
    body['request_key']=str(uuid.uuid4());body['unit']='мл'
    assert client.post('/api/ingredients/receipts',headers=h,json=body).status_code==422


def test_ingredient_writeoff_exact_cost_retry_and_failure():
    from decimal import Decimal
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    iid=client.post('/api/ingredients',headers=h,json={'name':'Writeoff '+uuid.uuid4().hex,'unit':'мл','stock':100,'cost_per_unit':8}).json()['id']
    body={'ingredient_id':iid,'request_key':str(uuid.uuid4()),'unit':'мл','quantity':'0.125','reason':'Пролив','comment':''}
    r=client.post('/api/ingredients/writeoffs',headers=h,json=body)
    assert r.status_code==200 and r.json()['cost']==1
    assert client.post('/api/ingredients/writeoffs',headers=h,json=body).json()==r.json()
    def stock():return Decimal(next(i['stock'] for i in client.get('/api/ingredients',headers=h).json() if i['id']==iid))
    assert stock()==Decimal('99.875')
    body['request_key']=str(uuid.uuid4());body['quantity']='100'
    assert client.post('/api/ingredients/writeoffs',headers=h,json=body).status_code==409
    assert stock()==Decimal('99.875')
    body['quantity']='1';body['reason']='Другое'
    assert client.post('/api/ingredients/writeoffs',headers=h,json=body).status_code==422
    assert any(d['kind']=='writeoff' and d['cost']==1 for d in client.get('/api/ingredients/documents',headers=h).json())


def test_zero_price_and_invalid_retry_payload():
    from app import engine,text
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    client.post('/api/shift',headers=h,json={'amount':0})
    with engine.begin() as c:
        pid=c.execute(text("INSERT INTO products(name,category,price,stock) VALUES ('Zero test','Test',0,10)")).lastrowid
    body={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':pid,'quantity':1}]}
    assert client.post('/api/sales',headers=h,json=body).status_code==422
    with engine.connect() as c:
        assert not c.execute(text('SELECT id FROM sales WHERE request_key=:k'),dict(k=body['request_key'])).first()
        assert c.execute(text('SELECT stock FROM products WHERE id=:p'),dict(p=pid)).scalar()==10
    body['lines'][0]['product_id']=6
    assert client.post('/api/sales',headers=h,json=body).status_code==200
    body['payments']=[{'method':'cash','amount':1}]
    assert client.post('/api/sales',headers=h,json=body).status_code==422


def test_menu_approval_controls_sale_and_details():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    h={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    product=client.post('/api/products',headers=h,json={'name':'Approval '+uuid.uuid4().hex,'category':'Test','price':1234}).json()['id']
    client.post('/api/stock/documents',headers=h,json={'request_key':str(uuid.uuid4()),'kind':'receipt','reference':'Test stock','lines':[{'product_id':product,'quantity':5,'unit_cost':100}]})
    client.post('/api/shift',headers=h,json={'amount':0})
    body={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':product,'quantity':1}]}
    assert client.post('/api/sales',headers=h,json=body).status_code==409
    assert client.post('/api/products/'+str(product)+'/approval',headers=h,json={'approved':True}).status_code==200
    sale=client.post('/api/sales',headers=h,json=body)
    assert sale.status_code==200
    details=client.get('/api/sales/'+str(sale.json()['id'])+'/details',headers=h).json()
    assert details['payments']==[{'method':'cash','amount':1234}]
    assert details['lines'][0]['quantity']==1
    assert client.post('/api/products/'+str(product)+'/approval',headers=h,json={'approved':False}).status_code==200
    # Retrying an already recorded sale stays idempotent after menu withdrawal.
    assert client.post('/api/sales',headers=h,json=body).json()==sale.json()


def test_current_shift_history_and_totals():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    admin={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    staff={'login':'shift-'+uuid.uuid4().hex[:8],'password':'screen-test-password','role':'barista'}
    assert client.post('/api/users',headers=admin,json=staff).status_code==200
    h={'X-Token':client.post('/api/login',json=staff).json()['token']}
    assert client.get('/api/sales?current_shift=true',headers=h).json()==[]
    client.post('/api/shift',headers=h,json={'amount':10000})
    sale=client.post('/api/sales',headers=h,json={'request_key':str(uuid.uuid4()),'method':'mixed','lines':[{'product_id':6,'quantity':1}],'payments':[{'method':'cash','amount':10000},{'method':'card','amount':12000}]})
    assert sale.status_code==200
    report=client.get('/api/shift/report',headers=h).json()
    assert (report['cash'],report['card'],report['net'],report['expected'],report['orders'])==(10000,12000,22000,20000,1)
    assert len(client.get('/api/sales?current_shift=true',headers=h).json())==1
    assert client.post('/api/shift/close',headers=h,json={'amount':20000}).status_code==200
    client.post('/api/shift',headers=h,json={'amount':0})
    assert client.get('/api/sales?current_shift=true',headers=h).json()==[]
    assert len(client.get('/api/sales',headers=h).json())==1


def test_all_role_access_matrix():
    credentials={'login':'testadmin','password':'test-password-123'}
    client.post('/api/setup',json=credentials)
    admin={'X-Token':client.post('/api/login',json=credentials).json()['token']}
    for role in ['admin','barista','owner','sysadmin']:
        account={'login':'matrix-'+role+'-'+uuid.uuid4().hex[:6],'password':'role-check-password','role':role}
        assert client.post('/api/users',headers=admin,json=account).status_code==200
        h={'X-Token':client.post('/api/login',json=account).json()['token']}
        for path in ['products','ingredients','recipes','stock/documents','stock/movements','ingredients/documents','drafts','imported/catalog','imported/recipe-drafts','shift','sales?current_shift=true']:
            assert client.get('/api/'+path,headers=h).status_code==200,(role,path)
        for path,allowed in [('users',role in ['admin','sysadmin']),('control',role in ['admin','sysadmin']),('reports/summary',role in ['admin','owner']),('imported/files',role in ['admin','sysadmin'])]:
            assert client.get('/api/'+path,headers=h).status_code==(200 if allowed else 403),(role,path)
        opened=client.post('/api/shift',headers=h,json={'amount':0})
        assert opened.status_code==(200 if role in ['admin','barista'] else 403)
        menu=client.post('/api/products/1/approval',headers=h,json={'approved':True})
        assert menu.status_code==(200 if role=='admin' else 403)
        assert client.post('/api/logout',headers=h).status_code==200
        assert client.get('/api/me',headers=h).status_code==401

def test_imported_menu_cashier_payment_readiness():
    from app import engine
    from sqlalchemy import text
    admin={'X-Token':client.post('/api/login',json={'login':'testadmin','password':'test-password-123'}).json()['token']}
    pid=client.post('/api/products',headers=admin,json={'name':'Imported QA '+uuid.uuid4().hex,'category':'QA','price':15000}).json()['id']
    client.post(f'/api/products/{pid}/approval',headers=admin,json={'approved':True})
    with engine.begin() as c:
        c.execute(text("INSERT INTO imported_catalog(kind,external_id,product_id) VALUES ('dish',:e,:p)"),dict(e=uuid.uuid4().hex,p=pid))
    account={'login':'payment-'+uuid.uuid4().hex[:8],'password':'payment-test-password','role':'barista'}
    client.post('/api/users',headers=admin,json=account)
    staff={'X-Token':client.post('/api/login',json=account).json()['token']}
    client.post('/api/shift',headers=staff,json={'amount':0})
    def product():return next(p for p in client.get('/api/products',headers=staff).json() if p['id']==pid)
    assert product()['sale_block_reason']
    body={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':pid,'quantity':1}]}
    assert client.post('/api/sales',headers=staff,json=body).status_code==409
    assert client.get('/api/sales?current_shift=true',headers=staff).json()==[]
    iid=client.post('/api/ingredients',headers=admin,json={'name':'Payment QA '+uuid.uuid4().hex,'unit':'г','stock':40,'cost_per_unit':2}).json()['id']
    assert client.post(f'/api/products/{pid}/recipes',headers=admin,json={'lines':[{'ingredient_id':iid,'quantity':'18'}]}).status_code==200
    assert product()['sale_block_reason']==''
    for method in ['cash','card']:
        body['method']=method;body['request_key']=str(uuid.uuid4())
        sale=client.post('/api/sales',headers=staff,json=body)
        assert sale.status_code==200,sale.text
        assert client.post('/api/sales',headers=staff,json=body).json()==sale.json()
    assert len(client.get('/api/sales?current_shift=true',headers=staff).json())==2
    report=client.get('/api/shift/report',headers=staff).json()
    assert (report['cash'],report['card'],report['net'])==(15000,15000,30000)
    body['request_key']=str(uuid.uuid4())
    assert client.post('/api/sales',headers=staff,json=body).status_code==409
    assert len(client.get('/api/sales?current_shift=true',headers=staff).json())==2
    with engine.connect() as c:
        assert c.execute(text('SELECT stock_exact FROM ingredients WHERE id=:i'),dict(i=iid)).scalar()=='4'

def test_ingredient_only_warehouse_ledger(monkeypatch):
    from app import engine
    from sqlalchemy import text
    import app as module
    import json
    admin={'X-Token':client.post('/api/login',json={'login':'testadmin','password':'test-password-123'}).json()['token']}
    iid=client.post('/api/ingredients',headers=admin,json={'name':'Warehouse '+uuid.uuid4().hex,'unit':'г','stock':0,'cost_per_unit':0}).json()['id']
    assert client.post('/api/ingredients/receipts',headers=admin,json={'request_key':str(uuid.uuid4()),'ingredient_id':iid,'quantity':'50','unit':'г','total_cost':5000,'reference':'QA warehouse receipt'}).status_code==200
    assert client.post('/api/ingredients/writeoffs',headers=admin,json={'request_key':str(uuid.uuid4()),'ingredient_id':iid,'quantity':'3','unit':'г','reason':'Брак','comment':''}).status_code==200
    pid=client.post('/api/products',headers=admin,json={'name':'Warehouse drink '+uuid.uuid4().hex,'category':'QA','price':10000}).json()['id']
    client.post(f'/api/products/{pid}/recipes',headers=admin,json={'lines':[{'ingredient_id':iid,'quantity':'7'}]})
    client.post(f'/api/products/{pid}/approval',headers=admin,json={'approved':True})
    account={'login':'warehouse-'+uuid.uuid4().hex[:7],'password':'warehouse-test-password','role':'barista'}
    client.post('/api/users',headers=admin,json=account)
    staff={'X-Token':client.post('/api/login',json=account).json()['token']}
    client.post('/api/shift',headers=staff,json={'amount':0})
    sale=client.post('/api/sales',headers=staff,json={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':pid,'quantity':1}]})
    assert sale.status_code==200
    ingredient=next(i for i in client.get('/api/ingredients',headers=staff).json() if i['id']==iid)
    assert ingredient['stock']=='40'
    movements=[m for m in client.get('/api/ingredients/movements',headers=staff).json() if m['name']==ingredient['name']]
    assert [m['quantity'] for m in movements]==['-7','-3','50']
    assert movements[0]['sale_id']==sale.json()['id']
    details=client.get('/api/sales/'+str(sale.json()['id'])+'/details',headers=staff).json()
    assert [(m['name'],m['quantity'],m['unit']) for m in details['ingredient_movements']]==[(ingredient['name'],'-7','г')]
    assert client.get('/api/sales/'+str(sale.json()['id'])+'/details').status_code==401
    assert client.get('/api/ingredients/movements').status_code==401
    actor=client.get('/api/me',headers=admin).json()['id']
    with engine.begin() as c:
        for kind in ['opening','opening_product']:
            payload={'name':'Source '+kind,'quantity':'2','unit':'шт','kind':kind}
            c.execute(text('INSERT INTO source_data_imports(source_key,actor_id,created,payload) VALUES (:k,:a,:d,:p)'),dict(k='opening:test:'+uuid.uuid4().hex,a=actor,d='2026-11-29T00:00:00',p=json.dumps(payload)))
    docs=client.get('/api/ingredients/documents',headers=staff).json()
    assert any(d['name']=='Source opening' for d in docs)
    assert not any(d['name']=='Source opening_product' for d in docs)
    monkeypatch.setattr(module,'HOSTED',True)
    assert client.post('/api/stock/documents',headers=staff,json={'request_key':str(uuid.uuid4()),'kind':'receipt','reference':'QA blocked menu stock','lines':[{'product_id':pid,'quantity':1,'unit_cost':1}]}).status_code==409


def test_admin_menu_groups_visibility_archive_and_retry():
    admin={'X-Token':client.post('/api/login',json={'login':'testadmin','password':'test-password-123'}).json()['token']}
    group='Group '+uuid.uuid4().hex[:7]
    def manage(**values):
        body={'request_key':str(uuid.uuid4()),**values}
        response=client.post('/api/menu/manage',headers=admin,json=body)
        assert response.status_code==200,response.text
        assert client.post('/api/menu/manage',headers=admin,json=body).json()==response.json()
        return body
    manage(action='group_save',name=group)
    pid=client.post('/api/products',headers=admin,json={'name':'Group drink '+uuid.uuid4().hex,'category':group,'price':12345}).json()['id']
    client.post(f'/api/products/{pid}/approval',headers=admin,json={'approved':True})
    account={'login':'groups-'+uuid.uuid4().hex[:7],'password':'group-test-password','role':'barista'}
    client.post('/api/users',headers=admin,json=account)
    staff={'X-Token':client.post('/api/login',json=account).json()['token']}
    client.post('/api/shift',headers=staff,json={'amount':0})
    manage(action='group_visibility',group=group,hidden=True)
    product=next(p for p in client.get('/api/products',headers=staff).json() if p['id']==pid)
    assert product['approved']==0 and product['menu_approved']==1 and product['group_hidden']
    sale={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':pid,'quantity':1}]}
    blocked=client.post('/api/sales',headers=staff,json=sale)
    assert blocked.status_code==409 and 'скрыта' in blocked.json()['detail']
    renamed=group+' renamed'
    manage(action='group_save',group=group,name=renamed)
    assert next(g for g in client.get('/api/menu/groups',headers=admin).json() if g['name']==renamed)['hidden']
    manage(action='group_visibility',group=renamed,hidden=False)
    assert next(p for p in client.get('/api/products',headers=staff).json() if p['id']==pid)['approved']==1
    body=manage(action='archive',product_id=pid)
    assert next(p for p in client.get('/api/products',headers=staff).json() if p['id']==pid)['archived']
    assert client.post('/api/sales',headers=staff,json=sale).status_code==409
    assert client.post('/api/menu/manage',headers=staff,json=body).status_code==403
    body['action']='restore'
    assert client.post('/api/menu/manage',headers=admin,json=body).status_code==409
    manage(action='restore',product_id=pid)
    assert next(p for p in client.get('/api/products',headers=staff).json() if p['id']==pid)['approved']==1
    assert client.get('/api/menu/groups',headers=staff).status_code==403
    assert client.post('/api/menu/manage',headers=admin,json={'request_key':str(uuid.uuid4()),'action':'group_save','name':renamed}).status_code==409


def test_warehouse_sections_cost_snapshots_and_moscow_day():
    from app import engine,text
    from datetime import datetime
    from zoneinfo import ZoneInfo
    admin={'X-Token':client.post('/api/login',json={'login':'testadmin','password':'test-password-123'}).json()['token']}
    account={'login':'overview-'+uuid.uuid4().hex[:7],'password':'overview-test-password','role':'barista'}
    client.post('/api/users',headers=admin,json=account)
    staff={'X-Token':client.post('/api/login',json=account).json()['token']}
    client.post('/api/shift',headers=staff,json={'amount':0})
    pid=client.post('/api/products',headers=admin,json={'name':'Pastry '+uuid.uuid4().hex,'category':'Bakery','price':15000}).json()['id']
    client.post(f'/api/products/{pid}/approval',headers=admin,json={'approved':True})
    receipt={'request_key':str(uuid.uuid4()),'kind':'receipt','reference':'Bakery invoice','lines':[{'product_id':pid,'quantity':10,'unit_cost':3333}]}
    assert client.post('/api/stock/documents',headers=admin,json=receipt).status_code==200
    body={'request_key':str(uuid.uuid4()),'method':'card','lines':[{'product_id':pid,'quantity':2}]}
    sale=client.post('/api/sales',headers=staff,json=body).json()
    assert client.post('/api/sales',headers=staff,json=body).json()==sale
    # A later receipt price must not rewrite the cost of the preceding sale.
    receipt['request_key']=str(uuid.uuid4());receipt['lines'][0]['unit_cost']=9000;receipt['lines'][0]['quantity']=1
    client.post('/api/stock/documents',headers=admin,json=receipt)
    iid=client.post('/api/ingredients',headers=admin,json={'name':'Raw '+uuid.uuid4().hex,'unit':'г','stock':100,'cost_per_unit':10}).json()['id']
    drink=client.post('/api/products',headers=admin,json={'name':'Drink '+uuid.uuid4().hex,'category':'Drinks','price':20000}).json()['id']
    client.post(f'/api/products/{drink}/approval',headers=admin,json={'approved':True})
    client.post(f'/api/products/{drink}/recipes',headers=admin,json={'lines':[{'ingredient_id':iid,'quantity':'7.5'}]})
    rs=client.post('/api/sales',headers=staff,json={'request_key':str(uuid.uuid4()),'method':'cash','lines':[{'product_id':drink,'quantity':1}]}).json()
    day=datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
    response=client.get('/api/warehouse/overview?day='+day,headers=admin)
    assert response.status_code==200,response.text
    d=response.json();ready=next(r for r in d['goods_sales'] if r['sale_id']==sale['id'])
    assert (ready['quantity'],ready['cost'],ready['revenue'],ready['difference'])==(2,6666,30000,23334)
    prepared=next(r for r in d['recipe_sales'] if r['sale_id']==rs['id'])
    assert prepared['cost']==75 and prepared['revenue']==20000
    assert next(r for r in d['consumption'] if r['sale_id']==rs['id'])['quantity']=='-7.5'
    assert next(r for r in d['goods'] if r['name']==ready['name'])['quantity']=='9'
    assert not any(r['name']==prepared['name'] for r in d['goods'])
    assert client.get('/api/warehouse/overview').status_code==401
    assert client.get('/api/warehouse/overview?day=invalid',headers=admin).status_code==422
    # UTC 21:30 belongs to the next calendar day in Moscow.
    with engine.begin() as c:c.execute(text('UPDATE sales SET created=:d WHERE id=:s'),dict(d='2026-11-30T21:30:00+00:00',s=sale['id']))
    nextday=client.get('/api/warehouse/overview?day=2026-12-01',headers=admin).json()
    assert any(r['sale_id']==sale['id'] for r in nextday['goods_sales'])
    previous=client.get('/api/warehouse/overview?day=2026-11-30',headers=admin).json()
    assert not any(r['sale_id']==sale['id'] for r in previous['goods_sales'])
