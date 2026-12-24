"""Synthetic rights and selective recovery experiment. Requires local Docker images."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import time
from uuid import uuid4

IMAGES = {
    'pg': 'postgres@sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67',
    'my': 'mysql@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea',
}
SITES = 'abcdefghij'
ROLES = 'ab'
TABLES = ('entries', 'notes')
ORDER = ('pg', 'my', 'my', 'pg', 'pg', 'my')


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


class Trial:
    def __init__(self, report, engine, pair):
        self.pg = engine == 'pg'
        self.name = 'research-' + uuid4().hex
        self.admin = 'postgres' if self.pg else 'root'
        self.data = dict(engine=engine, pair=pair, image=IMAGES[engine],
                         commands=[], snapshots={}, foreign_denials=0, complete=False)
        report['runs'].append(self.data)

    def docker(self, *args, sql=None, restore=None, dump=False, probe=False, denied=False):
        argv = ['docker', *args]
        event = dict(argv=argv)
        self.data['commands'].append(event)
        if sql is not None:
            event['sql'] = sql
        if restore is not None:
            event['stdin_sha256'] = sha256(restore).hexdigest()
        start = time.monotonic_ns()
        try:
            result = subprocess.run(argv, capture_output=True, timeout=120,
                                    input=sql.encode() if sql is not None else restore)
        except subprocess.TimeoutExpired:
            event['timeout'] = True
            raise RuntimeError(f'Docker timeout on command {len(self.data["commands"])}') from None
        event.update(ms=(time.monotonic_ns() - start) / 1e6,
                     rc=result.returncode, stderr=result.stderr.decode())
        if dump:
            event.update(stdout_sha256=sha256(result.stdout).hexdigest(), size=len(result.stdout))
        else:
            event['stdout'] = result.stdout.decode()
        if probe:
            return result.returncode == 0 and result.stdout.strip() == b'1'
        if denied:
            pattern = r'^ERROR:\s+42501:' if self.pg else r'^ERROR 1142 \(42000\)'
            check(result.returncode == (3 if self.pg else 1)
                  and re.search(pattern, event['stderr'], re.M), f'Expected permission denial: {event}')
            event['permission_code'] = '42501' if self.pg else '1142'
        else:
            check(result.returncode == 0, f'Command {len(self.data["commands"])}: {event["stderr"]}')
        return result.stdout if dump else event['stdout'].strip()

    def client(self, user=None):
        user = user or self.admin
        if self.pg:
            return ['psql', '-XqAt', '-F', '\t', '-v', 'ON_ERROR_STOP=1', '-v', 'VERBOSITY=verbose',
                    '-U', user, '-d', 'lab']
        return ['mysql', '--protocol=socket', '--batch', '--skip-column-names',
                '-u', user, 'lab']

    def query(self, sql, role=None, denied=False):
        return self.docker('exec', '-i', self.name, *self.client(role), sql=sql, denied=denied)

    def start(self):
        env = (['POSTGRES_HOST_AUTH_METHOD=trust', 'POSTGRES_DB=lab'] if self.pg
               else ['MYSQL_ALLOW_EMPTY_PASSWORD=yes', 'MYSQL_DATABASE=lab'])
        self.docker('run', '--pull=never', '--network=none', '--name', self.name,
                    '-d', '-e', env[0], '-e', env[1], self.data['image'])
        daemon = 'postgres' if self.pg else 'mysqld'
        deadline = time.monotonic() + 60
        # The entrypoint starts and stops a temporary server during initialization.
        while not self.docker('exec', '-i', self.name, 'sh', '-c',
                              f'test "$(cat /proc/1/comm)" = {daemon} && exec "$@"',
                              'sh', *self.client(), sql='SELECT 1;', probe=True):
            check(time.monotonic() < deadline, 'Database startup timeout')
            time.sleep(1)
        self.data['version'] = self.query('SELECT version();')
        check(('17.12' if self.pg else '8.4.13') in self.data['version'], 'Unexpected version')

    def table(self, site, kind):
        return f'site_{site}{"." if self.pg else "_"}{kind}'

    def grant(self, site, kind):
        return f"GRANT SELECT, UPDATE ON lab.{self.table(site, kind)} TO '{site}'@'localhost';"

    def prepare(self):
        ddl = []
        for site in SITES:
            if self.pg:
                ddl.append(f'CREATE SCHEMA site_{site};')
            table = self.table(site, 'entries')
            values = ','.join(f"({i},'{site}')" for i in range(1, 101))
            ddl.extend([f'CREATE TABLE {table} (id INT PRIMARY KEY, marker VARCHAR(32));',
                        f'INSERT INTO {table} VALUES {values};'])
        for site in ROLES:
            if self.pg:
                ddl.extend([f'CREATE ROLE {site} LOGIN;',
                            f'GRANT USAGE ON SCHEMA site_{site} TO {site};',
                            f'GRANT SELECT, UPDATE ON ALL TABLES IN SCHEMA site_{site} TO {site};',
                            f'ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA site_{site} '
                            f'GRANT SELECT, UPDATE ON TABLES TO {site};'])
            else:
                ddl.extend([f"CREATE USER '{site}'@'localhost';", self.grant(site, 'entries')])
        self.query('\n'.join(ddl))
        self.permissions('entries', 'before')
        for site in SITES:
            table = self.table(site, 'notes')
            self.query(f'CREATE TABLE {table} (id INT PRIMARY KEY, marker VARCHAR(32)); '
                       f"INSERT INTO {table} VALUES (1,'{site}');")
        self.permissions('notes', 'initial', read_only=True)
        self.data['auto_notes'] = self.pg
        if not self.pg:
            self.query('\n'.join(self.grant(site, 'notes') for site in ROLES))
        self.permissions('notes', 'before')

    def permissions(self, kind, phase, read_only=False):
        for site, neighbor in zip(ROLES, ROLES[::-1]):
            own = self.table(site, kind)
            other = self.table(neighbor, kind)
            read = 'SELECT marker FROM {} WHERE id=1;'
            write = "UPDATE {} SET marker='{}' WHERE id=1;"
            denied = read_only and not self.pg
            marker = self.query(read.format(own), site, denied=denied)
            if not denied:
                expected = site if phase != 'after' else ('a_before' if site == 'a' else 'b_changed')
                check(marker == expected, f'Wrong marker: {marker}')
            self.query(read.format(other), site, denied=True)
            self.data['foreign_denials'] += 1
            if not read_only:
                value = f'{site}_{phase}'
                # After recovery roll the test write back to preserve the snapshots.
                sql = write.format(own, value) + read.format(own)
                if phase == 'after':
                    sql = 'BEGIN;' + sql + 'ROLLBACK;'
                check(self.query(sql, site) == value, 'Own update failed')
                self.query(write.format(other, 'foreign'), site, denied=True)
                self.data['foreign_denials'] += 1

    def migrate(self):
        self.query('\n'.join(f"CREATE INDEX marker_{s} ON {self.table(s, 'entries')} (marker);"
                             for s in SITES))
        self.data['migration_ms'] = self.data['commands'][-1]['ms']
        catalog = ("SELECT schemaname || '.' || tablename, indexname FROM pg_indexes "
                   "WHERE indexname LIKE 'marker_%' ORDER BY indexname;" if self.pg else
                   "SELECT table_name, index_name FROM information_schema.statistics "
                   "WHERE table_schema='lab' AND index_name LIKE 'marker_%' ORDER BY index_name;")
        rows = self.query(catalog).splitlines()
        sep = '\t'
        check(rows == [self.table(s, 'entries') + sep + 'marker_' + s for s in SITES],
              'Index catalog mismatch')
        self.data['indexes'] = len(rows)

    def snapshot(self, name):
        rows = {}
        self.data['snapshots'][name] = rows
        for site in ROLES:
            for kind in TABLES:
                table = self.table(site, kind)
                raw = self.query(f'SELECT id, marker FROM {table} ORDER BY id;')
                records = [line.split() for line in raw.splitlines()]
                rows[table] = dict(rows=records, sha256=sha256(raw.encode()).hexdigest())
                count = 100 if kind == 'entries' else 1
                check([r[0] for r in records] == list(map(str, range(1, count+1))), 'Missing rows')
        return rows

    def recovery(self):
        before = self.snapshot('backup')
        cmd = (['pg_dump', '-U', self.admin, '--schema=site_a', 'lab'] if self.pg else
               ['mysqldump', '-u', self.admin, '--single-transaction', '--no-tablespaces',
                '--set-gtid-purged=OFF', 'lab', 'site_a_entries', 'site_a_notes'])
        dump = self.docker('exec', self.name, *cmd, dump=True)
        check(dump, 'Empty dump')
        self.query('\n'.join(f"UPDATE {self.table(s,k)} SET marker='{s}_changed' WHERE id=1;"
                             for s in ROLES for k in TABLES))
        changed = self.snapshot('changed')
        for table in before:
            check(changed[table] != before[table], f'No change in {table}')
        self.query('DROP SCHEMA site_a CASCADE;' if self.pg else
                   'DROP TABLE site_a_entries, site_a_notes;')
        self.docker('exec', '-i', self.name, *self.client(), restore=dump)
        after = self.snapshot('restored')
        for site, key, reference in [('a', 'restored_a', before), ('b', 'preserved_b', changed)]:
            tables = [self.table(site, kind) for kind in TABLES]
            self.data[key] = all(after[t] == reference[t] for t in tables)
            check(self.data[key], f'Recovery mismatch: {site}')
        for kind in TABLES:
            self.permissions(kind, 'after')

    def run(self):
        try:
            self.start()
            self.prepare()
            self.migrate()
            self.recovery()
        finally:
            self.docker('rm', '-fv', self.name)
        self.data['complete'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New JSON file, also records incomplete attempts')
    parser.add_argument('--smoke', action='store_true', help='Run one pair only')
    args = parser.parse_args()
    report = dict(smoke=args.smoke, complete=False, runs=[],
                  started=datetime.now(timezone.utc).isoformat(),
                  script_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    with args.output.open('x') as out:
        try:
            for i, engine in enumerate(ORDER[:2] if args.smoke else ORDER):
                Trial(report, engine, i // 2 + 1).run()
            if not args.smoke:
                report['median_ms'] = {
                    e: median(r['migration_ms'] for r in report['runs'] if r['engine'] == e)
                    for e in IMAGES}
            report['complete'] = True
        except BaseException as exc:
            report['error'] = str(exc) or type(exc).__name__
            raise
        finally:
            json.dump(report, out, indent=2)
            out.write('\n')


if __name__ == '__main__':
    main()
