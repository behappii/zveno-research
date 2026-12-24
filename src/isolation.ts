import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { createUser } from '../vendor/zveno/packages/db/src/index.ts';
import { hashPassword } from '../vendor/zveno/packages/kernel/src/auth/passwords.ts';
import { cleanup, descriptor, prepare } from './fixtures.ts';
import { listen, type RunningSite } from './server.ts';
import { validate } from './marker.ts';

async function request(host: string, path: string, status: number, headers = {}, body?: object) {
  const response = await fetch('http://127.0.0.1:3000' + path, {
    method: body ? 'POST' : 'GET', redirect: 'error', signal: AbortSignal.timeout(5000),
    headers: { host: host + ':3000', ...headers },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const text = await response.text();
  assert.equal(response.status, status, host + path + ' returned ' + response.status);
  return { text, headers: response.headers, status: response.status };
}

function post(site: RunningSite, path: string, body: object, headers = {}, status = 200) {
  return request(site.host, path, status, { origin: site.origin, 'content-type': 'application/json', ...headers }, body);
}

async function login(site: RunningSite) {
  const email = site.role + '@example.org';
  const password = randomBytes(24).toString('hex');
  await createUser(site.database.db, { email, role: 'admin', passwordHash: await hashPassword(password) });
  const response = await post(site, '/api/auth/login', { email, password });
  const cookie = response.headers.get('set-cookie')?.split(';')[0];
  const { csrfToken } = JSON.parse(response.text);
  assert(cookie?.startsWith('zveno_session=') && csrfToken);
  return { cookie, 'x-csrf-token': csrfToken };
}

async function snapshot({ client }: RunningSite) {
  return Array.from(await client`SELECT id, title, slug, status, md5(e::text) AS digest FROM entries e ORDER BY id`);
}

async function check(sites: RunningSite[]) {
  const sessions = await Promise.all(sites.map(login));
  const results = [];
  for (const [i, site] of sites.entries()) {
    const { client, schema, role, owner, marker, host } = site;
    const [identity] = await client`SELECT current_user AS role, current_schema() AS schema,
       has_schema_privilege(current_schema(), 'CREATE') AS can_create`;
    assert.equal(identity!.role, role);
    assert.equal(identity!.schema, schema);
    assert.equal(identity!.can_create, false);
    const own = await request(host, '/api/auth/session', 200, { cookie: sessions[i]!.cookie });
    const foreign = await request(host, '/api/auth/session', 401, { cookie: sessions[1-i]!.cookie });
    const draft = await post(site, '/api/cms/entries', {
      type: 'page', locale: site.config.defaultLocale, title: marker, slug: 'about',
    }, sessions[i], 201);
    const entry = JSON.parse(draft.text);
    assert.equal(entry.status, 'draft');
    assert(Number.isInteger(entry.id));
    assert.equal(entry.publicPath, '/about');
    const hidden = await request(host, '/about', 404);
    assert(!hidden.text.includes(marker));
    const publication = await post(site, '/api/cms/entries/' + entry.id + '/publish',
      { expectedUpdatedAt: entry.updatedAt }, sessions[i]);
    assert.equal(JSON.parse(publication.text).status, 'published');
    const before = await snapshot(site);
    assert.equal(before.length, 1);
    assert.equal(before[0]!.title, marker);
    results.push({ host, role, owner, schema, marker, id: entry.id, session: { own: own.status, foreign: foreign.status },
      draftStatus: hidden.status, publishStatus: publication.status, before, denied: {} as Record<string,string> });
  }
  assert.equal(results[0]!.id, results[1]!.id);
  for (const [i, { client }] of sites.entries()) {
    const neighbor = sites[1-i]!.schema;
    const denied = results[i]!.denied;
    for (const action of ['SELECT', 'DELETE']) {
      await assert.rejects(async () => {
        if (action === 'SELECT') await client`SELECT * FROM ${client(neighbor)}.entries`;
        else await client`DELETE FROM ${client(neighbor)}.entries`;
      }, (error: any) => {
        denied[action] = error.code;
        return error.code === '42501';
      });
    }
  }
  const after = await Promise.all(sites.map(snapshot));
  assert.deepEqual(after, results.map(item => item.before));
  const unknown = await request('unknown.test', '/about', 421);
  const pairs = [];
  for (let pair = 0; pair < 100; pair++) {
    pairs.push(await Promise.all(sites.map(async ({ host, marker }) => {
      const page = await request(host, '/about', 200);
      assert.match(page.headers.get('content-type') ?? '', /^text\/html/);
      assert(validate(page.text, marker));
      return { host, status: page.status, marker };
    })));
  }
  return { unknown: unknown.status, sites: results.map((item, i) => ({ ...item, after: after[i] })), pairs };
}

assert(process.env.OUT);
const sites = await prepare(2, 'iso_', false);
try {
  const normal = await listen(sites, 'current');
  const result = await check(normal.running).finally(() => normal.close());
  // Negative control: preserve Host and app config, exchange only runtime connections.
  const swapped = await listen([descriptor(0, 'iso_'), descriptor(1, 'iso_')], 'current', [...sites].reverse());
  try {
    const wrongConnections = [];
    for (const [i, site] of swapped.running.entries()) {
      const other = sites[1-i]!;
      const page = await request(site.host, '/about', 200);
      assert(validate(page.text, other.marker));
      assert(!validate(page.text, site.marker));
      wrongConnections.push({ host: site.host, role: other.role, status: page.status, marker: other.marker, rejected: true });
    }
    await Bun.write(process.env.OUT, JSON.stringify({ ...result, wrongConnections }) + '\n');
  } finally { await swapped.close(); }
} finally { await cleanup(sites); }
