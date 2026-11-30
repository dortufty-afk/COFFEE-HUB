"""Small explicit SQL differences between local SQLite and hosted PostgreSQL."""
import re
from types import SimpleNamespace
from sqlalchemy import create_engine, text as sql_text, inspect, event
from sqlalchemy.pool import NullPool

def build_engine(url):
    if url.startswith(('postgres://','postgresql://')):
        url=re.sub(r'^postgres(?:ql)?://','postgresql+psycopg2://',url)
    hosted=url.startswith('postgresql')
    engine=create_engine(url,**({'poolclass':NullPool,'connect_args':{'connect_timeout':15}} if hosted else {'connect_args':{'check_same_thread':False}}))
    if hosted:
        # Serialize this single-cafe test instance, including bootstrap DDL and mutations.
        @event.listens_for(engine,'begin')
        def lock_transaction(connection):
            connection.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '30s'")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
            connection.exec_driver_sql('SELECT pg_advisory_xact_lock(734019862)')
    return engine

def statement(sql,hosted=False):
    if hosted:
        if sql.startswith('CREATE TABLE'):
            sql=re.sub(r'\bid INTEGER PRIMARY KEY\b','id BIGSERIAL PRIMARY KEY',sql)
        sql=re.sub(r'COALESCE\(((?:\w+\.)?\w+_exact),((?:\w+\.)?\w+)\)',r'COALESCE(\1,CAST(\2 AS TEXT))',sql)
    return sql_text(sql)

def columns(connection,table):
    return [x['name'] for x in inspect(connection).get_columns(table)]

def insert_record(connection,query,parameters):
    if connection.dialect.name=='postgresql':
        return SimpleNamespace(lastrowid=connection.execute(sql_text(str(query)+' RETURNING id'),parameters).scalar_one())
    return connection.execute(query,parameters)
