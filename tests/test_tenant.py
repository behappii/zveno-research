import copy
import json
from pathlib import Path
import unittest

from experiments.tenant import COUNTS, MODES, Tenant, plan
from experiments.tenant_verify import Replay


class TenantTests(unittest.TestCase):
    def test_positions(self):
        full = list(plan(False))
        self.assertEqual(len(set(full)), 27)
        for count in COUNTS:
            for i in range(3):
                order = [m for b,n,m in full if n == count]
                self.assertEqual(set(order[i::3]), set(MODES))

    def test_ddl(self):
        for mode in MODES:
            t = Tenant(1,50,mode)
            self.assertEqual(len(set(t.sites)),50)
            self.assertEqual('DEFAULT PRIVILEGES' in t.provision('a'),mode=='pg-schema')
            self.assertIn(t.table('a','entries'),t.provision('a'))
            self.assertNotEqual(t.table('a','entries'),t.table('b','entries'))

    def test_archive_rejects_changes(self):
        import gzip
        path = Path('results/tenant-mac/02.json.gz')
        if not path.exists():
            self.skipTest('No notebook archive')
        record = json.loads(gzip.decompress(path.read_bytes()))
        spec = (1,2,'pg-prefix')
        Replay(spec,record).verify()
        for field in ('foreign_denials','restored_a','auto_notes'):
            changed = copy.deepcopy(record)
            changed[field] = None
            with self.assertRaises(RuntimeError):
                Replay(spec,changed).verify()
        for key in ('stdin_sha256','permission_code','sql'):
            changed = copy.deepcopy(record)
            next(e for e in changed['commands'] if key in e)[key] = 'invalid'
            with self.assertRaises(RuntimeError):
                Replay(spec,changed).verify()
