import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { clientSite, run, schedule, sufficient, validate } from '../experiments/load.ts';

test('reject mixed-site HTML and distinguish site 1 from 10', () => {
  assert.ok(validate('<p>SITE_1_END SITE_1_END</p>', 'SITE_1_END'));
  assert.ok(!validate('SITE_10_END', 'SITE_1_END'));
  assert.ok(!validate('SITE_1_END SITE_10_END', 'SITE_1_END'));
});

test('ten WS clients rotate through 30 different sites over three runs', () => {
  const sites = (repeat: number, n: number) =>
    Array.from({ length: 10 }, (_, j) => clientSite(j, repeat, n));
  assert.deepEqual(sites(1,1), Array(10).fill(0));
  assert.deepEqual(sites(3,10), Array.from({ length: 10 }, (_, j) => j));
  assert.deepEqual([1,2,3].flatMap(r => sites(r,50)), Array.from({ length: 30 }, (_, j) => j));
});

test('open loop schedule and 99 percent boundary', () => {
  for (const profile of ['full', 'extended'] as const) {
    const phases = (['warm','normal','peak'] as const).map(p => schedule(p,profile));
    assert.deepEqual(phases.map(p => p.count * 11 / 10),
      [660, profile === 'extended' ? 19800 : 2640, 6600]);
    assert.deepEqual(phases.map(p => p.intervalUs), [50000,50000,10000]);
    for (const p of phases) assert.equal(p.windowUs, p.count * p.intervalUs);
  }
  assert.ok(sufficient(99,100));
  assert.ok(!sufficient(98,100));
  assert.ok(!sufficient(59,60));
});

if (process.env.LOAD_TEST) test('local smoke with domain checks and an injected mismatch', { timeout: 15000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'load-test-'));
  const out = join(dir, 'log');
  let wrong = false;
  const server = Bun.serve({
    hostname: '127.0.0.1', port: 0,
    fetch(req, server) {
      const match = /^site(\d+)\.test$/.exec(req.headers.get('host') ?? '');
      if (!match) return new Response(null, {status:421});
      const data = 'SITE_' + match[1] + '_END';
      if (server.upgrade(req, {data})) return;
      return new Response(wrong ? 'SITE_1_END' : data);
    },
    websocket: {
      data: '' as string,
      message(ws, raw) {
        const {id,op} = JSON.parse(String(raw));
        if (op === 'subscribe') ws.send(JSON.stringify({id,marker:ws.data}));
      },
    },
  });
  const base = 'http://127.0.0.1:' + server.port;
  try {
    const result = await run(10,2,'smoke',out,base);
    assert.ok(result.ok, JSON.stringify(result));
    assert.equal(result.completed,174);
    const rows = readFileSync(out,'utf8').trim().split('\n').map(line => JSON.parse(line));
    assert.equal(rows.filter(r => r.kind === 'op' && r.protocol === 'ws').length,14);
    assert.equal(rows.filter(r => r.kind === 'connect' && r.ok).length,10);
    assert.deepEqual(rows.filter(r => r.event === 'start').map(r => r.phase),
      ['first','idle1','connect','warm','normal','peak','idle2','reopen']);
    wrong = true;
    const rejected = await run(10,2,'smoke',join(dir,'negative'),base);
    assert.ok(rejected.foreign && !rejected.ok);
    assert.equal(rejected.completed,1);
  } finally {
    await server.stop(true);
    rmSync(dir, {recursive:true});
  }
});
