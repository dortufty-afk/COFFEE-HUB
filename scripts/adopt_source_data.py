"""Reviewed source import. Explicit DB/actor; dry run by default; no historical replay."""
import argparse, json, re, sqlite3, hashlib
from pathlib import Path
from decimal import Decimal
from datetime import datetime, timezone

ROOT=Path(__file__).resolve().parents[1]
def norm(s): return re.sub(r'[^а-яa-z0-9]', '', s.lower().replace('ё','е'))
def quantity(v):
    m=re.match(r'^\s*(\d+(?:[.,]\d+)?)\s*(мл|гр|г|шт)',str(v))
    return (str(Decimal(m[1].replace(',','.'))), {'гр':'г'}.get(m[2],m[2])) if m else None
def parse_sources():
    result=[]
    for filename in ['recipes-ttk.json','recipes-new.json','recipes-cold.json']:
        d=json.loads((ROOT/'data/imports'/('live-'+filename)).read_text(encoding='utf8'))
        rows=d['values'];blocks=[(0,9),(9,26)] if filename=='recipes-ttk.json' else [(0,26)]
        for start,end in blocks:
            title=''; heads=[]; instructions=''
            for n,row in enumerate(rows):
                r=(row+[None]*26)[start:end]
                if not any(r):continue
                first=str(r[0] or '').strip()
                size=bool(re.fullmatch(r'0[.,][234]',first))
                if first and not size and not quantity(first) and len(first)<65 and not any(v and len(str(v))<40 for v in r[1:]):
                    if first.startswith(('Эспрессо подаётся','Выход готового')):
                        heads=r;continue
                    title=first;heads=[];instructions=' '.join(str(v) for v in r[1:] if v and len(str(v))>65)
                    continue
                if not title:continue
                if title=='Сиропы':continue
                if any(quantity(v) for v in r if v):
                    lines=[]
                    for i,v in enumerate(r):
                        if not v or (i==0 and size):continue
                        if i>=len(heads) or not heads[i]:continue
                        if len(str(v))>65:continue
                        parsed=quantity(v)
                        # Units omitted on a second size row inherit the same column's unit.
                        if not parsed and re.fullmatch(r'\d+(?:[.,]\d+)?',str(v)) and n>0:
                            previous=(rows[n-1]+[None]*26)[start:end]
                            pq=quantity(previous[i])
                            if pq:parsed=(str(Decimal(str(v).replace(',','.'))),pq[1])
                        lines.append(dict(name=str(heads[i]).strip(),source_quantity=str(v),parsed=parsed))
                    if lines:result.append(dict(name=title,size=first if size else '',sheet=d['range'].split('!')[0],row=n+1,lines=lines,instructions=instructions))
                else:
                    heads=r
                    instructions+=' '+' '.join(str(v) for v in r if v and len(str(v))>65)
    return result

