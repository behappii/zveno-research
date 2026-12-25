"""Run sequentially on an idle Linux host. Each load attempt owns a new cluster."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import gzip, json, os, platform, re, subprocess, sys
from lab import docker, isolation, trial, writes, IMAGE
from verify import trial_summary

def utc():
    return datetime.now(timezone.utc).isoformat()

def read(*cmd):
    return subprocess.check_output(cmd,text=True).strip()

def matrix():
    modes = ['current','ondemand']
    for rep in (1,2,3):
        for n in (1,10,50):
            for mode in modes if rep%2 else modes[::-1]:
                yield f'load/{mode}-{n}-{rep}', n, mode, rep, 'full'
    yield 'extended',50,'current',3,'extended'

def guard_login_failed(exc):
    if not isinstance(exc,subprocess.CalledProcessError) or exc.cmd[:2]!=['docker','start']:
        return False
    output = exc.output or ''
    if not isinstance(output,str) or 'foreign' in output.lower() or 'wrong marker' in output.lower():
        return False
    headers = [line for line in output.splitlines()
               if re.match(r'^\s*\w*(?:Error|Exception)\s*:',line,re.IGNORECASE)]
    return headers == ['AssertionError: site1.test/api/auth/login returned 401']

def run_point(dest,log,step,n,mode,rep,kind):
    short = kind=='smoke'
    for attempt in (1,2):
        log(step,'start',attempt=attempt)
        if not short:
            try:
                isolation(dest/'guard')
            except Exception as exc:
                retryable = guard_login_failed(exc)
                symptom = 'guard login site1 HTTP 401 before load' if retryable else 'isolation failed before load'
                log(step,'failed',attempt=attempt,symptom=symptom,exception=type(exc).__name__)
                if not retryable:
                    raise
                (dest/'guard-error.txt').write_text(symptom+'\n')
                if attempt==2:
                    raise
                dest.rename(dest.with_name(dest.name+'.failed-1'))
                continue
        raw = dest/'ops.jsonl'
        try:
            trial(dest,n,mode,rep,kind)
            trial_summary(dest,n,kind,rep)
        except Exception as exc:
            log(step,'failed',attempt=attempt,symptom=str(exc)[-500:],exception=type(exc).__name__)
            if raw.exists() and ('"foreign":true' in raw.read_text() or '"error":"wrong marker"' in raw.read_text() or '"error":"foreign' in raw.read_text()):
                raise
            if attempt==2 or short:
                raise
            dest.rename(dest.with_name(dest.name+'.failed-1'))
            continue
        with raw.with_suffix('.jsonl.gz').open('xb') as f:
            f.write(gzip.compress(raw.read_bytes(),mtime=0))
        raw.unlink()
        log(step,'complete',attempt=attempt)
        break

def main(profile, out):
    out.mkdir(parents=True)
    def log(step, status, **data):
        item = dict(at=utc(), step=step, status=status, **data)
        with (out/'attempts.jsonl').open('a') as f:
            print(json.dumps(item),file=f)
        print(item)

    manifest = dict(profile=profile, start=utc(), research=read('git','rev-parse','HEAD'),
        zveno=read('git','rev-parse','HEAD:vendor/zveno'), seed=961, os=platform.platform(),
        cpu=next((s.split(':')[-1].strip() for s in Path('/proc/cpuinfo').read_text().splitlines()
                  if s.startswith('model name')),platform.machine()),
        memory=Path('/proc/meminfo').read_text().splitlines()[0], disks=read('lsblk','-dno','TYPE,ROTA'),
        resources=docker('info','--format','{{.ServerVersion}} {{.NCPU}} {{.MemTotal}} {{.Driver}}').strip(),
        ticks=os.sysconf('SC_CLK_TCK'), image=docker('image','inspect','--format','{{.Id}}',IMAGE).strip(),
        bun='1.4.4',postgres='17.12',mysql='8.4.13', pool=1,idle_seconds={'current':None,'ondemand':30},
        network='loopback',html_cache=False, postgres_options='defaults + connections and disconnections log',
        sources={s:sha256(Path(s).read_bytes()).hexdigest() for s in
                 ['vendor/zveno/bun.lock','Dockerfile','scripts/lab.py','experiments/db.py','experiments/load.ts','docs/protocol.md']})
    def save():
        (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    save()
    short = profile=='smoke'
    log('isolation','start')
    isolation(out/'isolation')
    log('db','start')
    subprocess.run([sys.executable,'experiments/db.py',out/'db.json']+(['--smoke'] if short else []),check=True)
    if not short:
        subprocess.run([sys.executable,'tests/test_db.py',out/'db.json'],check=True)
    for key in ('common','split'):
        log(key,'start')
        writes(out/'writes',key,profile)
    manifest['controls']={k:json.loads((out/'writes'/f'{k}-control.json').read_text())['after_sha256']
                          for k in ('common','split')}
    save()
    for step,n,mode,rep,kind in ([('load/current-10-1',10,'current',1,'smoke')] if short else matrix()):
        run_point(out/step,log,step,n,mode,rep,kind)
    manifest['end']=utc()
    save()
    subprocess.run([sys.executable,'scripts/verify.py',out,'--write'],check=True)
    log(profile,'complete')

if __name__=='__main__':
    main(sys.argv[1],Path(sys.argv[2]))
