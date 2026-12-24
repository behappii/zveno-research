"""One disposable cluster per trial, with no published ports or Docker socket in workloads."""
import json, os, re, shutil, subprocess as sp, sys, tempfile, time
from pathlib import Path
from contextlib import contextmanager

PG='postgres@sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67'
IMAGE=os.getenv('LAB_IMAGE','zveno-research:local')

def docker(*args,timeout=120):
    return sp.check_output(['docker',*map(str,args)],text=True,timeout=timeout,stderr=sp.STDOUT)

@contextmanager
def cluster(memory=False):
    args=['--tmpfs','/var/lib/postgresql/data:rw,size=1g'] if memory else []
    db=docker('run','-d','--network','none',*args,'-e','POSTGRES_DB=probe','-e',
              'POSTGRES_HOST_AUTH_METHOD=trust', PG, 'postgres','-c','log_connections=on',
              '-c','log_disconnections=on','-c','log_line_prefix=%m [%p] ').strip().splitlines()[-1]
    try:
        for i in range(60):
            try:
                docker('exec',db,'pg_isready','-h','127.0.0.1','-U','postgres','-d','probe')
                break
            except sp.CalledProcessError:
                time.sleep(1)
        else:
            raise TimeoutError('postgres')
        yield db
    finally:
        docker('rm','-fv',db)

def execute(db,out,cmd,dest,limit,extra=()):
    runner=docker('create','--network','container:'+db,'--user',f'{os.getuid()}:{os.getgid()}',
                  '-v',f'{out.resolve()}:/out','-e','OUT=/out'+dest,'-e','RESEARCH_LAB=disposable',
                  *extra,IMAGE,'timeout',str(limit),'bun','--no-env-file',*cmd).strip().splitlines()[-1]
    try:
        logs=docker('start','-a',runner,timeout=limit+20)
        code=int(docker('inspect','--format','{{.State.ExitCode}}',runner))
        if code: raise RuntimeError(logs[-2500:])
    except sp.CalledProcessError as e:
        print(e.output[-2500:],file=sys.stderr)
        raise
    finally:
        docker('rm','-fv',runner)

def isolation(out):
    out.mkdir(parents=True)
    with cluster() as db:
        execute(db,out,['src/isolation.ts'],'/isolation.json',90)

def writes(out,key,profile):
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as work, cluster(True) as db:
        rel='vendor/zveno/modules/cms/src/locks.ts'
        path=Path(work)/rel
        path.parent.mkdir(parents=True)
        shutil.copyfile(rel,path)
        meta=sp.check_output([sys.executable,Path('scripts/control.py').resolve(),key],cwd=work)
        (out/(key+'-control.json')).write_bytes(meta)
        execute(db,out,['experiments/writes.ts',key,profile],'',120,['-v',f'{path}:/app/{rel}:ro'])

def trial(out,n,mode,repeat,profile):
    if not (out/"guard").is_dir(): out.mkdir(parents=True)
    with cluster() as db:
        try:
            execute(db,out,['scripts/trial.ts',str(n),mode,str(repeat),profile],'',
                {'smoke':120,'full':480,'extended':1260}[profile])
        finally:
            events=[]
            for line in docker('logs',db).splitlines():
                match=re.search(r'^(.*?) \[(\d+)\] LOG:  (connection authorized: user=|disconnection: .*?user=)(\w+) database=probe',line)
                if match:
                    at,pid,what,user=match.groups()
                    events.append([at,int(pid),user,1 if what.startswith('connection') else -1])
            (out/'events.json').write_text(json.dumps(events)+'\n')
