import json,re,sqlite3
from pathlib import Path
root=Path('data/imports'); drafts=[]
def qty(v):
 m=re.match(r'^\s*(\d+(?:[,.]\d+)?)\s*(мл|гр|г|шт)',str(v),re.I)
 return {'amount':m.group(1).replace(',','.'),'unit':m.group(2)} if m else None
for filename in ['recipes-ttk.json','recipes-new.json','recipes-cold.json']:
 d=json.loads((root/filename).read_text(encoding='utf-8'));rows=d['values']
 if filename=='recipes-ttk.json':
  for start,end in [(0,9),(9,26)]:
   title='';headers=[];instruction=''
   for n,row in enumerate(rows):
    r=(row+[None]*26)[start:end]
    if r[0] and not re.match(r'^0[,.]\d',str(r[0])) and len(str(r[0]))<70:
     title=str(r[0]);headers=[];instruction=''
    if not r[0] and any(r[1:]):
     headers=r
     instruction=' '.join(str(v) for v in r if v and len(str(v))>70)
    if r[0] and re.match(r'^0[,.]\d',str(r[0])) and title:
     lines=[{'name':str(headers[i]) if i<len(headers) and headers[i] else 'Не указано','source_quantity':str(v),'parsed':qty(v)} for i,v in enumerate(r) if i and v and len(str(v))<70]
     drafts.append({'name':title,'size':str(r[0]),'sheet':d['range'].split('!')[0],'row':n+1,'lines':lines,'instructions':instruction})
 else:
  for n in range(len(rows)-2):
   row=rows[n]
   if len([v for v in row if v])==1 and row and row[0] and rows[n+1] and any(qty(v) for v in rows[n+2] if v):
    heads=rows[n+1];values=rows[n+2]
    lines=[{'name':str(heads[i]) if i<len(heads) and heads[i] else 'Не указано','source_quantity':str(v),'parsed':qty(v)} for i,v in enumerate(values) if v]
    instruction=' '.join(str(v) for v in heads if v and len(str(v))>70)
    if not instruction and n+3<len(rows):instruction=' '.join(str(v) for v in rows[n+3] if v and len(str(v))>70)
    drafts.append({'name':str(row[0]),'size':'','sheet':d['range'].split('!')[0],'row':n+1,'lines':lines,'instructions':instruction})
c=sqlite3.connect('data/coffee.db')
with c:
 c.execute('CREATE TABLE IF NOT EXISTS recipe_import_drafts (id INTEGER PRIMARY KEY,source_key TEXT UNIQUE,name TEXT,payload TEXT,status TEXT)')
 for draft in drafts:
  key=draft['sheet']+':'+str(draft['row'])+':'+draft['size']
  c.execute('INSERT OR IGNORE INTO recipe_import_drafts(source_key,name,payload,status) VALUES (?,?,?,?)',(key,draft['name'],json.dumps(draft,ensure_ascii=False),'REVIEW_REQUIRED'))
print('Recipe drafts:',len(drafts));print('Ambiguous lines:',sum(not l['parsed'] or l['name']=='Не указано' for d in drafts for l in d['lines']))
c.close()
(root/'recipe-drafts.json').write_text(json.dumps(drafts,ensure_ascii=False,indent=2),encoding='utf-8')
