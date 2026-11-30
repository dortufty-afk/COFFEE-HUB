"""Restore the authorized test snapshot from encrypted deployment configuration once."""
import os,base64,lzma,json,hashlib,re
from psycopg2 import sql

def initialize_cloud(engine):
    encoded=os.getenv('COFFEE_INITIAL_SEED')
    if not encoded:return
    payload=lzma.decompress(base64.b64decode(encoded))
    if len(payload)>10_000_000:raise RuntimeError('Initial snapshot too large')
    digest=hashlib.sha256(payload).hexdigest();tables=json.loads(payload)
    with engine.begin() as connection:
        raw=connection.connection.driver_connection
        with raw.cursor() as cursor:
            cursor.execute("SELECT to_regclass('public.coffee_seed_manifest')")
            if cursor.fetchone()[0]:
                cursor.execute('SELECT source_hash FROM coffee_seed_manifest')
                if cursor.fetchone()[0]!=digest:raise RuntimeError('Snapshot differs; automatic overwrite is forbidden')
                return
            cursor.execute("SELECT 1 FROM information_schema.tables WHERE table_schema='public' LIMIT 1")
            if cursor.fetchone():raise RuntimeError('Cloud database is not empty; refusing to overwrite')
            commands=[]
            for table in tables:
                name=table['name'];cols=table['columns'];rows=table['rows']
                if not re.fullmatch(r'[a-z_]+',name):raise RuntimeError('Invalid snapshot table')
                commands.append(sql.SQL(re.sub(r'\bid INTEGER PRIMARY KEY\b','id BIGSERIAL PRIMARY KEY',table['ddl'])))
                for offset in range(0,len(rows),100):
                    values=sql.SQL(',').join(sql.SQL('({})').format(sql.SQL(',').join(map(sql.Literal,row))) for row in rows[offset:offset+100])
                    commands.append(sql.SQL('INSERT INTO {} ({}) VALUES {}').format(sql.Identifier(name),sql.SQL(',').join(map(sql.Identifier,cols)),values))
                if 'id' in cols:commands.append(sql.SQL("PERFORM setval(pg_get_serial_sequence({},'id'),COALESCE((SELECT MAX(id) FROM {}),0)+1,false)").format(sql.Literal('public.'+name),sql.Identifier(name)))
            commands.append(sql.SQL('CREATE TABLE coffee_seed_manifest (source_hash TEXT PRIMARY KEY,created TIMESTAMPTZ NOT NULL DEFAULT now())'))
            commands.append(sql.SQL('INSERT INTO coffee_seed_manifest(source_hash) VALUES ({})').format(sql.Literal(digest)))
            cursor.execute(sql.SQL('DO $coffee_restore$ BEGIN {}; END $coffee_restore$').format(sql.SQL(';\n').join(commands)))
            # Verify exact contents, not merely table counts, before the transaction commits.
            pairs=[]
            for table in tables:
                pairs.extend([sql.Literal(table['name']),sql.SQL("(SELECT COALESCE(jsonb_agg(to_jsonb(t)),'[]'::jsonb) FROM {} t)").format(sql.Identifier(table['name']))])
            cursor.execute(sql.SQL('SELECT jsonb_build_object({})').format(sql.SQL(',').join(pairs)))
            actual=cursor.fetchone()[0]
            canonical=lambda rows:json.dumps(sorted(rows,key=repr),ensure_ascii=False,separators=(',',':'))
            for table in tables:
                restored=[[r[col] for col in table['columns']] for r in actual[table['name']]]
                if canonical(table['rows'])!=canonical(restored):raise RuntimeError('Restored snapshot differs: '+table['name'])
