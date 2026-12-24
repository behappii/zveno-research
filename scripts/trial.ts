import postgres from 'postgres';
import { readFileSync, existsSync, appendFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const [n, mode, repeat, profile] = process.argv.slice(2);
const dir = process.env.OUT!;
const ready = dir + '/ready.json';
const spawn = (args: string[], extra: object) => Bun.spawn([process.execPath, '--no-env-file', ...args], {
  env: { ...process.env, ...extra }, stderr:'inherit', stdout:'inherit'
});
const pageKiB=Number(Bun.spawnSync(['getconf','PAGESIZE']).stdout.toString())/1024;
const db = postgres('postgres://observer@127.0.0.1:5432/probe', {max:1});
const child = spawn(['src/server.ts', n, mode], {READY: ready});
const lost = child.exited.then(code=>{throw new Error('server stopped early: '+code)});
lost.catch(()=>{});
let generator;
let done=false;
async function sample(){
  while(!done) {
    const rows = await db`select usename, count(*)::int as n from pg_stat_activity
      where backend_type='client backend' group by usename`;
    const stat=readFileSync('/proc/'+child.pid+'/stat','utf8').split(' ');
    const rssKiB=Number(stat[23])*pageKiB;
    assert(rssKiB>0);
    const record = {at:Date.now(),roles:Object.fromEntries(rows.map(r=>[r.usename,r.n])),
      cpuTicks:Number(stat[13])+Number(stat[14]),rssKiB};
    appendFileSync(dir+'/samples.jsonl', JSON.stringify(record)+'\n');
    await Bun.sleep(1000);
  }
}
try {
  const start=Date.now();
  while(!existsSync(ready)){
    if(Date.now()-start>60000)throw new Error('readiness timeout');
    await Promise.race([lost,Bun.sleep(50)]);
  }
  const task=sample();
  generator=spawn(['experiments/load.ts',n,repeat,profile],{OUT:dir+'/ops.jsonl'});
  const code=await Promise.race([generator.exited,lost,task]);
  assert.equal(code,0);
  done=true;
  await task;
} finally {
  done=true;
  if(generator?.exitCode===null) generator.kill();
  if(child.exitCode===null)child.kill();
  await db.end();
  assert.equal(await child.exited,0);
}