def run(db,actor,apply=False,milk=None,untracked_water=False):
    c=sqlite3.connect(db);c.row_factory=sqlite3.Row
    if not c.execute("SELECT 1 FROM users WHERE id=? AND role='admin' AND active=1",(actor,)).fetchone():raise ValueError('Active administrator required')
    timestamp=datetime.now(timezone.utc).isoformat()
    report=dict(recipes=[],review=[],opening=[],negative=[],unchanged=[],source='Quick Resto 29.11.2026; Google Sheets live 30.11.2026')
    sources=parse_sources()
    products=[dict(r) for r in c.execute('SELECT * FROM products')]
    links={r['external_id']:dict(r) for r in c.execute('SELECT l.*,i.name,i.unit FROM ingredient_import_links l JOIN ingredients i ON i.id=l.ingredient_id')}
    # Explicit catalogue aliases. Generic mixes are resolved in the recipe context below.
    aliases={'кофе':'3','сливки':'100','арахис паста':'239','сироп карамель richeza':'57','халва':'279','сироп nutcracker':'34','банановое молоко':'519','кокосовое молоко':'19','какао':'590','конц кокос':'274','карамельные джус боллы':'771','вишнёвый конц':'261','вишнёвые джус боллы':'772','банановый сироп':'52','пюре лесные ягоды':'713','ананасовый сок':'722','сироп кокос':'62','кордиал':'731','сироп бергамот':'58','тоник':'714','сироп амаретто':'67','сироп чернич маффин':'272','сироп апельсин':'59','сироп грецкий орех':'66','газированная вода':'735','сироп медовая груша':'55','сироп лимон':'60','сок апельсин':'262','сок вишня':'263','сироп карамель':'57','сироп табак ваниль':'33','мороженок':'774','цикорий':'737'}
    if milk:aliases['молоко']=milk
    product_alias={'Лесные ягоды':'Милкшейк Лесные ягоды','Вафля-попкорн':'Милкшейк Вафля-попкорн','Вишня-мята':'Милкшейк Вишня-мята','Матча Лесные ягоды':'Матча с Лесными Ягодами','Манго-кокос-бергамот':'Тоник Манго-Кокос-Бергамот','Черничный маффин':'Черничный маффин Лимонад','Медовая груша':'Лимонад Медовая Груша','Бамбл Апельсин':'Апельсиновый бамбл 400 мл','Бамбл Вишня':'Вишнёвый бамбл 400 мл'}
    c.execute('BEGIN IMMEDIATE')
    try:
        c.execute('CREATE TABLE IF NOT EXISTS source_data_imports (source_key TEXT PRIMARY KEY,actor_id INTEGER NOT NULL,created TEXT NOT NULL,payload TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS recipe_source_details (recipe_id INTEGER PRIMARY KEY,payload TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS product_inventory_modes (product_id INTEGER PRIMARY KEY,mode TEXT NOT NULL,source TEXT NOT NULL)')
        # Preserve earlier parser results but hide superseded, unpublished drafts.
        c.execute("UPDATE recipe_import_drafts SET status='SUPERSEDED' WHERE status='REVIEW_REQUIRED' AND source_key NOT LIKE 'live:%'")
        for draft in sources:
            draftkey='live:'+draft['sheet']+':'+str(draft['row'])
            payload=dict(draft,lines=[dict(l,parsed=({'amount':l['parsed'][0],'unit':l['parsed'][1]} if l['parsed'] else None)) for l in draft['lines']])
            c.execute("INSERT OR IGNORE INTO recipe_import_drafts(source_key,name,payload,status) VALUES (?,?,?,'REVIEW_REQUIRED')",(draftkey,draft['name'],json.dumps(payload,ensure_ascii=False)))
        # Opening stock is an additive, one-time movement: later receipts are preserved.
        for external,link in links.items():
            key='opening:quickresto-20261129:ingredient:'+external
            if c.execute('SELECT 1 FROM source_data_imports WHERE source_key=?',(key,)).fetchone():continue
            amount=Decimal(link['source_balance'] or '0')*(1000 if link['source_unit'] in ['кг','л'] else 1)
            old=c.execute('SELECT COALESCE(stock_exact,stock) FROM ingredients WHERE id=?',(link['ingredient_id'],)).fetchone()[0]
            c.execute('UPDATE ingredients SET stock_exact=? WHERE id=?',(str(Decimal(old)+amount),link['ingredient_id']))
            c.execute('INSERT INTO ingredient_movements(ingredient_id,quantity,quantity_exact,created) VALUES (?,0,?,?)',(link['ingredient_id'],str(amount),timestamp))
            payload=dict(name=link['name'],quantity=str(amount),unit=link['unit'],kind='opening')
            c.execute('INSERT INTO source_data_imports VALUES (?,?,?,?)',(key,actor,timestamp,json.dumps(payload,ensure_ascii=False)))
            report['opening'].append(payload)
            if amount<0:report['negative'].append(payload)
        for p in products:
            source=c.execute("SELECT * FROM imported_catalog WHERE kind='dish' AND product_id=?",(p['id'],)).fetchone()
            if not source:continue
            # Ready-made goods in these groups are stocked by portion, not cooked here.
            if p['category'] not in ['Готовая еда','Десерты','ПП продукция','Шоколадные наборы','Снэки']:continue
            key='opening:quickresto-20261129:product:'+str(p['id'])
            if c.execute('SELECT 1 FROM source_data_imports WHERE source_key=?',(key,)).fetchone():continue
            amount=Decimal(source['balance'] or '0')
            if amount!=amount.to_integral_value():report['review'].append(dict(name=p['name'],issues=['Дробный остаток готовой продукции']));continue
            c.execute('UPDATE products SET stock=stock+? WHERE id=?',(int(amount),p['id']))
            c.execute('INSERT INTO movements(product_id,quantity,created) VALUES (?,?,?)',(p['id'],int(amount),timestamp))
            c.execute("INSERT INTO product_inventory_modes VALUES (?,'piece',?) ON CONFLICT(product_id) DO NOTHING",(p['id'],key))
            payload=dict(name=p['name'],quantity=str(amount),unit='пц',kind='opening_product')
            c.execute('INSERT INTO source_data_imports VALUES (?,?,?,?)',(key,actor,timestamp,json.dumps(payload,ensure_ascii=False)))
            report['opening'].append(payload)
            if amount<0:report['negative'].append(payload)
        for draft in sources:
            name=product_alias.get(draft['name'],draft['name']);size=draft['size']
            if size and not re.search(r'\d+ мл$',name):name+=' '+str(int(Decimal(size.replace(',','.'))*1000))+' мл'
            candidates=[p for p in products if norm(p['name'])==norm(name)]
            if draft['name'] in ['Кортадо','Макиато']:
                candidates=[p for p in products if p['name'].startswith(draft['name']+' ')]
            if draft['name']=='Матча':
                candidates=[p for p in products if 'Матча' in p['name'] and p['name'].endswith(name.split(' ',1)[1]) and p['name'].startswith(('Зеленая','Розовая','Голубая'))]
            if not candidates:report['review'].append(dict(name=name,source=draft,issues=['Нет однозначной позиции меню']));continue
            for p in candidates:
                key='recipe:google:'+draft['sheet']+':'+str(draft['row'])+':'+str(p['id'])
                if c.execute('SELECT 1 FROM source_data_imports WHERE source_key=?',(key,)).fetchone():report['unchanged'].append(p['name']);continue
                lines=[];issues=[];technical=[]
                for line in draft['lines']:
                    q=line['parsed'];label=line['name'].lower().strip();ext=aliases.get(label)
                    if not q:issues.append(label+': нет точной нормы ('+line['source_quantity']+')');continue
                    if label in ['вода','горячая вода','вода горячая','вода (кипяток)','лёд']:
                        if untracked_water:technical.append(line);continue
                        issues.append(label+': требуется решение по складскому учёту');continue
                    if label=='кофе (шоты)':ext='3'
                    if label=='кофе' and draft['name']=='Декаф':ext='723'
                    if label=='смесь':ext={'Матча':('424' if p['name'].startswith('Голубая') else '426' if p['name'].startswith('Розовая') else '425'),'Какао Трюфель':'82','Лесные ягоды':'85','Вафля-попкорн':'86','Вишня-мята':'87'}.get(draft['name'])
                    if label=='матча':ext='425' if draft['name'] not in ['Матча Малина-Имбирь','Матча Яблоко-Черника'] else None
                    if 'лучше' in line['source_quantity']:issues.append('Противоречивая норма кофе: '+line['source_quantity']);continue
                    if not ext or ext not in links:issues.append(label+': нет однозначного складского ингредиента');continue
                    link=links[ext]
                    if q[1]!=link['unit']:issues.append(label+': единицы '+q[1]+' / '+link['unit']+' не совпадают');continue
                    lines.append((link['ingredient_id'],q[0]))
                if issues or not lines:report['review'].append(dict(name=p['name'],source=draft,issues=issues));continue
                if c.execute('SELECT 1 FROM recipes WHERE product_id=?',(p['id'],)).fetchone():report['review'].append(dict(name=p['name'],issues=['Уже существует рецептура; требуется сравнение версий']));continue
                rid=c.execute('INSERT INTO recipes(product_id,version,created) VALUES (?,1,?)',(p['id'],timestamp)).lastrowid
                for iid,q in lines:c.execute('INSERT INTO recipe_lines(recipe_id,ingredient_id,quantity,quantity_exact) VALUES (?,?,0,?)',(rid,iid,q))
                detail=dict(source=draft,technical_components=technical,milk_external_id=milk)
                c.execute('INSERT INTO recipe_source_details VALUES (?,?)',(rid,json.dumps(detail,ensure_ascii=False)))
                c.execute('INSERT INTO source_data_imports VALUES (?,?,?,?)',(key,actor,timestamp,json.dumps(dict(recipe_id=rid,product_id=p['id']),ensure_ascii=False)))
                report['recipes'].append(dict(name=p['name'],recipe_id=rid,lines=lines,source_row=draft['row'],sheet=draft['sheet']))
                c.execute("UPDATE recipe_import_drafts SET status='PUBLISHED' WHERE source_key=?",('live:'+draft['sheet']+':'+str(draft['row']),))
        report['source_recipes']=len(sources)
        c.execute('INSERT INTO audit(user_id,action,created) VALUES (?,?,?)',(actor,'Импорт исходных техкарт и начальных остатков: '+str(len(report['recipes']))+' рецептур, '+str(len(report['opening']))+' остатков',timestamp))
        assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        if apply:c.commit()
        else:c.rollback()
    except Exception:c.rollback();raise
    finally:c.close()
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--actor',required=True,type=int);p.add_argument('--apply',action='store_true');p.add_argument('--milk');p.add_argument('--untracked-water',action='store_true');p.add_argument('--report',required=True);a=p.parse_args()
    report=run(a.db,a.actor,a.apply,a.milk,a.untracked_water)
    Path(a.report).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:len(v) if isinstance(v,list) else v for k,v in report.items()},ensure_ascii=False))
