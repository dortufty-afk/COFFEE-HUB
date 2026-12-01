import os, secrets, hashlib, hmac
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ConfigDict, field_validator
from sqlalchemy import text as sql_text, inspect
try:
    from backend.database import build_engine, statement, columns, insert_record
except ImportError:
    from database import build_engine, statement, columns, insert_record

ROOT = Path(__file__).resolve().parents[1]
DATA=Path(os.getenv('COFFEE_DATA_DIR', '/tmp/coffee-hub' if os.getenv('VERCEL') else str(ROOT/'data')))
DATA.mkdir(parents=True,exist_ok=True)
active_file=DATA/'active_database.txt'
active_name=active_file.read_text().strip() if active_file.exists() else 'local.db'
if active_name not in ['local.db','coffee.db']: raise RuntimeError('Invalid active database')
database_url=os.getenv('DATABASE_URL', 'sqlite:///' + str(DATA/active_name))
if os.getenv('VERCEL') and not database_url.startswith(('postgres://','postgresql://','postgresql+psycopg2://')): raise RuntimeError('A persistent PostgreSQL DATABASE_URL is required on Vercel')
engine=build_engine(database_url)
HOSTED=engine.dialect.name=='postgresql'
if HOSTED:
    from backend.cloud_seed import initialize_cloud
    initialize_cloud(engine)
def text(sql):return statement(sql,HOSTED)
app = FastAPI(title='Sozidatel Coffee Hub', version='0.1.0')
def now(): return datetime.now(timezone.utc).isoformat()
def password(value, salt): return hashlib.scrypt(value.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
if not HOSTED:
    with engine.begin() as c:
        for ddl in [
            'CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, login TEXT UNIQUE, salt TEXT, password TEXT, role TEXT)',
            'CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER, created TEXT)',
            'CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY, name TEXT, category TEXT, price INTEGER, stock INTEGER)',
            'CREATE TABLE IF NOT EXISTS shifts (id INTEGER PRIMARY KEY, user_id INTEGER, opened TEXT, closed TEXT, opening INTEGER, actual INTEGER)',
            'CREATE TABLE IF NOT EXISTS sales (id INTEGER PRIMARY KEY, request_key TEXT UNIQUE, user_id INTEGER, shift_id INTEGER, total INTEGER, method TEXT, created TEXT)',
            'CREATE TABLE IF NOT EXISTS sale_lines (sale_id INTEGER, product_id INTEGER, quantity INTEGER, price INTEGER)',
            'CREATE TABLE IF NOT EXISTS movements (id INTEGER PRIMARY KEY, product_id INTEGER, quantity INTEGER, sale_id INTEGER, created TEXT)',
            'CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, user_id INTEGER, action TEXT, created TEXT)']:
            c.execute(text(ddl))
        if 'active' not in columns(c,'users'):
            c.execute(text('ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1'))
        if not HOSTED and not c.execute(text('SELECT count(*) FROM products')).scalar():
            for name,cat,price in [('Эспрессо','Кофе',15000),('Капучино','Кофе',23000),('Латте','Кофе',26000),('Фильтр кофе','Кофе',19000),('Чай','Напитки',18000),('Круассан','Выпечка',22000)]:
                c.execute(text('INSERT INTO products(name,category,price,stock) VALUES (:n,:c,:p,100)'),dict(n=name,c=cat,p=price))
    
class Credentials(BaseModel):
    login: str = Field(min_length=3,max_length=80)
    password: str = Field(min_length=10,max_length=128)
class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True)
class Opening(StrictModel):
    amount: int = Field(ge=0,le=100000000)
class Line(StrictModel):
    product_id: int
    quantity: int = Field(ge=1,le=100)
class Payment(StrictModel):
    method: Literal['cash','card']
    amount: int = Field(ge=1,le=100000000)
class Sale(StrictModel):
    request_key: str = Field(min_length=16,max_length=100)
    lines: list[Line] = Field(min_length=1,max_length=100)
    method: str
    payments: list[Payment] = Field(default_factory=list,max_length=2)
def user(token):
    with engine.connect() as c:
        row=c.execute(text('SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id WHERE u.active=1 AND s.token=:t AND s.created>:cutoff'),dict(t=token,cutoff=datetime.fromtimestamp(datetime.now(timezone.utc).timestamp()-43200,timezone.utc).isoformat())).mappings().first()
    if not row: raise HTTPException(401,'Войдите в систему')
    return row
def audit(c,uid,action): c.execute(text('INSERT INTO audit(user_id,action,created) VALUES (:u,:a,:t)'),dict(u=uid,a=action,t=now()))
@app.post('/api/setup')
def setup(body: Credentials):
    if HOSTED or os.getenv('COFFEE_PUBLIC_TEST')=='1': raise HTTPException(403,'Публичная регистрация отключена')
    with engine.begin() as c:
        if c.execute(text('SELECT count(*) FROM users')).scalar(): raise HTTPException(409,'Первичная настройка уже выполнена')
        salt=secrets.token_hex(16)
        c.execute(text('INSERT INTO users(login,salt,password,role) VALUES (:l,:s,:p,\'admin\')'),dict(l=body.login,s=salt,p=password(body.password,salt)))
    return {'ok':True}
@app.get('/api/status')
def status():
    with engine.connect() as c: return {'setup_required':not bool(c.execute(text('SELECT count(*) FROM users')).scalar()),'mode':'CAFE_TEST' if HOSTED or os.getenv('COFFEE_PUBLIC_TEST')=='1' else 'IMPORT_REVIEW' if active_name=='coffee.db' else 'LOCAL_DEV'}
@app.post('/api/login')
def login(body: Credentials):
    with engine.begin() as c:
        u=c.execute(text('SELECT * FROM users WHERE login=:l'),dict(l=body.login)).mappings().first()
        if not u or not u['active'] or not hmac.compare_digest(password(body.password,u['salt']),u['password']): raise HTTPException(401,'Неверный логин или пароль')
        token=secrets.token_urlsafe(32)
        c.execute(text('INSERT INTO sessions VALUES (:t,:u,:d)'),dict(t=token,u=u['id'],d=now()))
    return {'token':token,'role':u['role']}
