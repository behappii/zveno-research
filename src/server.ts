import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { resolve } from 'node:path';
import postgres from 'postgres';
import { drizzle } from 'drizzle-orm/postgres-js';
import { schema } from '../vendor/zveno/packages/db/src/index.ts';
import { createApp } from '../vendor/zveno/packages/kernel/src/index.ts';
import { prepare, url, type Site } from './fixtures.ts';

export function siteIndex(host: string, count: number) {
  const match = /^site(0|[1-9]\d*)\.test(?::3000)?$/.exec(host);
  return match && Number(match[1]) < count ? Number(match[1]) : -1;
}

async function startApp(site: Site, mode: string, connection: Site) {
  const client = postgres(url(connection.role), {
    max: 1, idle_timeout: mode === 'ondemand' ? 30 : undefined, max_lifetime: null,
  });
  const database = { db: drizzle(client, { schema }), close: () => client.end() };
  const origin = 'http://' + site.host + ':3000';
  try {
    const { app } = await createApp(site.config, {
      database, env: { publicOrigin: origin, requestTokenSecret: randomBytes(32).toString('hex'),
        production: false, trustProxy: false },
      themes: { root: resolve('/tmp/site-themes', site.schema), builtinDir: resolve('vendor/zveno/themes/default/1.0.0') },
      storageEnv: { kind: 'disk', uploadsDir: resolve('/tmp/uploads', site.schema) },
      adminDir: null, logger: false,
    });
    await app.ready();
    return { ...site, app, client, database, origin };
  } catch (error) {
    await database.close();
    throw error;
  }
}
export type RunningSite = Awaited<ReturnType<typeof startApp>>;

export async function listen(sites: Site[], mode: 'current' | 'ondemand', connections = sites) {
  const running: RunningSite[] = [];
  const closeApps = () => Promise.all(running.map(s => s.app.close()));
  try {
    for (const [i, site] of sites.entries()) running.push(await startApp(site, mode, connections[i]!));
    const server = Bun.serve({
      hostname: '127.0.0.1', port: 3000,
      async fetch(req, server) {
        const site = running[siteIndex(req.headers.get('host') ?? '', running.length)];
        if (!site) return new Response(null, { status: 421 });
        const path = new URL(req.url);
        if (path.pathname === '/ws') {
          if (server.upgrade(req, { data: { marker: site.marker } })) return;
          return new Response(null, { status: 400 });
        }
        if (req.method !== 'POST' && req.method !== 'GET') return new Response(null, { status: 405 });
        const response = await site.app.inject({
          method: req.method, url: path.pathname + path.search,
          headers: Object.fromEntries(req.headers),
          ...(req.method === 'POST' ? { payload: await req.text() } : {}),
        });
        const headers = new Headers();
        for (const [key, value] of Object.entries(response.headers)) {
          if (value !== undefined) for (const part of [value].flat()) headers.append(key, String(part));
        }
        return new Response(response.payload, { status: response.statusCode, headers });
      },
      websocket: {
        data: {} as { marker: string },
        message(ws, raw) {
          try {
            const { op, id } = JSON.parse(String(raw));
            if (op === 'subscribe' && Number.isSafeInteger(id)) {
              ws.send(JSON.stringify({ id, marker: ws.data.marker }));
              return;
            }
          } catch { /* malformed subscription */ }
          ws.close(1008);
        },
      },
    });
    return { running, async close() { await server.stop(true); await closeApps(); } };
  } catch (error) {
    await closeApps();
    throw error;
  }
}

if (import.meta.main) {
  const [, , count, mode] = process.argv;
  assert(mode === 'current' || mode === 'ondemand');
  assert(process.env.READY);
  const sites = await prepare(Number(count), '', true);
  const begin = performance.now();
  for (const site of sites) {
    const db = postgres(url(site.owner), { max: 1 });
    try { await db`CREATE INDEX entries_locale_title_idx ON entries(locale,title)`; }
    finally { await db.end(); }
  }
  const startup = performance.now();
  const server = await listen(sites, mode);
  const end = performance.now();
  process.once('SIGTERM', async () => { await server.close(); process.exit(0); });
  await Bun.write(process.env.READY, JSON.stringify({
    migrationMs: Math.round((startup - begin) * 1000) / 1000,
    startupMs: Math.round((end - startup) * 1000) / 1000,
  }));
}
