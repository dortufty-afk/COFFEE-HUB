"""Import original reports into an isolated database; do not replay historical movements."""
from pathlib import Path
import sqlite3,json
from decimal import Decimal,ROUND_HALF_UP
ROOT=Path(__file__).resolve().parents[1]
source=sqlite3.connect(ROOT/'data/local.db')
target_path=ROOT/'data/coffee.db'
if target_path.exists(): raise SystemExit('coffee.db exists; refusing to overwrite')
c=sqlite3.connect(target_path);source.backup(c);source.close()
stage=sqlite3.connect(ROOT/'data/imports/quickresto-2026-11-29/staging.db')
try:
 with c:
  # Only the NEW isolated copy is cleared. Preserve account access, not demo accounting.
  for table in ['sale_lines','sale_payments','sales','return_lines','returns','sale_recipe_snapshots','movements','ingredient_movements','recipe_lines','recipes','ingredients','products','stock_document_lines','stock_documents','shifts','drafts','audit']:
   c.execute('DELETE FROM '+table)
  c.executescript('CREATE TABLE IF NOT EXISTS imported_catalog (kind TEXT,external_id TEXT,name TEXT,category TEXT,unit TEXT,balance TEXT,cost TEXT,product_id INTEGER,payload TEXT,PRIMARY KEY(kind,external_id));CREATE TABLE IF NOT EXISTS import_archive (file_hash TEXT,sheet TEXT,row_number INTEGER,payload TEXT,PRIMARY KEY(file_hash,sheet,row_number));CREATE TABLE IF NOT EXISTS import_files (file_hash TEXT PRIMARY KEY,name TEXT);')
  counts={}
  for filename,h in stage.execute('SELECT name,hash FROM files'):
   c.execute('INSERT INTO import_files VALUES (?,?)',(h,filename))
   for sheet,n,payload in stage.execute('SELECT sheet,row_number,payload FROM rows WHERE hash=? ORDER BY row_number',(h,)):
    c.execute('INSERT INTO import_archive VALUES (?,?,?,?)',(h,sheet,n,payload))
    r=json.loads(payload)
    kind='dish' if filename.startswith('Блюда') else 'ingredient' if filename.startswith('Ингредиенты') else 'modifier' if filename.startswith('Модификаторы') else None
    if not kind or not r.get('C','').isdigit():continue
    pid=None
    if kind=='dish':
     price=int((Decimal(r.get('D','0'))*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
     pid=c.execute('INSERT INTO products(name,category,price,stock) VALUES (?,?,?,0)',(r['B'],r.get('K') or 'Без группы',price)).lastrowid
    unit=r.get('F','') if kind=='dish' else r.get('E','')
    balance=r.get('E','0') if kind=='dish' else r.get('D','0')
    cost=r.get('H','') if kind=='modifier' else r.get('G','')
    c.execute('INSERT INTO imported_catalog VALUES (?,?,?,?,?,?,?,?,?)',(kind,r['C'],r['B'],r.get('K' if kind!='ingredient' else 'I',''),unit,balance,cost,pid,payload))
    counts[kind]=counts.get(kind,0)+1
  c.execute("INSERT INTO audit(user_id,action,created) VALUES (NULL,'Импорт Quick Resto: исторические документы сохранены без проведения',datetime('now'))")
  if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('Integrity failed')
 (ROOT/'data/imports/quickresto-2026-11-29/import-result.json').write_text(json.dumps(counts),encoding='utf-8')
 print(counts)
finally:c.close();stage.close()