@app.get('/api/products')
def products(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        reason='Не опубликована техкарта. Администратору нужно проверить состав в разделе «Техкарты».'
        rows=list(c.execute(text("SELECT p.*,CASE WHEN r.product_id IS NOT NULL THEN 1 ELSE 0 END AS has_recipe,CASE WHEN ic.product_id IS NOT NULL AND r.product_id IS NULL AND m.product_id IS NULL THEN :reason ELSE '' END AS sale_block_reason FROM products p LEFT JOIN (SELECT DISTINCT product_id FROM imported_catalog WHERE kind='dish') ic ON ic.product_id=p.id LEFT JOIN (SELECT DISTINCT product_id FROM recipes) r ON r.product_id=p.id LEFT JOIN product_inventory_modes m ON m.product_id=p.id AND m.mode='piece' ORDER BY p.id"),dict(reason=reason)).mappings())
        settings=menu_settings(c)
        result=[]
        for row in rows:
            item=dict(row);item['menu_approved']=item['approved'];item['archived']=item['id'] in settings['archived'];item['group_hidden']=item['category'] in settings['hidden_groups']
            item['approved']=int(bool(item['approved']) and not item['archived'] and not item['group_hidden'])
            result.append(item)
        return result


@app.get('/api/shift')
def shift(x_token: str = Header(default='')):
    u=user(x_token)
    with engine.connect() as c: return c.execute(text('SELECT * FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).mappings().first()
@app.post('/api/shift')
def open_shift(body: Opening,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права работы со сменой')
    with engine.begin() as c:
        c.execute(text('UPDATE shifts SET opening=opening WHERE user_id=:u'),dict(u=u['id']))
        if c.execute(text('SELECT id FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).first(): raise HTTPException(409,'Смена уже открыта')
        c.execute(text('INSERT INTO shifts(user_id,opened,opening) VALUES (:u,:t,:a)'),dict(u=u['id'],t=now(),a=body.amount)); audit(c,u['id'],'Открытие рабочей смены')
    return {'ok':True}
@app.post('/api/sales')
def sell(body: Sale,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права продажи')
    if body.method not in ['cash','card','mixed']: raise HTTPException(422,'Неизвестный способ оплаты')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT id,total FROM sales WHERE request_key=:k'),dict(k=body.request_key)).mappings().first()
        if old:
            previous=c.execute(text('SELECT user_id,method FROM sales WHERE id=:i'),dict(i=old['id'])).mappings().one()
            previous_lines=dict(c.execute(text('SELECT product_id,quantity FROM sale_lines WHERE sale_id=:i'),dict(i=old['id'])).all())
            requested={}
            for line in body.lines: requested[line.product_id]=requested.get(line.product_id,0)+line.quantity
            if previous['user_id']!=u['id'] or previous['method']!=body.method or previous_lines!=requested:
                raise HTTPException(409,'Ключ операции уже использован для другого заказа')
            prior_payments=dict(c.execute(text('SELECT method,amount FROM sale_payments WHERE sale_id=:s'),dict(s=old['id'])).all())
            requested_payments={p.method:p.amount for p in body.payments}
            if body.method!='mixed' and body.payments: raise HTTPException(422,'Разбивка оплат допустима только для смешанной оплаты')
            if body.method=='mixed' and (len(body.payments)!=2 or len(requested_payments)!=2 or prior_payments!=requested_payments): raise HTTPException(409,'Ключ уже использован для другого распределения оплат')
            return dict(old)
        shift=c.execute(text('SELECT id FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).scalar()
        if not shift: raise HTTPException(409,'Сначала откройте смену')
        quantities={}
        for line in body.lines: quantities[line.product_id]=quantities.get(line.product_id,0)+line.quantity
        settings=menu_settings(c)
        rows=[]; total=0
        for pid,qty in quantities.items():
            p=c.execute(text('SELECT * FROM products WHERE id=:p'),dict(p=pid)).mappings().first()
            if not p: raise HTTPException(409,'Товар не найден')
            if pid in settings['archived'] or p['category'] in settings['hidden_groups']: raise HTTPException(409,'Позиция или группа скрыта из меню')
            imported=c.execute(text("SELECT external_id FROM imported_catalog WHERE kind='dish' AND product_id=:p"),dict(p=pid)).first()
            if imported and not recipe_for(c,pid) and not piece_inventory(c,pid): raise HTTPException(409,p['name']+': не опубликована техкарта. Администратору нужно проверить состав в разделе «Техкарты». Продажа не проведена.')
            if not recipe_for(c,pid) and p['stock']<qty: raise HTTPException(409,'Товар отсутствует или недостаточно остатка')
            if not p['approved']: raise HTTPException(409,'Позиция не утверждена руководством для продажи')
            if p['price']<=0: raise HTTPException(422,'У товара не задана положительная цена продажи')
            rows.append((p,qty)); total+=p['price']*qty
        if body.method=='mixed':
            if len(body.payments)!=2 or {p.method for p in body.payments}!={'cash','card'} or sum(p.amount for p in body.payments)!=total: raise HTTPException(422,'Сумма наличных и карты должна равняться сумме заказа')
            payments=body.payments
        else:
            if body.payments: raise HTTPException(422,'Разбивка оплат допустима только для смешанной оплаты')
            payments=[Payment(method=body.method,amount=total)]
        result=insert_record(c,text('INSERT INTO sales(request_key,user_id,shift_id,total,method,created) VALUES (:k,:u,:s,:t,:m,:d)'),dict(k=body.request_key,u=u['id'],s=shift,t=total,m=body.method,d=now()))
        sid=result.lastrowid
        for payment in payments: c.execute(text('INSERT INTO sale_payments VALUES (:s,:m,:a)'),dict(s=sid,m=payment.method,a=payment.amount))
        for p,q in rows:
            c.execute(text('INSERT INTO sale_lines VALUES (:s,:p,:q,:v)'),dict(s=sid,p=p['id'],q=q,v=p['price']))
            recipe=recipe_for(c,p['id'])
            if recipe:
                cost=0
                for ingredient in c.execute(text('SELECT l.ingredient_id,i.name,i.unit,COALESCE(l.quantity_exact,l.quantity) AS quantity,COALESCE(i.stock_exact,i.stock) AS stock,i.cost_per_unit,i.cost_exact FROM recipe_lines l JOIN ingredients i ON i.id=l.ingredient_id WHERE l.recipe_id=:r'),dict(r=recipe['id'])).mappings().all():
                    needed=Decimal(ingredient['quantity'])*q
                    if Decimal(ingredient['stock'])<needed: raise HTTPException(409,'Недостаточно ингредиента «'+ingredient['name']+'»: нужно '+str(needed)+' '+ingredient['unit']+', остаток '+str(ingredient['stock'])+'. Продажа не проведена.')
                    cost+=Decimal(needed)*Decimal(ingredient['cost_exact'] if ingredient['cost_exact'] is not None else ingredient['cost_per_unit'])
                    c.execute(text('UPDATE ingredients SET stock_exact=:v WHERE id=:i'),dict(v=str(Decimal(ingredient['stock'])-needed),i=ingredient['ingredient_id']))
                    c.execute(text('INSERT INTO ingredient_movements(ingredient_id,quantity,quantity_exact,sale_id,recipe_id,created) VALUES (:i,0,:q,:s,:r,:d)'),dict(i=ingredient['ingredient_id'],q=str(-needed),s=sid,r=recipe['id'],d=now()))
                c.execute(text('INSERT INTO sale_recipe_snapshots VALUES (:s,:p,:r,:c)'),dict(s=sid,p=p['id'],r=recipe['id'],c=int((Decimal(cost)/q).quantize(Decimal('1'),rounding=ROUND_HALF_UP))*q))
            else:
                unit_cost,cost_source=ready_product_costs(c).get(p['id'],(None,'unknown'))
                cost_payload=json.dumps(dict(total_cost=None if unit_cost is None else cents(unit_cost*q),unit_cost=None if unit_cost is None else str(unit_cost),source=cost_source))
                c.execute(text('INSERT INTO source_data_imports(source_key,actor_id,created,payload) VALUES (:k,:u,:d,:p)'),dict(k=f'sale:cost:{sid}:{p["id"]}',u=u['id'],d=now(),p=cost_payload))
                c.execute(text('UPDATE products SET stock=stock-:q WHERE id=:p'),dict(q=q,p=p['id']))
                c.execute(text('INSERT INTO movements(product_id,quantity,sale_id,created) VALUES (:p,:q,:s,:d)'),dict(p=p['id'],q=-q,s=sid,d=now()))
        audit(c,u['id'],f'Продажа {sid}; способ оплаты {body.method}')
    return {'id':sid,'total':total}
@app.get('/api/sales')
def history(current_shift: bool = False,x_token: str = Header(default='')):
    u=user(x_token)
    with engine.connect() as c:
        return list(c.execute(text('SELECT * FROM sales WHERE (:admin=1 OR user_id=:u) AND (:current=0 OR shift_id IN (SELECT id FROM shifts WHERE user_id=:u AND closed IS NULL)) ORDER BY id DESC LIMIT 100'),dict(admin=int(u['role'] in ['admin','owner']),u=u['id'],current=int(current_shift))).mappings())
@app.get('/')
def index(): return FileResponse(ROOT/'apps/web/index.html')

class Closing(StrictModel):
    amount: int = Field(ge=0,le=100000000)
    comment: str = Field(default='',max_length=1000)

@app.get('/api/shift/report')
def shift_report(x_token: str = Header(default='')):
    u=user(x_token)
    with engine.connect() as c:
        shift=c.execute(text('SELECT * FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).mappings().first()
        if not shift: raise HTTPException(409,'Нет открытой смены')
        totals=dict(c.execute(text('SELECT p.method,SUM(p.amount) FROM sale_payments p JOIN sales s ON s.id=p.sale_id WHERE s.shift_id=:s GROUP BY p.method'),dict(s=shift['id'])).all())
        refunded=c.execute(text("SELECT COALESCE(SUM(r.total),0) FROM returns r JOIN sales s ON s.id=r.sale_id WHERE r.shift_id=:s AND s.method='cash'"),dict(s=shift['id'])).scalar()
        card_refunds=c.execute(text("SELECT COALESCE(SUM(r.total),0) FROM returns r JOIN sales s ON s.id=r.sale_id WHERE r.shift_id=:s AND s.method='card'"),dict(s=shift['id'])).scalar()
        orders=c.execute(text('SELECT COUNT(*) FROM sales WHERE shift_id=:s'),dict(s=shift['id'])).scalar()
        return dict(orders=orders,card_refunds=card_refunds,net=totals.get('cash',0)+totals.get('card',0)-refunded-card_refunds,cash_refunds=refunded,shift_id=shift['id'],opening=shift['opening'],cash=totals.get('cash',0),card=totals.get('card',0),expected=shift['opening']+totals.get('cash',0)-refunded)

@app.post('/api/shift/close')
def close_shift(body: Closing,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права работы со сменой')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        shift=c.execute(text('SELECT * FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).mappings().first()
        if not shift: raise HTTPException(409,'Нет открытой смены')
        cash=c.execute(text("SELECT COALESCE(SUM(p.amount),0) FROM sale_payments p JOIN sales s ON s.id=p.sale_id WHERE s.shift_id=:s AND p.method='cash'"),dict(s=shift['id'])).scalar()
        refunded=c.execute(text("SELECT COALESCE(SUM(r.total),0) FROM returns r JOIN sales s ON s.id=r.sale_id WHERE r.shift_id=:s AND s.method='cash'"),dict(s=shift['id'])).scalar()
        expected=shift['opening']+cash-refunded
        if body.amount!=expected and not body.comment.strip(): raise HTTPException(422,'При расхождении укажите комментарий')
        c.execute(text('UPDATE shifts SET closed=:t,actual=:a WHERE id=:s'),dict(t=now(),a=body.amount,s=shift['id']))
        audit(c,u['id'],f"Закрытие смены {shift['id']}; ожидалось {expected}; факт {body.amount}; {body.comment}")
    return dict(expected=expected,actual=body.amount,difference=body.amount-expected)

@app.post('/api/logout')
def logout(x_token: str = Header(default='')):
    with engine.begin() as c: c.execute(text('DELETE FROM sessions WHERE token=:t'),dict(t=x_token))
    return {'ok':True}

from typing import Literal
class NewUser(Credentials):
    role: Literal['barista','admin','owner','sysadmin']
class UserState(StrictModel):
    active: bool

def administrator(token):
    u=user(token)
    if u['role'] not in ['admin','sysadmin']: raise HTTPException(403,'Требуются права администратора')
    return u

@app.get('/api/me')
def me(x_token: str = Header(default='')):
    u=user(x_token)
    return {'id':u['id'],'login':u['login'],'role':u['role']}

@app.get('/api/users')
def users(x_token: str = Header(default='')):
    administrator(x_token)
    with engine.connect() as c: return list(c.execute(text('SELECT id,login,role,active FROM users ORDER BY id')).mappings())

@app.post('/api/users')
def create_user(body: NewUser,x_token: str = Header(default='')):
    u=administrator(x_token)
    if not body.login.strip() or body.login!=body.login.strip(): raise HTTPException(422,'Логин не должен содержать пробелы по краям')
    with engine.begin() as c:
        c.execute(text('UPDATE users SET active=active WHERE id=:u'),dict(u=u['id']))
        if c.execute(text('SELECT id FROM users WHERE lower(login)=lower(:l)'),dict(l=body.login)).first(): raise HTTPException(409,'Логин уже занят')
        salt=secrets.token_hex(16)
        result=insert_record(c,text('INSERT INTO users(login,salt,password,role,active) VALUES (:l,:s,:p,:r,1)'),dict(l=body.login,s=salt,p=password(body.password,salt),r=body.role))
        audit(c,u['id'],f'Создание сотрудника {result.lastrowid}, роль {body.role}')
    return {'id':result.lastrowid}

@app.post('/api/users/{uid}/state')
def user_state(uid: int,body: UserState,x_token: str = Header(default='')):
    u=administrator(x_token)
    if uid==u['id']: raise HTTPException(409,'Нельзя заблокировать собственную учётную запись')
    with engine.begin() as c:
        c.execute(text('UPDATE users SET active=active WHERE id=:u'),dict(u=u['id']))
        if not c.execute(text('SELECT id FROM users WHERE id=:u'),dict(u=uid)).first(): raise HTTPException(404,'Сотрудник не найден')
        if not body.active and c.execute(text('SELECT id FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=uid)).first(): raise HTTPException(409,'Сначала закройте рабочую смену сотрудника')
        c.execute(text('UPDATE users SET active=:a WHERE id=:u'),dict(a=int(body.active),u=uid))
        c.execute(text('DELETE FROM sessions WHERE user_id=:u'),dict(u=uid))
        audit(c,u['id'],f'Изменение доступа сотрудника {uid}: {body.active}')
    return {'ok':True}

# Separate documents retain receipt prices and write-off reasons without rewriting sales.
if not HOSTED:
    with engine.begin() as c:
        if 'document_id' not in columns(c,'movements'):
            c.execute(text('ALTER TABLE movements ADD COLUMN document_id INTEGER'))
        c.execute(text('CREATE TABLE IF NOT EXISTS stock_documents (id INTEGER PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL, reference TEXT NOT NULL, created TEXT NOT NULL)'))
        c.execute(text('CREATE TABLE IF NOT EXISTS stock_document_lines (document_id INTEGER NOT NULL, product_id INTEGER NOT NULL, quantity INTEGER NOT NULL, unit_cost INTEGER NOT NULL)'))
    
class StockLine(StrictModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1,le=100000)
    unit_cost: int = Field(ge=0,le=100000000)
class StockDocument(StrictModel):
    request_key: str = Field(min_length=16,max_length=100)
    kind: Literal['receipt','writeoff']
    reference: str = Field(min_length=3,max_length=500)
    lines: list[StockLine] = Field(min_length=1,max_length=100)

@app.post('/api/stock/documents')
def post_stock(body: StockDocument,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права складских операций')
    if HOSTED: raise HTTPException(409,'Приход и списания оформляются только по ингредиентам в разделе «Склад»')
    if len(body.reference.strip())<3: raise HTTPException(422,'Укажите поставщика и номер накладной или причину списания')
    ids=[line.product_id for line in body.lines]
    if len(ids)!=len(set(ids)): raise HTTPException(422,'Объедините повторяющиеся товары в одну строку')
    if body.kind=='writeoff' and any(line.unit_cost for line in body.lines): raise HTTPException(422,'Стоимость вручную задаётся только для прихода')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT * FROM stock_documents WHERE request_key=:k'),dict(k=body.request_key)).mappings().first()
        if old:
            previous=sorted(tuple(r) for r in c.execute(text('SELECT product_id,quantity,unit_cost FROM stock_document_lines WHERE document_id=:d'),dict(d=old['id'])))
            requested=sorted((l.product_id,l.quantity,l.unit_cost) for l in body.lines)
            if old['user_id']!=u['id'] or old['kind']!=body.kind or old['reference']!=body.reference.strip() or previous!=requested: raise HTTPException(409,'Ключ уже использован для другого документа')
            return {'id':old['id']}
        for line in body.lines:
            product=c.execute(text('SELECT stock FROM products WHERE id=:p'),dict(p=line.product_id)).first()
            if not product: raise HTTPException(404,'Товар не найден')
            if body.kind=='writeoff' and product[0]<line.quantity: raise HTTPException(409,'Недостаточно остатка для списания')
        result=insert_record(c,text('INSERT INTO stock_documents(request_key,user_id,kind,reference,created) VALUES (:k,:u,:t,:r,:d)'),dict(k=body.request_key,u=u['id'],t=body.kind,r=body.reference.strip(),d=now()))
        did=result.lastrowid
        for line in body.lines:
            q=line.quantity if body.kind=='receipt' else -line.quantity
            c.execute(text('INSERT INTO stock_document_lines VALUES (:d,:p,:q,:v)'),dict(d=did,p=line.product_id,q=line.quantity,v=line.unit_cost))
            c.execute(text('UPDATE products SET stock=stock+:q WHERE id=:p'),dict(q=q,p=line.product_id))
            c.execute(text('INSERT INTO movements(product_id,quantity,sale_id,created,document_id) VALUES (:p,:q,NULL,:d,:doc)'),dict(p=line.product_id,q=q,d=now(),doc=did))
        audit(c,u['id'],f'Складской документ {did}: {body.kind}; {body.reference.strip()}')
    return {'id':did}

@app.get('/api/stock/documents')
def stock_documents(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        return list(c.execute(text('SELECT d.id,d.kind,d.reference,d.created,u.login,SUM(l.quantity*l.unit_cost) AS total FROM stock_documents d JOIN users u ON u.id=d.user_id JOIN stock_document_lines l ON l.document_id=d.id GROUP BY d.id,u.login ORDER BY d.id DESC LIMIT 100')).mappings())

@app.get('/api/stock/movements')
def stock_movements(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c: return list(c.execute(text('SELECT m.id,p.name,m.quantity,m.sale_id,m.document_id,m.created FROM movements m JOIN products p ON p.id=m.product_id ORDER BY m.id DESC LIMIT 200')).mappings())

if not HOSTED:
    with engine.begin() as c:
        for ddl in [
            'CREATE TABLE IF NOT EXISTS ingredients (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, unit TEXT NOT NULL, stock INTEGER NOT NULL, cost_per_unit INTEGER NOT NULL)',
            'CREATE TABLE IF NOT EXISTS recipes (id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, version INTEGER NOT NULL, created TEXT NOT NULL, UNIQUE(product_id,version))',
            'CREATE TABLE IF NOT EXISTS recipe_lines (recipe_id INTEGER NOT NULL, ingredient_id INTEGER NOT NULL, quantity INTEGER NOT NULL)',
            'CREATE TABLE IF NOT EXISTS ingredient_movements (id INTEGER PRIMARY KEY, ingredient_id INTEGER NOT NULL, quantity INTEGER NOT NULL, sale_id INTEGER, recipe_id INTEGER, created TEXT NOT NULL)',
            'CREATE TABLE IF NOT EXISTS sale_recipe_snapshots (sale_id INTEGER NOT NULL, product_id INTEGER NOT NULL, recipe_id INTEGER NOT NULL, cost INTEGER NOT NULL)']:
            c.execute(text(ddl))
    
if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS product_inventory_modes (product_id INTEGER PRIMARY KEY,mode TEXT NOT NULL,source TEXT NOT NULL)'))
        c.execute(text('CREATE TABLE IF NOT EXISTS recipe_source_details (recipe_id INTEGER PRIMARY KEY,payload TEXT NOT NULL)'))
        c.execute(text('CREATE TABLE IF NOT EXISTS source_data_imports (source_key TEXT PRIMARY KEY,actor_id INTEGER NOT NULL,created TEXT NOT NULL,payload TEXT NOT NULL)'))
    
def piece_inventory(c,pid):
    return bool(c.execute(text("SELECT 1 FROM product_inventory_modes WHERE product_id=:p AND mode='piece'"),dict(p=pid)).first())

def recipe_for(c,pid):
    return c.execute(text('SELECT * FROM recipes WHERE product_id=:p ORDER BY version DESC LIMIT 1'),dict(p=pid)).mappings().first()

class Ingredient(StrictModel):
    name: str = Field(min_length=2,max_length=150)
    unit: Literal['г','мл','шт']
    stock: int = Field(ge=0,le=100000000)
    cost_per_unit: int = Field(ge=0,le=10000000)
class ExactQuantity(StrictModel):
    quantity: Decimal
    @field_validator('quantity',mode='before')
    @classmethod
    def validate_quantity(cls,value):
        if isinstance(value,bool) or isinstance(value,float): raise ValueError('Передавайте точное количество строкой или целым числом')
        try: d=Decimal(value)
        except Exception: raise ValueError('Некорректное количество')
        if not d.is_finite() or d<=0 or d>1000000 or d.as_tuple().exponent < -3: raise ValueError('Количество должно быть положительным, до трёх знаков после запятой')
        return d
class RecipeLine(ExactQuantity):
    ingredient_id: int = Field(gt=0)
class Recipe(StrictModel):
    lines: list[RecipeLine] = Field(min_length=1,max_length=100)

@app.get('/api/ingredients')
def ingredients(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c: return list(c.execute(text('SELECT id,name,unit,COALESCE(stock_exact,stock) AS stock,COALESCE(cost_exact,cost_per_unit) AS cost_per_unit FROM ingredients ORDER BY name')).mappings())

@app.post('/api/ingredients')
def create_ingredient(body: Ingredient,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        if len(body.name.strip())<2: raise HTTPException(422,'Укажите название ингредиента')
        if c.execute(text('SELECT id FROM ingredients WHERE lower(name)=lower(:n)'),dict(n=body.name.strip())).first(): raise HTTPException(409,'Ингредиент уже существует')
        r=insert_record(c,text('INSERT INTO ingredients(name,unit,stock,cost_per_unit) VALUES (:n,:u,:s,:c)'),dict(n=body.name.strip(),u=body.unit,s=body.stock,c=body.cost_per_unit))
        c.execute(text('INSERT INTO ingredient_movements(ingredient_id,quantity,created) VALUES (:i,:q,:d)'),dict(i=r.lastrowid,q=body.stock,d=now()))
        audit(c,u['id'],f'Создание ингредиента {r.lastrowid} с начальным остатком {body.stock}')
    return {'id':r.lastrowid}

@app.post('/api/products/{pid}/recipes')
def create_recipe(pid: int,body: Recipe,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    ids=[l.ingredient_id for l in body.lines]
    if len(ids)!=len(set(ids)): raise HTTPException(422,'Повторяющиеся ингредиенты')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        if not c.execute(text('SELECT id FROM products WHERE id=:p'),dict(p=pid)).first(): raise HTTPException(404,'Товар не найден')
        for line in body.lines:
            if not c.execute(text('SELECT id FROM ingredients WHERE id=:i'),dict(i=line.ingredient_id)).first(): raise HTTPException(404,'Ингредиент не найден')
        old=recipe_for(c,pid);version=old['version']+1 if old else 1
        r=insert_record(c,text('INSERT INTO recipes(product_id,version,created) VALUES (:p,:v,:d)'),dict(p=pid,v=version,d=now()))
        for line in body.lines: c.execute(text('INSERT INTO recipe_lines(recipe_id,ingredient_id,quantity,quantity_exact) VALUES (:r,:i,:q,:exact)'),dict(r=r.lastrowid,i=line.ingredient_id,q=int(line.quantity),exact=str(line.quantity)))
        audit(c,u['id'],f'Рецептура товара {pid}, версия {version}')
    return {'id':r.lastrowid,'version':version}

@app.get('/api/recipes')
def recipes(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        rows=list(c.execute(text('SELECT r.*,p.name FROM recipes r JOIN products p ON p.id=r.product_id ORDER BY r.id DESC')).mappings())
        details={r['recipe_id']:json.loads(r['payload']) for r in c.execute(text('SELECT * FROM recipe_source_details')).mappings()}
        lines={}
        for line in c.execute(text('SELECT l.recipe_id,l.ingredient_id,COALESCE(l.quantity_exact,l.quantity) AS quantity,i.name,i.unit,COALESCE(i.cost_exact,i.cost_per_unit) AS cost_per_unit FROM recipe_lines l JOIN ingredients i ON i.id=l.ingredient_id')).mappings():lines.setdefault(line['recipe_id'],[]).append(dict(line))
        return [dict(r,source_details=details.get(r['id'],{}),lines=lines.get(r['id'],[])) for r in rows]

if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS returns (id INTEGER PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, sale_id INTEGER NOT NULL, user_id INTEGER NOT NULL, reason TEXT NOT NULL, total INTEGER NOT NULL, created TEXT NOT NULL)'))
        if 'shift_id' not in columns(c,'returns'):
            c.execute(text('ALTER TABLE returns ADD COLUMN shift_id INTEGER'))
        c.execute(text('CREATE TABLE IF NOT EXISTS return_lines (return_id INTEGER NOT NULL, product_id INTEGER NOT NULL, quantity INTEGER NOT NULL)'))
        c.execute(text('CREATE TABLE IF NOT EXISTS drafts (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL, updated TEXT NOT NULL)'))
    
class ReturnRequest(StrictModel):
    request_key: str = Field(min_length=16,max_length=100)
    reason: str = Field(min_length=3,max_length=500)
    lines: list[Line] = Field(min_length=1,max_length=100)

@app.post('/api/sales/{sid}/returns')
def return_sale(sid: int,body: ReturnRequest,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Возврат разрешён администратору')
    if len(body.reason.strip())<3: raise HTTPException(422,'Укажите причину возврата')
    requested={}
    for line in body.lines: requested[line.product_id]=requested.get(line.product_id,0)+line.quantity
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT * FROM returns WHERE request_key=:k'),dict(k=body.request_key)).mappings().first()
        if old:
            previous=dict(c.execute(text('SELECT product_id,quantity FROM return_lines WHERE return_id=:r'),dict(r=old['id'])).all())
            if old['sale_id']!=sid or old['user_id']!=u['id'] or old['reason']!=body.reason.strip() or previous!=requested: raise HTTPException(409,'Ключ уже использован')
            return {'id':old['id'],'total':old['total']}
        active_shift=c.execute(text('SELECT id FROM shifts WHERE user_id=:u AND closed IS NULL'),dict(u=u['id'])).scalar()
        if not active_shift: raise HTTPException(409,'Для возврата откройте смену')
        if not c.execute(text('SELECT id FROM sales WHERE id=:s'),dict(s=sid)).first(): raise HTTPException(404,'Продажа не найдена')
        sale_method=c.execute(text('SELECT method FROM sales WHERE id=:s'),dict(s=sid)).scalar()
        if sale_method=='mixed': raise HTTPException(409,'Возврат смешанной оплаты требует распределения возврата по способам; этот сценарий ещё не подключён')
        total=0
        for pid,quantity in requested.items():
            line=c.execute(text('SELECT quantity,price FROM sale_lines WHERE sale_id=:s AND product_id=:p'),dict(s=sid,p=pid)).mappings().first()
            returned=c.execute(text('SELECT COALESCE(SUM(l.quantity),0) FROM return_lines l JOIN returns r ON r.id=l.return_id WHERE r.sale_id=:s AND l.product_id=:p'),dict(s=sid,p=pid)).scalar()
            if not line or returned+quantity>line['quantity']: raise HTTPException(409,'Возврат превышает проданное количество')
            total+=quantity*line['price']
        r=insert_record(c,text('INSERT INTO returns(request_key,sale_id,user_id,reason,total,created) VALUES (:k,:s,:u,:r,:t,:d)'),dict(k=body.request_key,s=sid,u=u['id'],r=body.reason.strip(),t=total,d=now()))
        c.execute(text('UPDATE returns SET shift_id=:s WHERE id=:r'),dict(s=active_shift,r=r.lastrowid))
        for pid,q in requested.items(): c.execute(text('INSERT INTO return_lines VALUES (:r,:p,:q)'),dict(r=r.lastrowid,p=pid,q=q))
        audit(c,u['id'],f'Возврат {r.lastrowid} к продаже {sid}; {total} коп.')
    return {'id':r.lastrowid,'total':total}

@app.get('/api/sales/{sid}/details')
def sale_details(sid: int,x_token: str = Header(default='')):
    u=user(x_token)
    with engine.connect() as c:
        sale=c.execute(text('SELECT * FROM sales WHERE id=:s'),dict(s=sid)).mappings().first()
        if not sale: raise HTTPException(404,'Продажа не найдена')
        if u['role'] not in ['admin','owner'] and sale['user_id']!=u['id']: raise HTTPException(403,'Нет доступа')
        lines=list(c.execute(text('SELECT l.*,p.name FROM sale_lines l JOIN products p ON p.id=l.product_id WHERE sale_id=:s'),dict(s=sid)).mappings())
        returns=list(c.execute(text('SELECT id,total,reason,created FROM returns WHERE sale_id=:s ORDER BY id'),dict(s=sid)).mappings())
        payments=list(c.execute(text('SELECT method,amount FROM sale_payments WHERE sale_id=:s'),dict(s=sid)).mappings())
        movements=list(c.execute(text('SELECT i.name,i.unit,COALESCE(m.quantity_exact,CAST(m.quantity AS TEXT)) AS quantity,m.recipe_id FROM ingredient_movements m JOIN ingredients i ON i.id=m.ingredient_id WHERE m.sale_id=:s ORDER BY m.id'),dict(s=sid)).mappings())
        return dict(sale=dict(sale),ingredient_movements=[dict(m) for m in movements],lines=[dict(l) for l in lines],returns=[dict(r) for r in returns],payments=[dict(p) for p in payments],fiscal_status='УЧЁТНЫЙ ЧЕК - БЕЗ ФИСКАЛИЗАЦИИ (версия для приёмки)')

import json, sqlite3
class Draft(StrictModel):
    name: str = Field(min_length=1,max_length=100)
    lines: list[Line] = Field(min_length=1,max_length=100)

@app.post('/api/drafts')
def save_draft(body: Draft,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права создавать заказы')
    with engine.begin() as c:
        r=insert_record(c,text('INSERT INTO drafts(user_id,name,payload,updated) VALUES (:u,:n,:p,:d)'),dict(u=u['id'],n=body.name,p=json.dumps([l.model_dump() for l in body.lines]),d=now()))
    return {'id':r.lastrowid}

@app.get('/api/drafts')
def drafts(x_token: str = Header(default='')):
    u=user(x_token)
    with engine.connect() as c: return [dict(r,lines=json.loads(r['payload'])) for r in c.execute(text('SELECT * FROM drafts WHERE user_id=:u ORDER BY id DESC'),dict(u=u['id'])).mappings()]

@app.post('/api/backups')
def backup(x_token: str = Header(default='')):
    u=administrator(x_token)
    if HOSTED: raise HTTPException(501,'Резервирование PostgreSQL выполняется средствами облачной базы; локальная SQLite-копия здесь недоступна')
    directory=DATA/'backups';directory.mkdir(exist_ok=True)
    name='backup-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+secrets.token_hex(4)+'.db'
    with engine.connect() as c:
        source=c.connection.driver_connection
        destination=sqlite3.connect(directory/name)
        try:
            source.backup(destination)
            if destination.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise HTTPException(500,'Резервная копия не прошла проверку')
        finally: destination.close()
    with engine.begin() as c: audit(c,u['id'],f'Резервная копия {name}')
    return {'file':name,'integrity':'ok'}

class MenuProduct(StrictModel):
    name: str = Field(min_length=2,max_length=150)
    category: str = Field(min_length=2,max_length=100)
    price: int = Field(ge=1,le=100000000)

@app.post('/api/products')
def add_product(body: MenuProduct,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    if len(body.name.strip())<2 or len(body.category.strip())<2: raise HTTPException(422,'Заполните название и категорию')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        if c.execute(text('SELECT id FROM products WHERE lower(name)=lower(:n)'),dict(n=body.name.strip())).first(): raise HTTPException(409,'Название уже существует')
        r=insert_record(c,text('INSERT INTO products(name,category,price,stock,approved) VALUES (:n,:c,:p,0,0)'),dict(n=body.name.strip(),c=body.category.strip(),p=body.price))
        audit(c,u['id'],f'Создание товара {r.lastrowid}, цена {body.price}')
    return {'id':r.lastrowid}

@app.post('/api/products/{pid}/edit')
def edit_product(pid: int,body: MenuProduct,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    if len(body.name.strip())<2 or len(body.category.strip())<2: raise HTTPException(422,'Заполните название и категорию')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT * FROM products WHERE id=:p'),dict(p=pid)).mappings().first()
        if not old: raise HTTPException(404,'Товар не найден')
        if c.execute(text('SELECT id FROM products WHERE lower(name)=lower(:n) AND id!=:p'),dict(n=body.name.strip(),p=pid)).first(): raise HTTPException(409,'Название уже существует')
        c.execute(text('UPDATE products SET name=:n,category=:c,price=:v WHERE id=:p'),dict(n=body.name.strip(),c=body.category.strip(),v=body.price,p=pid))
        audit(c,u['id'],f'Изменение товара {pid}: цена {old["price"]} -> {body.price}; название {body.name}')
    return {'ok':True}

@app.get('/api/control')
def data_control(x_token: str = Header(default='')):
    administrator(x_token)
    with engine.connect() as c:
        issues=[]
        for row in c.execute(text('SELECT id,name,stock,price FROM products')).mappings():
            if row['stock']<0: issues.append({'object':row['name'],'issue':'Отрицательный остаток'})
            if row['price']<=0: issues.append({'object':row['name'],'issue':'Не задана цена'})
        for row in c.execute(text('SELECT id,name,COALESCE(stock_exact,stock) AS stock,COALESCE(cost_exact,cost_per_unit) AS cost_per_unit FROM ingredients')).mappings():
            if Decimal(row['stock'])<0: issues.append({'object':row['name'],'issue':'Отрицательный остаток ингредиента'})
            if Decimal(row['cost_per_unit'])==0: issues.append({'object':row['name'],'issue':'Не задана закупочная стоимость'})
        for row in c.execute(text('SELECT id FROM sales WHERE total != (SELECT COALESCE(SUM(quantity*price),0) FROM sale_lines WHERE sale_id=sales.id)')).mappings():
            issues.append({'object':'Продажа '+str(row['id']),'issue':'Сумма не совпадает со строками'})
        return {'issues':issues,'checked':now()}

@app.get('/api/reports/summary')
def summary(x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','owner']: raise HTTPException(403,'Нет права просмотра финансов')
    with engine.connect() as c:
        sales=c.execute(text('SELECT COUNT(*) AS orders,COALESCE(SUM(total),0) AS gross FROM sales')).mappings().one()
        refunds=c.execute(text('SELECT COALESCE(SUM(total),0) FROM returns')).scalar()
        cost=c.execute(text('SELECT COALESCE(SUM(cost),0) FROM sale_recipe_snapshots')).scalar()
        return dict(orders=sales['orders'],gross=sales['gross'],refunds=refunds,net=sales['gross']-refunds,recipe_cost=cost,notice='Стоимость сырья рассчитана только для продаж с техкартами. Это не прибыль и не полный P&L.')

if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS sale_payments (sale_id INTEGER NOT NULL, method TEXT NOT NULL, amount INTEGER NOT NULL, UNIQUE(sale_id,method))'))
        c.execute(text("INSERT INTO sale_payments(sale_id,method,amount) SELECT id,method,total FROM sales WHERE method IN ('cash','card') AND NOT EXISTS (SELECT 1 FROM sale_payments p WHERE p.sale_id=sales.id)"))
    
if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS imported_catalog (kind TEXT,external_id TEXT,name TEXT,category TEXT,unit TEXT,balance TEXT,cost TEXT,product_id INTEGER,payload TEXT,PRIMARY KEY(kind,external_id))'))
        c.execute(text('CREATE TABLE IF NOT EXISTS import_archive (file_hash TEXT,sheet TEXT,row_number INTEGER,payload TEXT,PRIMARY KEY(file_hash,sheet,row_number))'))
        c.execute(text('CREATE TABLE IF NOT EXISTS import_files (file_hash TEXT PRIMARY KEY,name TEXT)'))
    
@app.get('/api/imported/catalog')
def imported_catalog(kind: Literal['dish','ingredient','modifier']='dish',x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c: return list(c.execute(text('SELECT kind,external_id,name,category,unit,balance,cost,product_id FROM imported_catalog WHERE kind=:k ORDER BY name'),dict(k=kind)).mappings())

@app.get('/api/imported/files')
def imported_files(x_token: str = Header(default='')):
    administrator(x_token)
    with engine.connect() as c: return list(c.execute(text('SELECT f.file_hash,f.name,COUNT(a.row_number) AS rows_count FROM import_files f LEFT JOIN import_archive a ON a.file_hash=f.file_hash GROUP BY f.file_hash')).mappings())

@app.get('/api/imported/file/{file_hash}')
def imported_rows(file_hash: str,x_token: str = Header(default='')):
    administrator(x_token)
    with engine.connect() as c: return [dict(row_number=r['row_number'],values=json.loads(r['payload'])) for r in c.execute(text('SELECT row_number,payload FROM import_archive WHERE file_hash=:h ORDER BY sheet,row_number'),dict(h=file_hash)).mappings()]


@app.get('/api/imported/recipe-drafts')
def recipe_drafts(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        exists=inspect(c).has_table('recipe_import_drafts')
        if not exists: return []
        return [dict(id=r['id'],status=r['status'],**json.loads(r['payload'])) for r in c.execute(text("SELECT * FROM recipe_import_drafts WHERE status!='SUPERSEDED' ORDER BY id")).mappings()]

if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS recipe_import_drafts (id INTEGER PRIMARY KEY,source_key TEXT UNIQUE,name TEXT,payload TEXT,status TEXT)'))
        c.execute(text('CREATE TABLE IF NOT EXISTS recipe_import_publications (draft_id INTEGER PRIMARY KEY,recipe_id INTEGER NOT NULL,product_id INTEGER NOT NULL,actor_id INTEGER NOT NULL,created TEXT NOT NULL)'))
    
class PublishRecipeLine(ExactQuantity):
    source_index: int = Field(ge=0)
    ingredient_id: int = Field(gt=0)
    unit: Literal['г','мл','шт']
class PublishRecipe(StrictModel):
    product_id: int = Field(gt=0)
    lines: list[PublishRecipeLine] = Field(min_length=1,max_length=100)
    comment: str = Field(min_length=3,max_length=1000)

@app.post('/api/imported/recipe-drafts/{did}/publish')
def publish_recipe(did: int,body: PublishRecipe,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Подтверждение техкарты доступно администратору')
    if len(body.comment.strip())<3: raise HTTPException(422,'Добавьте комментарий проверки')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        draft=c.execute(text('SELECT * FROM recipe_import_drafts WHERE id=:d'),dict(d=did)).mappings().first()
        if not draft: raise HTTPException(404,'Черновик не найден')
        old=c.execute(text('SELECT recipe_id FROM recipe_import_publications WHERE draft_id=:d'),dict(d=did)).first()
        if old: raise HTTPException(409,'Черновик уже опубликован; изменяйте рецептуру новой версией')
        if not c.execute(text('SELECT id FROM products WHERE id=:p'),dict(p=body.product_id)).first(): raise HTTPException(404,'Блюдо не найдено')
        source=json.loads(draft['payload'])
        indices=[l.source_index for l in body.lines]
        if sorted(indices)!=list(range(len(source['lines']))): raise HTTPException(422,'Сопоставьте каждую строку источника ровно один раз')
        totals={}
        for line in body.lines:
            ing=c.execute(text('SELECT * FROM ingredients WHERE id=:i'),dict(i=line.ingredient_id)).mappings().first()
            if not ing: raise HTTPException(404,'Сначала создайте складской ингредиент')
            if ing['unit']!=line.unit: raise HTTPException(422,'Единица рецептуры должна совпадать с единицей ингредиента')
            totals[line.ingredient_id]=totals.get(line.ingredient_id,0)+line.quantity
        if any(q>1000000 for q in totals.values()): raise HTTPException(422,'Превышено допустимое количество')
        old_recipe=recipe_for(c,body.product_id)
        version=old_recipe['version']+1 if old_recipe else 1
        r=insert_record(c,text('INSERT INTO recipes(product_id,version,created) VALUES (:p,:v,:d)'),dict(p=body.product_id,v=version,d=now()))
        rid=r.lastrowid
        for iid,q in totals.items(): c.execute(text('INSERT INTO recipe_lines(recipe_id,ingredient_id,quantity,quantity_exact) VALUES (:r,:i,:q,:exact)'),dict(r=rid,i=iid,q=int(q),exact=str(q)))
        c.execute(text('INSERT INTO recipe_import_publications VALUES (:d,:r,:p,:u,:t)'),dict(d=did,r=rid,p=body.product_id,u=u['id'],t=now()))
        c.execute(text("UPDATE recipe_import_drafts SET status='PUBLISHED' WHERE id=:d"),dict(d=did))
        audit(c,u['id'],f'Проверка черновика {did}, техкарта {rid}, версия {version}; {body.comment.strip()}')
    return {'id':rid,'version':version}

if not HOSTED:
    with engine.begin() as c:
        if 'cost_exact' not in columns(c,'ingredients'):
            c.execute(text('ALTER TABLE ingredients ADD COLUMN cost_exact TEXT'))
        c.execute(text('CREATE TABLE IF NOT EXISTS ingredient_import_links (external_id TEXT PRIMARY KEY,ingredient_id INTEGER UNIQUE NOT NULL,source_balance TEXT,source_unit TEXT,source_cost TEXT)'))
    
if not HOSTED:
    with engine.begin() as c:
        for table,column in [('ingredients','stock_exact'),('recipe_lines','quantity_exact'),('ingredient_movements','quantity_exact')]:
            if column not in columns(c,table): c.execute(text('ALTER TABLE '+table+' ADD COLUMN '+column+' TEXT'))
        c.execute(text('CREATE TABLE IF NOT EXISTS ingredient_receipts (id INTEGER PRIMARY KEY,request_key TEXT UNIQUE,payload TEXT NOT NULL,user_id INTEGER,created TEXT)'))
    
class IngredientReceipt(ExactQuantity):
    ingredient_id: int = Field(gt=0)
    request_key: str = Field(min_length=16,max_length=100)
    unit: Literal['г','мл','шт']
    total_cost: int = Field(ge=1,le=100000000)
    reference: str = Field(min_length=3,max_length=500)

@app.post('/api/ingredients/receipts')
def receive_ingredient(body: IngredientReceipt,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права приёма поставки')
    if len(body.reference.strip())<3: raise HTTPException(422,'Укажите поставщика и номер документа')
    payload=body.model_dump_json()
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT * FROM ingredient_receipts WHERE request_key=:k'),dict(k=body.request_key)).mappings().first()
        if old:
            if old['user_id']!=u['id'] or old['payload']!=payload: raise HTTPException(409,'Ключ уже использован для другой поставки')
            return {'id':old['id']}
        i=c.execute(text('SELECT * FROM ingredients WHERE id=:i'),dict(i=body.ingredient_id)).mappings().first()
        if not i: raise HTTPException(404,'Ингредиент не найден')
        if i['unit']!=body.unit: raise HTTPException(422,'Единица поставки должна совпадать с единицей ингредиента')
        stock=Decimal(i['stock_exact'] if i['stock_exact'] is not None else i['stock'])
        if stock<0: raise HTTPException(409,'Сначала устраните отрицательный остаток')
        cost=Decimal(i['cost_exact'] if i['cost_exact'] is not None else i['cost_per_unit'])
        new_stock=stock+body.quantity
        new_cost=(stock*cost+body.total_cost)/new_stock
        c.execute(text('UPDATE ingredients SET stock_exact=:s,cost_exact=:c WHERE id=:i'),dict(s=str(new_stock),c=str(new_cost),i=body.ingredient_id))
        r=insert_record(c,text('INSERT INTO ingredient_receipts(request_key,payload,user_id,created) VALUES (:k,:p,:u,:d)'),dict(k=body.request_key,p=payload,u=u['id'],d=now()))
        c.execute(text('INSERT INTO ingredient_movements(ingredient_id,quantity,quantity_exact,created) VALUES (:i,0,:q,:d)'),dict(i=body.ingredient_id,q=str(body.quantity),d=now()))
        audit(c,u['id'],f'Приход ингредиента {body.ingredient_id}, документ {r.lastrowid}; {body.reference}')
    return {'id':r.lastrowid}

if not HOSTED:
    with engine.begin() as c:
        c.execute(text('CREATE TABLE IF NOT EXISTS ingredient_writeoffs (id INTEGER PRIMARY KEY,request_key TEXT UNIQUE NOT NULL,payload TEXT NOT NULL,user_id INTEGER NOT NULL,ingredient_id INTEGER NOT NULL,quantity TEXT NOT NULL,cost INTEGER NOT NULL,created TEXT NOT NULL)'))
    
class IngredientWriteoff(ExactQuantity):
    ingredient_id: int = Field(gt=0)
    request_key: str = Field(min_length=16,max_length=100)
    unit: Literal['г','мл','шт']
    reason: Literal['Истечение срока','Порча','Брак','Ошибка приготовления','Пролив','Дегустация','Внутреннее потребление','Другое']
    comment: str = Field(default='',max_length=1000)

@app.post('/api/ingredients/writeoffs')
def writeoff_ingredient(body: IngredientWriteoff,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role'] not in ['admin','barista']: raise HTTPException(403,'Нет права списания')
    if body.reason=='Другое' and len(body.comment.strip())<3: raise HTTPException(422,'Для другой причины укажите комментарий')
    payload=body.model_dump_json()
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT * FROM ingredient_writeoffs WHERE request_key=:k'),dict(k=body.request_key)).mappings().first()
        if old:
            if old['payload']!=payload or old['user_id']!=u['id']: raise HTTPException(409,'Ключ уже использован для другого списания')
            return {'id':old['id'],'cost':old['cost']}
        i=c.execute(text('SELECT * FROM ingredients WHERE id=:i'),dict(i=body.ingredient_id)).mappings().first()
        if not i: raise HTTPException(404,'Ингредиент не найден')
        if i['unit']!=body.unit: raise HTTPException(422,'Единица списания не совпадает с ингредиентом')
        stock=Decimal(i['stock_exact'] if i['stock_exact'] is not None else i['stock'])
        if stock<body.quantity: raise HTTPException(409,'Недостаточно остатка для списания')
        cost=Decimal(i['cost_exact'] if i['cost_exact'] is not None else i['cost_per_unit'])
        value=int((body.quantity*cost).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
        r=insert_record(c,text('INSERT INTO ingredient_writeoffs(request_key,payload,user_id,ingredient_id,quantity,cost,created) VALUES (:k,:p,:u,:i,:q,:v,:d)'),dict(k=body.request_key,p=payload,u=u['id'],i=body.ingredient_id,q=str(body.quantity),v=value,d=now()))
        c.execute(text('UPDATE ingredients SET stock_exact=:s WHERE id=:i'),dict(s=str(stock-body.quantity),i=body.ingredient_id))
        c.execute(text('INSERT INTO ingredient_movements(ingredient_id,quantity,quantity_exact,created) VALUES (:i,0,:q,:d)'),dict(i=body.ingredient_id,q=str(-body.quantity),d=now()))
        audit(c,u['id'],f'Списание ингредиента {body.ingredient_id}, документ {r.lastrowid}, {body.reason}; {body.comment}')
    return {'id':r.lastrowid,'cost':value}

@app.get('/api/ingredients/documents')
def ingredient_documents(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        documents=[]
        for r in c.execute(text('SELECT r.*,u.login FROM ingredient_receipts r JOIN users u ON u.id=r.user_id')).mappings():
            p=json.loads(r['payload']);i=c.execute(text('SELECT name FROM ingredients WHERE id=:i'),dict(i=p['ingredient_id'])).scalar()
            documents.append(dict(id=r['id'],kind='receipt',name=i,quantity=p['quantity'],unit=p['unit'],cost=p['total_cost'],reason=p['reference'],author=r['login'],created=r['created']))
        for r in c.execute(text('SELECT w.*,u.login,i.name,i.unit FROM ingredient_writeoffs w JOIN users u ON u.id=w.user_id JOIN ingredients i ON i.id=w.ingredient_id')).mappings():
            p=json.loads(r['payload'])
            documents.append(dict(id=r['id'],kind='writeoff',name=r['name'],quantity=r['quantity'],unit=r['unit'],cost=r['cost'],reason=p['reason']+(' · '+p['comment'] if p['comment'] else ''),author=r['login'],created=r['created']))
        for r in c.execute(text('SELECT s.*,u.login FROM source_data_imports s JOIN users u ON u.id=s.actor_id WHERE source_key LIKE :k'),dict(k='opening:%')).mappings():
            p=json.loads(r['payload'])
            if p.get('kind')!='opening':continue
            documents.append(dict(id=r['source_key'],kind='opening',name=p['name'],quantity=p['quantity'],unit=p['unit'],cost=0,reason='Начальный остаток Quick Resto на 29.11.2026',author=r['login'],created=r['created']))
        return sorted(documents,key=lambda d:(d['created'],str(d['id'])),reverse=True)[:500]

if not HOSTED:
    with engine.begin() as c:
        if 'approved' not in columns(c,'products'):
            c.execute(text('ALTER TABLE products ADD COLUMN approved INTEGER NOT NULL DEFAULT 1'))
            c.execute(text("UPDATE products SET approved=0 WHERE id IN (SELECT product_id FROM imported_catalog WHERE kind='dish')"))
    
class MenuApproval(StrictModel):
    approved: bool

@app.post('/api/products/{pid}/approval')
def approve_product(pid: int,body: MenuApproval,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Утверждать меню может только администратор')
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        p=c.execute(text('SELECT * FROM products WHERE id=:p'),dict(p=pid)).mappings().first()
        if not p: raise HTTPException(404,'Товар не найден')
        if body.approved and p['price']<=0: raise HTTPException(422,'Сначала задайте цену продажи')
        c.execute(text('UPDATE products SET approved=:a WHERE id=:p'),dict(a=int(body.approved),p=pid))
        audit(c,u['id'],f'Допуск товара {pid} к продаже: {bool(p["approved"])} -> {body.approved}')
    return {'ok':True}

@app.get('/api/ingredients/movements')
def ingredient_movements(x_token: str = Header(default='')):
    user(x_token)
    with engine.connect() as c:
        return list(c.execute(text('SELECT m.id,i.name,i.unit,COALESCE(m.quantity_exact,CAST(m.quantity AS TEXT)) AS quantity,m.sale_id,m.recipe_id,m.created FROM ingredient_movements m JOIN ingredients i ON i.id=m.ingredient_id WHERE CAST(COALESCE(m.quantity_exact,CAST(m.quantity AS TEXT)) AS NUMERIC)<>0 ORDER BY m.id DESC LIMIT 500')).mappings())


# Menu visibility is versioned in the existing metadata journal; no schema migration.
def menu_settings(c):
    payload=c.execute(text("SELECT payload FROM source_data_imports WHERE source_key='menu:settings' ORDER BY created DESC" )).scalar()
    return json.loads(payload) if payload else {'groups':[], 'hidden_groups':[], 'archived':[]}

class MenuManagement(StrictModel):
    request_key: str = Field(min_length=16,max_length=100)
    action: Literal['group_save','group_visibility','archive','restore']
    group: str = Field(default='',max_length=100)
    name: str = Field(default='',max_length=100)
    hidden: bool = False
    product_id: int = Field(default=0,ge=0)

@app.get('/api/menu/groups')
def menu_groups(x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    with engine.connect() as c:
        settings=menu_settings(c)
        counts=dict(c.execute(text('SELECT category,COUNT(*) FROM products GROUP BY category')).all())
        return [dict(name=n,hidden=n in settings['hidden_groups'],count=counts.get(n,0)) for n in sorted(set(settings['groups'])|set(counts))]

@app.post('/api/menu/manage')
def manage_menu(body: MenuManagement,x_token: str = Header(default='')):
    u=user(x_token)
    if u['role']!='admin': raise HTTPException(403,'Требуются права администратора')
    payload=body.model_dump_json();key='menu:request:'+body.request_key
    with engine.begin() as c:
        c.execute(text('UPDATE products SET stock=stock WHERE id=1'))
        old=c.execute(text('SELECT payload,actor_id FROM source_data_imports WHERE source_key=:k'),dict(k=key)).mappings().first()
        if old:
            if old['payload']!=payload or old['actor_id']!=u['id']: raise HTTPException(409,'Ключ уже использован для другой операции')
            return {'ok':True}
        settings=menu_settings(c)
        groups=set(settings['groups'])|set(c.execute(text('SELECT DISTINCT category FROM products')).scalars())
        group=body.group.strip();name=body.name.strip()
        if body.action=='group_save':
            if len(name)<2: raise HTTPException(422,'Название группы должно содержать минимум 2 символа')
            if group and group not in groups: raise HTTPException(404,'Группа не найдена')
            if any(n.casefold()==name.casefold() and n!=group for n in groups): raise HTTPException(409,'Группа уже существует')
            if group:
                c.execute(text('UPDATE products SET category=:n WHERE category=:g'),dict(n=name,g=group))
                groups.discard(group)
                settings['hidden_groups']=[name if n==group else n for n in settings['hidden_groups']]
            groups.add(name);settings['groups']=sorted(groups)
        elif body.action=='group_visibility':
            if group not in groups: raise HTTPException(404,'Группа не найдена')
            hidden=set(settings['hidden_groups']);hidden.add(group) if body.hidden else hidden.discard(group);settings['hidden_groups']=sorted(hidden)
        else:
            if not c.execute(text('SELECT id FROM products WHERE id=:p'),dict(p=body.product_id)).first(): raise HTTPException(404,'Позиция не найдена')
            archived=set(settings['archived']);archived.add(body.product_id) if body.action=='archive' else archived.discard(body.product_id);settings['archived']=sorted(archived)
        encoded=json.dumps(settings,ensure_ascii=False)
        if c.execute(text("SELECT source_key FROM source_data_imports WHERE source_key='menu:settings'")).first():
            c.execute(text("UPDATE source_data_imports SET payload=:p,actor_id=:u,created=:d WHERE source_key='menu:settings'"),dict(p=encoded,u=u['id'],d=now()))
        else:c.execute(text('INSERT INTO source_data_imports(source_key,payload,actor_id,created) VALUES (:k,:p,:u,:d)'),dict(k='menu:settings',p=encoded,u=u['id'],d=now()))
        c.execute(text('INSERT INTO source_data_imports(source_key,payload,actor_id,created) VALUES (:k,:p,:u,:d)'),dict(k=key,p=payload,u=u['id'],d=now()))
        audit(c,u['id'],'Управление меню: '+payload)
    return {'ok':True}


def cents(value):
    return int(Decimal(value).quantize(Decimal('1'),rounding=ROUND_HALF_UP))

def ready_product_costs(c):
    result={}
    for r in c.execute(text("SELECT product_id,cost FROM imported_catalog WHERE kind='dish' AND product_id IS NOT NULL ORDER BY external_id")).mappings():
        try:
            value=Decimal(str(r['cost']).strip().replace(',','.'))*100
            if value.is_finite() and value>=0: result[r['product_id']]=(value,'import_2026-11-29')
        except Exception: pass
    for r in c.execute(text("SELECT l.product_id,l.unit_cost FROM stock_document_lines l JOIN stock_documents d ON d.id=l.document_id WHERE d.kind='receipt' ORDER BY d.id")).mappings():
        result[r['product_id']]=(Decimal(r['unit_cost']),'receipt')
    return result

@app.get('/api/warehouse/overview')
def warehouse_overview(day: str = '',x_token: str = Header(default='')):
    from datetime import date,timedelta
    from zoneinfo import ZoneInfo
    u=user(x_token)
    if u['role'] not in ['admin','owner','barista','sysadmin']: raise HTTPException(403,'Нет доступа к складу')
    zone=ZoneInfo('Europe/Moscow')
    try: selected=date.fromisoformat(day) if day else datetime.now(zone).date()
    except ValueError: raise HTTPException(422,'Укажите дату в формате ГГГГ-ММ-ДД')
    start=datetime.combine(selected,datetime.min.time(),zone).astimezone(timezone.utc)
    end=start+timedelta(days=1)
    def in_day(value):
        stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
        if stamp.tzinfo is None: stamp=stamp.replace(tzinfo=timezone.utc)
        return start<=stamp<end
    with engine.connect() as c:
        costs=ready_product_costs(c)
        ingredients=[]
        for row in c.execute(text('SELECT * FROM ingredients ORDER BY name')).mappings():
            stock=Decimal(row['stock_exact'] if row['stock_exact'] is not None else row['stock'])
            cost=Decimal(row['cost_exact'] if row['cost_exact'] is not None else row['cost_per_unit'])
            ingredients.append(dict(name=row['name'],quantity=str(stock),unit=row['unit'],value=cents(stock*cost)))
        goods=[]
        for row in c.execute(text("SELECT p.* FROM products p WHERE NOT EXISTS(SELECT 1 FROM recipes r WHERE r.product_id=p.id) AND (p.stock<>0 OR EXISTS(SELECT 1 FROM stock_document_lines d WHERE d.product_id=p.id) OR EXISTS(SELECT 1 FROM product_inventory_modes m WHERE m.product_id=p.id AND m.mode='piece')) ORDER BY p.category,p.name")).mappings():
            cost,source=costs.get(row['id'],(None,'unknown'))
            goods.append(dict(name=row['name'],category=row['category'],quantity=str(row['stock']),unit='шт',unit_cost=None if cost is None else str(cost),value=None if cost is None else cents(cost*row['stock']),sale_price=row['price'],cost_source=source))
        recipe_sales=[];goods_sales=[]
        snapshots={}
        for row in c.execute(text("SELECT source_key,payload FROM source_data_imports WHERE source_key LIKE 'sale:cost:%'")).mappings(): snapshots[row['source_key']]=json.loads(row['payload'])
        rows=c.execute(text('SELECT s.id AS sale_id,s.created,s.method,l.product_id,l.quantity,l.price,p.name,p.category,r.recipe_id,r.cost FROM sales s JOIN sale_lines l ON l.sale_id=s.id JOIN products p ON p.id=l.product_id LEFT JOIN sale_recipe_snapshots r ON r.sale_id=s.id AND r.product_id=l.product_id ORDER BY s.id DESC')).mappings()
        for row in rows:
            if not in_day(row['created']): continue
            item=dict(row);item['revenue']=row['quantity']*row['price']
            if row['recipe_id'] is not None: item['cost_source']='recipe_snapshot';recipe_sales.append(item)
            else:
                saved=snapshots.get(f'sale:cost:{row["sale_id"]}:{row["product_id"]}',{})
                item['cost']=saved.get('total_cost');item['cost_source']=saved.get('source','not_recorded');goods_sales.append(item)
            item['difference']=None if item['cost'] is None else item['revenue']-item['cost']
        consumption=[dict(r) for r in c.execute(text('SELECT m.sale_id,m.recipe_id,m.created,i.name,i.unit,COALESCE(m.quantity_exact,CAST(m.quantity AS TEXT)) AS quantity FROM ingredient_movements m JOIN ingredients i ON i.id=m.ingredient_id WHERE m.sale_id IS NOT NULL ORDER BY m.id DESC')).mappings() if in_day(r['created'])]
        refunds=[dict(r) for r in c.execute(text('SELECT id,total,created FROM returns ORDER BY id DESC')).mappings() if in_day(r['created'])]
        all_sales=recipe_sales+goods_sales
        return dict(day=selected.isoformat(),as_of=datetime.now(zone).isoformat(),ingredients=ingredients,goods=goods,recipe_sales=recipe_sales,goods_sales=goods_sales,consumption=consumption,totals=dict(revenue=sum(r['revenue'] for r in all_sales),known_cost=sum(r['cost'] for r in all_sales if r['cost'] is not None),unknown_cost_lines=sum(r['cost'] is None for r in all_sales),refunds=sum(r['total'] for r in refunds)),notice='Остатки показаны на текущий момент. Дата фильтрует продажи и расход по Москве. Разница цены и себестоимости не является чистой прибылью; возвраты показаны отдельно. Себестоимость старых продаж готовой продукции без сохранённого снимка не восстанавливается по текущим ценам.')
