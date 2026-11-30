"""Checks the deployed TEST copy via HTTPS using Windows' native TLS client."""
import json,subprocess,uuid,secrets
from pathlib import Path
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1];BASE='https://cuffehub.vercel.app'
accounts=json.loads((ROOT/'data/vercel-test-access.json').read_text(encoding='utf8'))
def request(path,body=None,token=None):
    config=['silent','show-error','connect-timeout = 10','max-time = 40','url = '+json.dumps(BASE+'/api/'+path),'write-out = "\\n%{http_code}"']
    if token:config+=['header = '+json.dumps('X-Token: '+token)]
    if body is not None:
        file=ROOT/'data/cloud-request.json';file.write_text(json.dumps(body),encoding='utf8')
        config+=['request = "POST"','header = "Content-Type: application/json"','data-binary = '+json.dumps('@'+file.as_posix())]
    r=subprocess.run(['curl.exe','--config','-'],input='\n'.join(config),capture_output=True,text=True,encoding='utf8')
    if r.returncode:raise RuntimeError(r.stderr)
    payload,status=r.stdout.rsplit('\n',1)
    try:payload=json.loads(payload)
    except ValueError:payload=payload[:300]
    return int(status),payload
def ok(path,body=None,token=None):
    status,data=request(path,body,token);assert status==200,(path,status,data);return data
def login(a):return ok('login',{k:a[k] for k in ['login','password']})['token']
assert ok('status')['mode']=='CAFE_TEST'
admin=login(accounts[0]);test={'login':'qa-'+uuid.uuid4().hex[:8],'password':secrets.token_urlsafe(18),'role':'barista'}
uid=ok('users',test,admin)['id'];staff=login(test)
for path in ['products','ingredients','recipes','stock/documents','stock/movements','ingredients/documents','imported/recipe-drafts','reports/summary','control']:
    data=ok(path,token=admin);print('Verified',path,flush=True)
assert len(ok('recipes',token=staff))==48
def coffee_stock():return Decimal(next(i['stock'] for i in ok('ingredients',token=staff) if i['name']=='Кофе ОЗОН'))
before=coffee_stock();ok('shift',{'amount':1000},staff)
for method in ['cash','card','mixed']:
    body=dict(request_key=str(uuid.uuid4()),method=method,lines=[dict(product_id=1,quantity=1)])
    if method=='mixed':body['payments']=[dict(method='cash',amount=5000),dict(method='card',amount=10000)]
    sale=ok('sales',body,staff);assert ok('sales',body,staff)==sale
    details=ok('sales/'+str(sale['id'])+'/details',token=staff);assert sum(p['amount'] for p in details['payments'])==15000
    print('Verified payment',method,'and repeat protection',flush=True)
assert coffee_stock()==before-Decimal(27)
snapshot=ok('ingredients',token=staff)
assert request('sales',dict(request_key=str(uuid.uuid4()),method='cash',lines=[dict(product_id=236,quantity=1)]),staff)[0]==409
assert snapshot==ok('ingredients',token=staff)
report=ok('shift/report',token=staff);assert (report['cash'],report['card'],report['net'],report['expected'],report['orders'])==(20000,25000,45000,21000,3)
assert len(ok('sales?current_shift=true',token=staff))==3
ok('shift/close',{'amount':report['expected']},staff)
assert request('products')[0]==401
assert request('setup',dict(login='outside',password='outside-password'))[0]==403
assert request('products/1/approval',{'approved':False},staff)[0]==403
assert request('backups',{},admin)[0]==501
ok('users/'+str(uid)+'/state',{'active':False},admin)
ok('logout',{},admin)
result=dict(status='passed',url=BASE,recipes=48,payments=['cash','card','mixed'],idempotency=True,exact_writeoff=True,rollback=True,shift_closed=True,roles=True)
(ROOT/'data/cloud-verification.json').write_text(json.dumps(result,indent=2),encoding='utf8')
print('Cloud test passed')
