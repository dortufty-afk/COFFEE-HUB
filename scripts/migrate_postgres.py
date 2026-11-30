"""One-time migration into an EMPTY target schema; never overwrites cloud rows."""
import argparse,sqlite3,json,hashlib,re
from pathlib import Path
import psycopg2 as psycopg
from psycopg2 import sql
from psycopg2.extensions import connection as BaseConnection
class MigrationConnection(BaseConnection):
    def execute(self,query,parameters=None,**options):
        cursor=self.cursor();cursor.execute(query,parameters);return cursor
    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()

def migrate(source,url,schema):
    if not re.fullmatch(r'[a-z][a-z0-9_]*',schema):raise ValueError('Invalid schema')
    src=sqlite3.connect('file:'+str(Path(source).resolve())+'?mode=ro',uri=True)
    assert src.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    tables=src.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    counts={}
    with psycopg.connect(url,connection_factory=MigrationConnection,connect_timeout=20,keepalives_idle=10,keepalives_interval=5,keepalives_count=3) as c:
        c.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(schema)))
        c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
        assert not c.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=%s LIMIT 1',(schema,)).fetchone(),'Target schema must be empty'
        commands=[];expected={};column_map={}
        for name,stmt in tables:
            commands.append(sql.SQL(re.sub(r'\bid INTEGER PRIMARY KEY\b','id BIGSERIAL PRIMARY KEY',stmt)))
            cols=[r[1] for r in src.execute('PRAGMA table_info('+name+')')];column_map[name]=cols
            rows=src.execute('SELECT * FROM '+name).fetchall();expected[name]=rows
            for offset in range(0,len(rows),100):
                values=sql.SQL(',').join(sql.SQL('({})').format(sql.SQL(',').join(sql.Literal(value) for value in row)) for row in rows[offset:offset+100])
                commands.append(sql.SQL('INSERT INTO {} ({}) VALUES {}').format(sql.Identifier(name),sql.SQL(',').join(map(sql.Identifier,cols)),values))
            if 'id' in cols:
                # Every plain id primary key was translated to BIGSERIAL above.
                commands.append(sql.SQL("PERFORM setval(pg_get_serial_sequence({},'id'),COALESCE((SELECT MAX(id) FROM {}),0)+1,false)").format(sql.Literal(schema+'.'+name),sql.Identifier(name)))
        block=sql.SQL('DO $coffee_migration$ BEGIN {}; END $coffee_migration$').format(sql.SQL(';\n').join(commands))
        c.execute(block)
        print('Atomic load completed; verifying snapshot',flush=True)
        pairs=[]
        for name,_ in tables:
            pairs.extend([sql.Literal(name),sql.SQL('(SELECT COALESCE(jsonb_agg(to_jsonb(t)),\'[]\'::jsonb) FROM {} t)').format(sql.Identifier(name))])
        actual=c.execute(sql.SQL('SELECT jsonb_build_object({})').format(sql.SQL(',').join(pairs))).fetchone()[0]
        digest=lambda data:hashlib.sha256(json.dumps(sorted(data,key=repr),ensure_ascii=False,default=str,separators=(',',':')).encode()).hexdigest()
        for name,rows in expected.items():
            result=[tuple(r[col] for col in column_map[name]) for r in actual[name]]
            assert digest(rows)==digest(result),'Read-back mismatch: '+name
            counts[name]=dict(rows=len(rows),sha256=digest(rows))
        print('Verified all tables',flush=True)
    src.close()
    return counts

if __name__=='__main__':
    import os
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--schema',required=True);p.add_argument('--report',required=True);a=p.parse_args()
    result=migrate(a.source,os.environ['DATABASE_URL'],a.schema)
    Path(a.report).write_text(json.dumps(result,indent=2),encoding='utf8')
    print('Verified migrated tables:',len(result),'rows:',sum(x['rows'] for x in result.values()))
