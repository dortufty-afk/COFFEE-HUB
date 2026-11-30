"""Offline copy and restore; never overwrite an existing database."""
import argparse, sqlite3
from pathlib import Path
parser=argparse.ArgumentParser()
parser.add_argument('source',type=Path)
parser.add_argument('destination',type=Path)
a=parser.parse_args()
if not a.source.is_file(): parser.error('Source database does not exist')
if a.destination.exists(): parser.error('Destination already exists; choose a new file')
a.destination.parent.mkdir(parents=True,exist_ok=True)
source=sqlite3.connect(a.source.resolve().as_uri()+'?mode=ro',uri=True)
destination=sqlite3.connect(a.destination)
try:
    if source.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('Source integrity check failed')
    source.backup(destination)
    if destination.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('Destination integrity check failed')
finally:
    source.close();destination.close()
print('Verified database copy:',a.destination)
