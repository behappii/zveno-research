"""Offline transcript verification and deterministic summaries. No Docker required."""
import argparse
import csv
import gzip
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
from statistics import median

from .db import check
from .tenant import BATCH, COUNTS, MODES, SOURCES, Tenant, plan


class Replay(Tenant):
    def __init__(self, spec, record):
        super().__init__(*spec)
        self.record = record
        self.name = record['commands'][0]['argv'][5]
        self.events = iter(record['commands'])
        self.dump_hash = None

    def docker(self, *args, sql=None, restore=None, dump=False, probe=False, denied=False):
        while True:
            e = next(self.events, None)
            check(e is not None, 'Truncated command log')
            check(e['argv'] == ['docker', *args] and e.get('sql') == sql, 'Command mismatch')
            check(math.isfinite(e['ms']) and e['ms'] > 0, 'Invalid time')
            self.data['commands'].append(e.copy())
            if not probe:
                break
            if e['rc'] == 0 and e['stdout'].strip() == '1':
                return True
        if denied:
            code = '42501' if self.pg else '1142'
            pattern = r'^ERROR:\s+42501:' if self.pg else r'^ERROR 1142 \(42000\)'
            check(e.get('permission_code') == code and e['rc'] == (3 if self.pg else 1)
                  and re.search(pattern, e['stderr'], re.M), 'Invalid denial')
        else:
            check(e['rc'] == 0 and 'permission_code' not in e, 'Unexpected failure')
        if dump:
            self.dump_hash = e['stdout_sha256']
            check(re.fullmatch('[a-f0-9]{64}', self.dump_hash) and e['size'] > 0, 'Invalid dump')
            # Only the length and digest of the stream are archived.
            return range(e['size'])
        if restore is not None:
            check(e['stdin_sha256'] == self.dump_hash, 'Different restore input')
        return e['stdout'].strip()

    def verify(self):
        self.run()
        check(next(self.events, None) is None, 'Extra command')
        for key, value in self.data.items():
            check(value == self.record[key], f'Derived field differs: {key}')
        return self.data


def verify(root):
    m = json.loads((root/'manifest.json').read_text())
    specs = list(plan(m['smoke']))
    check(m['complete'] and m['batch'] == BATCH and m['plan'] == list(map(list,specs)), 'Wrong plan')
    check(m['sources'] == {p:sha256(Path(p).read_bytes()).hexdigest() for p in SOURCES}, 'Source mismatch')
    check(len(list(root.glob('[0-9][0-9].json*'))) == len(specs), 'Wrong number of trials')
    runs = []
    for i, spec in enumerate(specs, 1):
        p = root/f'{i:02}.json'
        raw = p.read_bytes() if p.exists() else gzip.decompress(p.with_suffix('.json.gz').read_bytes())
        runs.append(Replay(spec, json.loads(raw)).verify())
    return runs


def summary(runs):
    rows = []
    for count in COUNTS:
        for mode in MODES:
            group = [r for r in runs if r['tenants']==count and r['mode']==mode]
            if not group:
                continue
            row = dict(tenants=count, mode=mode, trials=len(group),
                       foreign_denials=sum(r['foreign_denials'] for r in group),
                       recoveries=sum(r['restored_a'] and r['preserved_b'] for r in group),
                       auto_notes=all(r['auto_notes'] for r in group))
            for key in sorted(group[0]['metrics']):
                row[key] = median(r['metrics'][key] for r in group)
            rows.append(row)
    buf = io.StringIO()
    keys = list(rows[0]) + sorted(set().union(*rows)-set(rows[0]))
    writer = csv.DictWriter(buf, fieldnames=keys, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--write',action='store_true')
    args = parser.parse_args()
    runs = verify(args.root)
    result = summary(runs)
    dest = args.root/'summary.csv'
    if args.write:
        with dest.open('xb') as f:
            f.write(result)
    check(dest.read_bytes() == result, 'Summary mismatch')
    print(f'{len(runs)} verified trials, {sum(r["foreign_denials"] for r in runs)} foreign denials')
