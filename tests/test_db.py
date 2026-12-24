import json
from pathlib import Path
import sys
def verify(path):
    runs=json.loads(Path(path).read_text())['runs']
    assert [r['engine'] for r in runs]==['pg','my','my','pg','pg','my']
    for r in runs:
        assert r['indexes']==10 and r['migration_ms']>0
        assert r['foreign_denials']>=8 and r['restored_a'] and r['preserved_b']
        assert r['auto_notes']==(r['engine']=='pg')
if __name__=='__main__':verify(sys.argv[1])
