"""Create ingredients without adopting obsolete stock balances; retain exact source prices."""
import sys,json,sqlite3
from pathlib import Path
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from backend.app import engine
c=sqlite3.connect(ROOT/'data/coffee.db');counts={'created':0,'existing':0,'issues':[]}
with c:
 for external,name,unit,balance,cost in c.execute("SELECT external_id,name,unit,balance,cost FROM imported_catalog WHERE kind='ingredient'").fetchall():
  old=c.execute('SELECT ingredient_id FROM ingredient_import_links WHERE external_id=?',(external,)).fetchone()
  if old: counts['existing']+=1;continue
  target={'кг':('г',Decimal(1000)),'л':('мл',Decimal(1000)),'шт':('шт',Decimal(1))}.get(unit)
  if not target:counts['issues'].append({'id':external,'reason':'Unsupported unit','unit':unit});continue
  if c.execute('SELECT id FROM ingredients WHERE name=?',(name,)).fetchone():counts['issues'].append({'id':external,'reason':'Name conflict','name':name});continue
  exact=str(Decimal(cost or '0')*100/target[1])
  iid=c.execute('INSERT INTO ingredients(name,unit,stock,cost_per_unit,cost_exact) VALUES (?,?,0,0,?)',(name,target[0],exact)).lastrowid
  c.execute('INSERT INTO ingredient_import_links VALUES (?,?,?,?,?)',(external,iid,balance,unit,cost))
  c.execute("INSERT INTO audit(user_id,action,created) VALUES (NULL,?,datetime('now'))",('Импорт ингредиента '+external+'; начальный остаток не принят',))
  counts['created']+=1
assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
c.close();(ROOT/'data/imports/ingredient-import-result.json').write_text(json.dumps(counts,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(counts,ensure_ascii=True))
