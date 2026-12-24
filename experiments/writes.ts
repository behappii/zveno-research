import { setTimeout as sleep } from 'node:timers/promises';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import postgres from 'postgres';
import { drizzle } from 'drizzle-orm/postgres-js';
import { prepare, cleanup, url, type Site } from '../src/fixtures.ts';
import { createUser, schema } from '../vendor/zveno/packages/db/src/index.ts';
import { contentTypes, defaultLocale, locales } from '../vendor/zveno/cms.config.ts';
import { cmsBlocks } from '../vendor/zveno/modules/cms/src/blocks/definitions.ts';
import { createBlockRegistry } from '../vendor/zveno/modules/cms/src/blocks/registry.ts';
import { richTextSchema } from '../vendor/zveno/modules/cms/src/blocks/rich-text.ts';
import { createEntryService } from '../vendor/zveno/modules/cms/src/entries/service.ts';
import { lockEntryWrites, PostgresEntryStore } from '../vendor/zveno/modules/cms/src/entries/store-postgres.ts';

const [keys, profile] = process.argv.slice(2);
assert(keys === 'common' || keys === 'split');
assert(profile === 'smoke' || profile === 'full');
const out = process.env.OUT;
assert(out);
mkdirSync(out, { recursive: true });
const sha256 = createHash('sha256').update(readFileSync('vendor/zveno/modules/cms/src/locks.ts')).digest('hex');
assert.equal(sha256, keys === 'common'
  ? '3042c14fa94f0dedd54e9dc7d45c53c92a4954732b4506c96702b82f37169f59'
  : '4f46af284484ad1635488c93937708e3e1e80dfba8ca315cf38ca1e7d6f9c51c');
const now = () => Math.floor(performance.now() * 1000);

async function bounded<T>(operation: Promise<T>) {
  let timer: ReturnType<typeof setTimeout>;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error('CMS_timeout')), 5000);
  });
  try { return await Promise.race([operation, timeout]); }
  finally { clearTimeout(timer!); }
}

async function writer(site: Site, client: postgres.Sql) {
  const [identity] = await client`SELECT current_user AS role, current_schema() AS namespace, pg_backend_pid() AS pid`;
  assert.equal(identity.role, site.role);
  assert.equal(identity.namespace, site.schema);
  const db = drizzle(client, { schema });
  const actor = {
    ...await createUser(db, { role: 'editor', email: site.role + '@example.org', passwordHash: null }),
    role: 'editor' as const,
  };
  const cms = createEntryService({
    store: new PostgresEntryStore(db), types: contentTypes, locales, defaultLocale,
    blocks: createBlockRegistry(cmsBlocks, { richText: richTextSchema }),
    media: { async exists() { throw new Error('unexpected media reference'); } },
  });
  let page = await bounded(cms.create(actor, {
    type: 'page', locale: defaultLocale, title: site.marker, slug: 'about', data: {},
  }));
  return {
    pid: identity.pid,
    async publish() {
      page = await bounded(cms.publish(actor, page.id, { expectedUpdatedAt: page.updatedAt.toISOString() }));
      assert.equal(page.status, 'published');
      assert.equal(page.title, site.marker);
    },
  };
}

type Writer = Awaited<ReturnType<typeof writer>>;

async function pair(prefix: string, work: (a: Writer, b: Writer, sites: Site[]) => Promise<void>, test = false) {
  const sites = await prepare(2, prefix, false);
  const clients = sites.map(site => postgres(url(site.role), { max: 1, max_lifetime: null }));
  try {
    if (test) for (const client of clients) await client`SET lock_timeout = '200ms'`;
    const a = await writer(sites[0], clients[0]);
    const b = await writer(sites[1], clients[1]);
    await work(a, b, sites);
  } finally {
    await Promise.all(clients.map(client => client.end({ timeout: 1 })));
    await cleanup(sites);
  }
}

async function attempt(target: Writer) {
  try {
    await target.publish();
    return 'published';
  } catch (error) {
    for (let e: unknown = error; e instanceof Error; e = e.cause) {
      if ('code' in e && e.code === '55P03') return e.code;
    }
    throw error;
  }
}

// A third connection holds only the address lock. No page row is locked.
await pair('hold_', async (a, b, sites) => {
  const holder = postgres(url(sites[0].role), { max: 1 });
  try {
    const result = await drizzle(holder, { schema }).transaction(async tx => {
      await lockEntryWrites(tx);
      return { keys, sha256, same: await attempt(a), other: await attempt(b), lock_timeout_ms: 200 };
    });
    writeFileSync(join(out, keys + '-locks.json'), JSON.stringify(result) + '\n', { flag: 'wx' });
    assert.equal(result.same, '55P03');
    assert.equal(result.other, keys === 'common' ? '55P03' : 'published');
    await a.publish();
    await b.publish();
  } finally { await holder.end(); }
}, true);

async function run(file: string, repeat: number, condition: string, a: Writer, b: Writer) {
  const observer = postgres(url('observer'), { max: 1 });
  const sample = async () => {
    const [row] = await observer`SELECT wait_event FROM pg_stat_activity WHERE pid = ${b.pid}`;
    assert(row, 'lost B connection');
    return row.wait_event === 'advisory';
  };
  let running = true;
  let completed = 0;
  let active: { probes: number; advisory: number } | undefined;
  let failure: unknown;
  const background = async (job: () => Promise<void>) => {
    try { while (running) await job(); }
    catch (error) { failure = error; running = false; }
  };
  const tasks: Promise<void>[] = [];
  try {
    await sample();
    tasks.push(background(async () => {
      const current = active;
      const waited = await sample();
      // Both endpoints of the probe must fall within the same call.
      if (current && current === active) {
        current.probes++;
        if (waited) current.advisory++;
      }
      await sleep(1);
    }));
    if (condition === 'busy') tasks.push(background(async () => {
      await a.publish();
      completed++;
    }));
    let planned = now();
    for (const phase of ['warmup', 'measure']) {
      const count = phase === 'warmup' ? (profile === 'full' ? 10 : 2) : (profile === 'full' ? 100 : 5);
      let baseline = 0;
      for (let index = 1; index <= count; index++, planned += 30000) {
        while (now() < planned) await sleep(Math.ceil((planned - now()) / 1000));
        if (index === 1) baseline = completed;
        active = { probes: 0, advisory: 0 };
        const start = now();
        try { if (!failure) await b.publish(); }
        catch (error) { failure = error; }
        const duration = now() - start;
        if (duration > 5000000) failure ??= new Error('CMS_timeout');
        const message = failure ? String(failure).replace(/[^a-zA-Z0-9_.-]/g, '_').slice(0, 100) : '';
        appendFileSync(file, [keys, repeat, condition, phase, index, planned, start, duration, message,
          active.probes, active.advisory, completed - baseline].join(',') + '\n');
        active = undefined;
        if (failure) throw failure;
      }
      if (condition === 'busy') assert(completed > baseline, 'no successful A publications');
    }
  } finally {
    running = false;
    await Promise.all(tasks);
    await observer.end();
  }
  if (failure) throw failure;
}

for (const repeat of [1, 2]) {
  const file = join(out, keys + '-' + repeat + '.csv');
  writeFileSync(file, 'keys,repeat,condition,phase,index,planned_us,start_us,duration_us,error,probes,advisory,a_completed\n', { flag: 'wx' });
  for (const condition of repeat === 1 ? ['idle', 'busy'] : ['busy', 'idle']) {
    await pair('write_' + repeat + '_' + condition + '_', (a, b) => run(file, repeat, condition, a, b));
  }
}
