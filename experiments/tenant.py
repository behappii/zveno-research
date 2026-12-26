"""Additional tenant comparison. Run from repository root with python3 -m experiments.tenant."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from time import monotonic_ns

from .db import Trial, ROLES, TABLES, check

MODES = ('pg-schema', 'pg-prefix', 'my-prefix')
COUNTS = (2, 10, 50)
SOURCES = ('experiments/db.py', 'experiments/tenant.py', 'docs/tenant-protocol.md')
BATCH = 500


def plan(smoke):
    for block in range(1 if smoke else 3):
        for j in range(1 if smoke else 3):
            n = COUNTS[(j + block) % 3]
            for i in range(3):
                yield block + 1, n, MODES[(i + j + 2 * block) % 3]


class Tenant(Trial):
    def __init__(self, block, n, mode):
        super().__init__({'runs': []}, mode[:2], block)
        self.schema = mode == 'pg-schema'
        self.sites = list(ROLES) + [f't{i:02}' for i in range(3, n+1)]
        self.data.update(mode=mode, tenants=n, metrics={}, samples={})
        self.metrics = self.data['metrics']

    def table(self, site, kind):
        if self.schema:
            return f'site_{site}.{kind}'
        return ('public.' if self.pg else '') + f'site_{site}_{kind}'

    def privilege(self, site, kind):
        if self.pg:
            return f'GRANT SELECT, UPDATE ON {self.table(site,kind)} TO {site};'
        return self.grant(site, kind)

    def provision(self, site):
        sql = []
        if self.schema:
            sql.append(f'CREATE SCHEMA site_{site};')
        table = self.table(site, 'entries')
        values = ','.join(f"({i},'{site}')" for i in range(1,101))
        sql += [f'CREATE TABLE {table} (id INT PRIMARY KEY, marker VARCHAR(32));',
                f'INSERT INTO {table} VALUES {values};']
        if self.pg:
            sql += [f'CREATE ROLE {site} LOGIN;',
                    f'GRANT USAGE ON SCHEMA {"site_"+site if self.schema else "public"} TO {site};']
        else:
            sql.append(f"CREATE USER '{site}'@'localhost';")
        sql.append(self.privilege(site, 'entries'))
        if self.schema:
            sql.append(f'ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA site_{site} '
                       f'GRANT SELECT, UPDATE ON TABLES TO {site};')
        return '\n'.join(sql)

    def measure(self, key, sql):
        value = self.query(sql)
        event = self.data['commands'][-1]
        event['metric'] = key
        self.metrics[key] = event['ms']
        return value

    def memory(self, phase):
        raw = self.docker('exec', self.name, 'sh', '-ec',
                          'cat /sys/fs/cgroup/memory.current; grep "^anon " /sys/fs/cgroup/memory.stat')
        total, anon = raw.splitlines()
        self.metrics[phase + '_bytes'] = int(total)
        self.metrics[phase + '_anon_bytes'] = int(anon.split()[1])

    def prepare(self):
        self.measure('provision_ms', '\n'.join(map(self.provision, self.sites)))
        self.permissions('entries', 'before')
        self.measure('notes_ms', '\n'.join(
            f'CREATE TABLE {self.table(s,"notes")} (id INT PRIMARY KEY, marker VARCHAR(32)); '
            f"INSERT INTO {self.table(s,'notes')} VALUES (1,'{s}');" for s in self.sites))
        for site, other in zip(ROLES, ROLES[::-1]):
            own = self.query(f'SELECT marker FROM {self.table(site,"notes")} WHERE id=1;',
                             site, denied=not self.schema)
            if self.schema:
                check(own == site, 'Wrong new table marker')
            self.query(f'SELECT marker FROM {self.table(other,"notes")} WHERE id=1;', site, denied=True)
            self.data['foreign_denials'] += 1
        self.data['auto_notes'] = self.schema
        if not self.schema:
            self.measure('grant_ms', '\n'.join(self.privilege(s,'notes') for s in self.sites))
        self.permissions('notes', 'before')
        self.measure('index_ms', '\n'.join(
            f'CREATE INDEX marker_{s} ON {self.table(s,"entries")} (marker);' for s in self.sites))
        catalog = ("SELECT schemaname || '.' || tablename, indexname FROM pg_indexes "
                   "WHERE indexname LIKE 'marker_%' ORDER BY indexname;" if self.pg else
                   "SELECT table_name, index_name FROM information_schema.statistics "
                   "WHERE table_schema='lab' AND index_name LIKE 'marker_%' ORDER BY index_name;")
        check(self.query(catalog).splitlines() ==
              [self.table(s,'entries')+'\tmarker_'+s for s in self.sites], 'Index catalog mismatch')
        self.data['indexes'] = len(self.sites)

    def workload(self):
        # Same statement count, one client per batch, autocommit. Reserve id=1 for rights tests.
        expected = {}
        def batch(kind, count, label):
            lines, result = [], []
            for i in range(count):
                site = self.sites[i % len(self.sites)]
                row = 2 + i // len(self.sites) % 99
                table = self.table(site, 'entries')
                if kind == 'read':
                    lines.append(f'SELECT marker FROM {table} WHERE id={row};')
                    result.append(expected.get((site,row),site))
                else:
                    value = f'{site}_{label}_{i}'
                    lines.append(f"UPDATE {table} SET marker='{value}' WHERE id={row};")
                    expected[site,row] = value
            return '\n'.join(lines), result
        for kind in ('read', 'write'):
            samples = self.data['samples'][kind] = []
            for r in range(4):
                sql, rows = batch(kind, BATCH if r else 50, r)
                check(self.query(sql).splitlines() == rows, 'Unexpected workload output')
                event = self.data['commands'][-1]
                event.update(batch=kind, repetition=r)
                if r:
                    samples.append(event['ms'])
                if kind == 'write':
                    sql, rows = batch('read', BATCH if r else 50, r)
                    check(self.query(sql).splitlines() == rows, 'Write validation failed')
            self.metrics[kind + '_ms'] = median(samples)

    def recovery(self):
        before = self.snapshot('backup')
        tables = [self.table('a',k) for k in TABLES]
        if self.pg:
            targets = ['--schema=site_a'] if self.schema else ['--table='+t for t in tables]
            args = ['pg_dump', '-U', self.admin, *targets, 'lab']
        else:
            args = ['mysqldump','-u',self.admin,'--single-transaction','--no-tablespaces',
                    '--set-gtid-purged=OFF','lab',*tables]
        dump = self.docker('exec',self.name,*args,dump=True)
        check(dump, 'Empty dump')
        self.metrics.update(dump_ms=self.data['commands'][-1]['ms'], dump_bytes=len(dump))
        self.query('\n'.join(f"UPDATE {self.table(s,k)} SET marker='{s}_changed' WHERE id=1;"
                             for s in ROLES for k in TABLES))
        changed = self.snapshot('changed')
        check(all(changed[t] != before[t] for t in before), 'Missing update')
        self.measure('drop_ms','DROP SCHEMA site_a CASCADE;' if self.schema else
                     'DROP TABLE ' + ', '.join(tables) + ';')
        self.docker('exec','-i',self.name,*self.client(),restore=dump)
        self.metrics['restore_ms'] = self.data['commands'][-1]['ms']
        after = self.snapshot('restored')
        for s, ref, flag in [('a',before,'restored_a'),('b',changed,'preserved_b')]:
            check(all(after[self.table(s,k)] == ref[self.table(s,k)] for k in TABLES),flag)
            self.data[flag] = True
        for k in TABLES:
            self.permissions(k, 'after')

    def run(self):
        try:
            self.start()
            self.memory('idle')
            self.prepare()
            self.memory('ready')
            self.workload()
            self.memory('loaded')
            self.recovery()
            check(self.data['foreign_denials'] == 18, 'Incomplete checks')
        finally:
            self.docker('rm','-fv',self.name)
        self.data['complete'] = True


def now():
    return datetime.now(timezone.utc).isoformat()


def info(*args):
    return subprocess.check_output(args, text=True).strip()


def power():
    return info('pmset','-g','batt').splitlines()[0] if platform.system() == 'Darwin' else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    manifest = dict(start=now(), smoke=args.smoke, batch=BATCH, platform=platform.platform(),
                    cpu=info('sysctl','-n','machdep.cpu.brand_string') if platform.system()=='Darwin'
                    else next(x.split(':')[-1].strip() for x in Path('/proc/cpuinfo').read_text().splitlines()
                              if x.startswith('model name')),
                    docker=info('docker','info','--format','{{.ServerVersion}} {{.Architecture}} {{.NCPU}} {{.MemTotal}}'),
                    power_start=power(), python=platform.python_version(), base=info('git','rev-parse','HEAD'),
                    sources={p:sha256(Path(p).read_bytes()).hexdigest() for p in SOURCES},
                    plan=list(plan(args.smoke)), complete=False)
    def save(name, value):
        (out/name).write_text(json.dumps(value,indent=2)+'\n')
    save('manifest.json',manifest)
    for i, args in enumerate(manifest['plan'], 1):
        trial = Tenant(*args)
        print(now(),i,args,flush=True)
        start = monotonic_ns()
        try:
            trial.run()
        finally:
            trial.data.update(elapsed_ms=(monotonic_ns()-start)/1e6,power=power())
            save(f'{i:02}.json',trial.data)
    manifest.update(complete=True,end=now(),power_end=power())
    save('manifest.json',manifest)


if __name__ == '__main__':
    main()
