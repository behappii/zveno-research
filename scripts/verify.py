"""Recompute the research tables offline, using only Python's standard library."""
import argparse
import csv
import gzip
import io
import json
import re
from hashlib import sha256
from pathlib import Path
from statistics import median

PHASES = ('first', 'idle1', 'connect', 'warm', 'normal', 'peak', 'idle2', 'reopen')


def check(ok, label):
    if not ok:
        raise ValueError(label)


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def timings(values):
    ordered = sorted(values)
    count = len(ordered)
    return dict(count=count, p50Us=ordered[(50*count-1)//100], p95Us=ordered[(95*count-1)//100])


def validate(rows, n, profile, repeat=None):
    """Check the schedule independently of the generator's counters."""
    check(profile in ('full', 'smoke', 'extended') and n in (1, 10, 50), 'profile')
    check(rows and rows[-1].get('kind') == 'result', 'missing final result')
    end = rows[-1]
    check(end.get('ok') and end.get('errors') == end.get('skipped') == 0
          and end.get('foreign') is False, 'failed result')
    phase = None
    starts = {}
    groups = {name: [] for name in PHASES}
    durations = {}
    for r in rows[:-1]:
        name = r['phase']
        if r['kind'] == 'phase':
            if r['event'] == 'start':
                check(phase is None and name in groups and name not in starts, 'phase order')
                phase = name
                starts[name] = r['at']
            else:
                check(r['event'] == 'end' and phase == name, 'unexpected phase end')
                durations[name] = r['durationUs']
                check(abs((r['at']-starts[name])*1000 - r['durationUs']) < 2_000_000,
                      f'{name} clock discontinuity')
                phase = None
            continue
        check(name == phase and r['kind'] == ('connect' if phase == 'connect' else 'op'),
              'unexpected record')
        check(r['ok'] and r['error'] is None and 0 <= r['durationUs'] <= 5_000_000,
              f'{name} error or timeout')
        groups[name].append(r)
    check(tuple(starts) == PHASES and phase is None, 'incomplete phases')
    for name in ('idle1', 'idle2'):
        check(not groups[name] and durations[name] >= (1 if profile == 'smoke' else 60)*1e6 - 5000,
              'idle phase')
    clients = sorted(groups['connect'], key=lambda r: r['client'])
    check([r['client'] for r in clients] == list(range(10)), 'WS clients')
    if repeat is None:
        repeat = clients[0]['site']//10 + 1
    check(repeat in (1, 2, 3) and all(c['site'] == (c['client']+10*(repeat-1)) % n
                                      for c in clients), 'WS rotation')

    total = http = ws = 0
    metrics = {}
    for name in ('first', 'warm', 'normal', 'peak', 'reopen'):
        walk = name in ('first', 'reopen')
        ops = sorted(groups[name], key=lambda r: r['id'])
        seconds = 1 if profile == 'smoke' else {
            'warm': 30, 'normal': 900 if profile == 'extended' else 120, 'peak': 60
        }.get(name)
        rate = 100 if name == 'peak' else 20
        count = n if walk else seconds * rate
        if not walk:
            check(durations[name] >= seconds*1e6 - 5000, f'{name} short window')
        check(len(ops) == (n if walk else count + count//10), f'{name} count')
        expected = []
        for i in range(count):
            if walk:
                expected.append(('http', i, 0, None))
            else:
                planned = i * (1_000_000//rate)
                expected.append(('http', http % n, http//n % 100, planned))
                http += 1
                if i % 10 == 0:
                    expected.append(('ws', clients[ws%10]['site'], ws%10, planned))
                    ws += 1
        for r, (protocol, site, target, planned) in zip(ops, expected):
            total += 1
            check(r['id'] == total and r['protocol'] == protocol and r['site'] == site,
                  f'{name} operation {total}')
            check(r['marker'] == r['expected'] == f'SITE_{site}_END', f'foreign marker {total}')
            check((r['page'] == target and r['status'] == 200) if protocol == 'http'
                  else (r['client'] == target and r['status'] is None), f'{name} response {total}')
            check((walk or r['plannedUs'] == planned) and r['lagUs'] == r['startUs'] - r['plannedUs']
                  and r['startUs'] >= 0 and r['inWindow'] == (walk or r['startUs'] < seconds*1e6),
                  f'{name} schedule {total}')
        metrics[name] = {}
        for protocol in ('http',) if walk else ('http','ws'):
            part = [r for r in ops if r['protocol'] == protocol]
            sent = sum(r['inWindow'] for r in part)
            check(sent * 100 >= 99 * len(part), f'{name} {protocol} missed window')
            metrics[name][protocol] = dict(timings([r['durationUs'] for r in part]),
                                            inWindow=sent, maxLagUs=max(r['lagUs'] for r in part))
    check(end['planned'] == end['completed'] == total, 'operation totals')
    return dict(operations=total, errors=0, skipped=0, phases=metrics)


def trial_summary(path, n, profile, repeat=None):
    path = Path(path)
    if repeat is None:
        match = re.fullmatch(r'(?:current|ondemand)-\d+-([123])', path.name)
        repeat = 3 if profile == 'extended' else int(match[1]) if match else None
    raw = path/'ops.jsonl'
    with (raw.open() if raw.exists() else gzip.open(path/'ops.jsonl.gz', 'rt')) as f:
        rows = [json.loads(line) for line in f]
    result = validate(rows, n, profile, repeat)
    ready = read(path/'ready.json')
    check(0 < ready['migrationMs'] <= 120000 and 0 < ready['startupMs'] <= 60000, 'readiness')
    result.update(migrationMs=ready['migrationMs'], startupMs=ready['startupMs'])
    samples = [json.loads(line) for line in (path/'samples.jsonl').read_text().splitlines()]
    check(samples and all(s['rssKiB'] and s['rssKiB'] > 0 and s['cpuTicks'] >= 0
                          for s in samples), 'invalid resource readings')
    check(all(0 < b['at']-a['at'] < 3000 and b['cpuTicks'] >= a['cpuTicks']
              for a,b in zip(samples,samples[1:])), 'monitoring gap')
    check(samples[0]['at'] <= rows[0]['at'] + 2000 and samples[-1]['at'] >= rows[-1]['at'] - 2000,
          'monitoring coverage')
    connections = {}
    peak = peak_apps = 0
    events = read(path/'events.json')
    for _, pid, user, action in events:
        if action == 1:
            check(pid not in connections, 'duplicate connection')
            connections[pid] = user
        else:
            check(action == -1 and connections.pop(pid, None) == user, 'unpaired disconnection')
        peak = max(peak, len(connections))
        peak_apps = max(peak_apps, sum(u.startswith('app_') for u in connections.values()))
    check(peak_apps > 0 and not connections, 'incomplete connection events')
    result.update(peakConnections=peak, peakAppConnections=peak_apps, samples=len(samples),
                  peakRssKiB=max(r['rssKiB'] for r in samples), cpuTicks=samples[-1]['cpuTicks']-samples[0]['cpuTicks'])
    for idle, next_phase in [('idle1','connect'), ('idle2','reopen')]:
        cutoff = next(r['at'] for r in rows if r['phase'] == next_phase and r['kind'] == 'phase')
        snapshot = next((s for s in reversed(samples) if s['at'] < cutoff), None)
        check(snapshot and cutoff-snapshot['at'] < 3000, f'missing snapshot {idle}')
        roles = snapshot['roles']
        result[idle] = dict(connections=sum(roles.values()),
                            appConnections=sum(c for u,c in roles.items() if u.startswith('app_')))
    return result


def isolation(path):
    report = read(path/'isolation.json')
    check(report['unknown'] == 421 and len(report['sites']) == len(report['wrongConnections']) == 2,
          'isolation structure')
    expected = []
    for i, site in enumerate(report['sites']):
        host = f'site{i}.test'
        marker = f'SITE_{i}_END'
        check(site['host'] == host and site['marker'] == marker and site['role'] == f'iso_app_{i}'
              and site['session'] == {'own':200,'foreign':401}
              and site['draftStatus'] == 404 and site['publishStatus'] == 200
              and site['denied'] == {'SELECT':'42501','DELETE':'42501'}
              and site['before'] == site['after'] and len(site['before']) == 1
              and site['before'][0]['title'] == marker and site['before'][0]['slug'] == 'about'
              and site['before'][0]['id'] == site['id'] == report['sites'][0]['id'], 'isolation')
        wrong = report['wrongConnections'][i]
        check(wrong['host'] == host and wrong['marker'] == f'SITE_{1-i}_END'
              and wrong['status'] == 200 and wrong['role'] == f'iso_app_{1-i}'
              and wrong['rejected'], 'wrong connection control')
        expected.append(dict(host=host, status=200, marker=marker))
    check(report['pairs'] == [expected]*100, 'parallel requests')
    return dict(pairs=100, unknown=421, sqlDenials=4, foreignSessionsRejected=2, wrongConnectionsRejected=2)


def database(path, smoke):
    report = read(path/'db.json')
    order = ['pg','my'] if smoke else ['pg','my','my','pg','pg','my']
    runs = report['runs']
    check(report['smoke'] == smoke and report['complete']
          and [r['engine'] for r in runs] == order, 'database order')
    result = {}
    for i, r in enumerate(runs):
        engine = r['engine']
        pg = engine == 'pg'
        check(r['complete'] and r['pair'] == i//2+1 and r['indexes'] == 10
              and 0 < r['migration_ms'] <= 120000 and r['auto_notes'] == pg
              and r['foreign_denials'] == 18 and r['restored_a'] and r['preserved_b'],
              f'{engine} run {i}')
        denied = [c for c in r['commands'] if 'permission_code' in c]
        check(len(denied) == (18 if pg else 20) and all(c['rc'] != 0 and
              c['permission_code'] == ('42501' if pg else '1142') for c in denied), 'denial codes')
        snapshots = r['snapshots']
        for site in ('a', 'b'):
            for table,count in [('entries',100), ('notes',1)]:
                key = 'site_' + site + ('.' if pg else '_') + table
                for state in ('backup', 'changed', 'restored'):
                    data = snapshots[state][key]
                    check([row[0] for row in data['rows']] == [str(j+1) for j in range(count)], key)
                    text = '\n'.join('\t'.join(row) for row in data['rows'])
                    check(sha256(text.encode()).hexdigest() == data['sha256'], f'{key} hash')
                check(snapshots['backup'][key] != snapshots['changed'][key]
                      and snapshots['restored'][key] == snapshots['backup' if site=='a' else 'changed'][key],
                      f'{key} restoration')
        item = result.setdefault(engine, dict(migrationMs=[], autoNotes=pg, foreignDenials=0, recoveries=0))
        item['migrationMs'].append(r['migration_ms'])
        item['foreignDenials'] += r['foreign_denials']
        item['recoveries'] += 1
    for engine, item in result.items():
        item['medianMs'] = median(item['migrationMs'])
        if not smoke:
            check(report['median_ms'][engine] == item['medianMs'], 'database median')
    return result


def writes(path, smoke):
    result = {}
    warm, count = (2,5) if smoke else (10,100)
    for keys in ('common', 'split'):
        control = read(path/f'{keys}-control.json')
        locks = read(path/f'{keys}-locks.json')
        check(locks['keys'] == control['keys'] == keys and locks['same'] == '55P03'
              and locks['other'] == ('55P03' if keys == 'common' else 'published')
              and control['after_sha256'] == locks['sha256']
              and control['before_sha256'] == '4f46af284484ad1635488c93937708e3e1e80dfba8ca315cf38ca1e7d6f9c51c'
              and sha256(control['patch'].encode()).hexdigest() == control['patch_sha256']
              and bool(control['patch']) == (keys == 'common'), 'key control')
        for repeat in (1,2):
            name = f'{keys}-{repeat}'
            with (path/f'{name}.csv').open(newline='') as f:
                rows = list(csv.DictReader(f))
            check(len(rows) == 2*(warm+count), f'{name} row count')
            metrics = result[name] = {}
            offset = 0
            for condition in (('idle','busy') if repeat == 1 else ('busy','idle')):
                start = int(rows[offset]['planned_us'])
                for phase, size in [('warmup',warm), ('measure',count)]:
                    part = rows[offset:offset+size]
                    offset += size
                    for i, row in enumerate(part,1):
                        check(row['keys'] == keys and int(row['repeat']) == repeat and row['phase'] == phase
                              and row['condition'] == condition and int(row['index']) == i and not row['error']
                              and 0 < int(row['duration_us']) <= 5_000_000 and int(row['planned_us']) == start
                              and int(row['start_us']) >= start and 0 <= int(row['advisory']) <= int(row['probes']),
                              f'{name} {phase} {condition} {i}')
                        start += 30000
                    completed = int(part[-1]['a_completed'])
                    check(completed > 0 if condition == 'busy' else completed == 0, 'writer A')
                probes = sum(int(r['probes']) for r in part)
                advisory = sum(int(r['advisory']) for r in part)
                metrics[condition] = dict(timings([int(r['duration_us']) for r in part]),
                                          aCompleted=completed, probes=probes, advisory=advisory,
                                          advisoryPct=100*advisory/probes if probes else None)
            metrics['deltaP95Us'] = metrics['busy']['p95Us'] - metrics['idle']['p95Us']
    return result


def comparison(load):
    result = {}
    for mode in ('current', 'ondemand'):
        for n in (1,10,50):
            key = f'{mode}-{n}'
            trials = [load[f'{key}-{i}'] for i in (1,2,3)]
            item = result[key] = dict(
                migrationMs=median(t['migrationMs'] for t in trials),
                normalP50Us=median(t['phases']['normal']['http']['p50Us'] for t in trials),
                normalP95Us=median(t['phases']['normal']['http']['p95Us'] for t in trials),
                reopenP95Us=median(t['phases']['reopen']['http']['p95Us'] for t in trials),
                idleAppConnections=median(t['idle2']['appConnections'] for t in trials),
                idleConnections=median(t['idle2']['connections'] for t in trials),
                peakConnections=max(t['peakConnections'] for t in trials))
            base = result[mode+'-1']
            item['migrationRatio'] = item['migrationMs']/base['migrationMs']
            item['normalP95ChangePct'] = 100*(item['normalP95Us']/base['normalP95Us']-1)
    return result


def summary(root):
    profile = read(root/'manifest.json')['profile']
    check(profile in ('full','smoke'), 'manifest profile')
    smoke = profile == 'smoke'
    result = dict(profile=profile, isolation=isolation(root/'isolation'), db=database(root, smoke),
                  writes=writes(root/'writes', smoke), load={})
    if smoke:
        key = 'current-10-1'
        result['load'][key] = trial_summary(root/'load'/key, 10, 'smoke')
    else:
        for repeat in (1,2,3):
            for n in (1,10,50):
                for mode in ('current','ondemand'):
                    key = f'{mode}-{n}-{repeat}'
                    path = root/'load'/key
                    isolation(path/'guard')
                    result['load'][key] = trial_summary(path, n, 'full', repeat)
        isolation(root/'extended'/'guard')
        result['extended'] = trial_summary(root/'extended', 50, 'extended', 3)
        result['comparison'] = comparison(result['load'])
    return result


def flat(value, path=''):
    if isinstance(value, dict):
        for key in sorted(value):
            yield from flat(value[key], f'{path}/{key}')
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from flat(item, f'{path}/{i}')
    else:
        yield path, value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--write',action='store_true',help='create new summary files')
    args = parser.parse_args()
    result = summary(args.root)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\n')
    writer.writerow(['path','value'])
    writer.writerows(flat(result))
    files = {'summary.json':json.dumps(result, indent=2, sort_keys=True, allow_nan=False)+'\n',
             'summary.csv':buffer.getvalue()}
    if args.write:
        check(not any((args.root/name).exists() for name in files), 'summaries already exist')
    for name, content in files.items():
        if args.write:
            with (args.root/name).open('x',encoding='utf-8',newline='') as f:
                f.write(content)
        else:
            check((args.root/name).read_bytes() == content.encode(), f'{name} mismatch')
    print(f"{result['profile']}: verified {len(result['load'])} load trials, "
          f"{len(result['writes'])} publication pairs, isolation and database checks")


if __name__ == '__main__':
    main()
