import { validate } from '../src/marker.ts';
export { validate };
import { appendFileSync } from 'node:fs';

type Profile = 'smoke' | 'full' | 'extended';
type Phase = 'warm' | 'normal' | 'peak';
type Client = ReturnType<typeof connect>;
const timeout = 5000;
const now = () => Math.floor(performance.now() * 1000);
const host = (site: number) => ({ Host: `site${site}.test` });
const marker = (site: number) => `SITE_${site}_END`;
const markers = (body: string) => body.match(/SITE_\d+_END/g) ?? [];

export function clientSite(client: number, repeat: number, sites: number) {
  return (client + 10 * (repeat - 1)) % sites;
}

export function schedule(phase: Phase, profile: Profile) {
  const seconds = profile === 'smoke' ? 1 :
    phase === 'warm' ? 30 : phase === 'peak' ? 60 : profile === 'extended' ? 900 : 120;
  const rate = phase === 'peak' ? 100 : 20;
  return { windowUs: seconds * 1_000_000, count: seconds * rate, intervalUs: 1_000_000 / rate };
}

export function sufficient(sentInWindow: number, planned: number) {
  return sentInWindow * 100 >= planned * 99;
}

function connect(site: number, base: string, fault: (error: string, code?: number, foreign?: boolean) => void) {
  const socket = new WebSocket(base.replace('http:', 'ws:') + '/ws', { headers: host(site) });
  const pending = new Map<number, (marker: string, error: string | null) => void>();
  let closing = false;
  const ready = new Promise<string | null>(resolve => {
    const timer = setTimeout(() => {
      resolve('timeout');
      socket.close();
    }, timeout);
    function finish(error: string | null) {
      clearTimeout(timer);
      resolve(error);
    }
    socket.onopen = () => finish(null);
    socket.onerror = () => {
      if (!closing) fault('socket error');
      finish('socket error');
    };
    socket.onclose = event => {
      if (!closing) fault('socket closed', event.code);
      finish('socket closed');
      for (const complete of pending.values()) complete('', 'socket closed');
    };
  });
  socket.onmessage = event => {
    try {
      const data = JSON.parse(String(event.data));
      const complete = pending.get(data.id);
      if (!complete) return fault('unexpected acknowledgement', undefined,
        markers(String(data.marker)).some(m => m !== marker(site)));
      if (typeof data.marker !== 'string') return complete('', 'missing marker');
      complete(data.marker, data.marker === marker(site) ? null : 'wrong marker');
    } catch {
      fault('invalid JSON');
    }
  };
  function subscribe(id: number) {
    return new Promise<{marker: string, error: string | null}>(resolve => {
      const timer = setTimeout(() => finish('', 'timeout'), timeout);
      function finish(marker: string, error: string | null) {
        clearTimeout(timer);
        pending.delete(id);
        resolve({ marker, error });
      }
      pending.set(id, finish);
      try {
        if (socket.readyState !== WebSocket.OPEN) return finish('', 'not connected');
        socket.send(JSON.stringify({ op: 'subscribe', id }));
      } catch {
        finish('', 'send failed');
      }
    });
  }
  return { site, ready, subscribe, close() { closing = true; socket.close(); } };
}

async function read(base: string, site: number, page: number) {
  const signal = AbortSignal.timeout(timeout);
  let status: number | null = null;
  try {
    const response = await fetch(base + (page ? '/page-' + page : '/about'), {
      headers: host(site), signal, redirect: 'manual',
    });
    status = response.status;
    const body = await response.text();
    const found = [...new Set(markers(body))].join(',');
    const error = !validate(body, marker(site)) ? 'wrong marker' : status !== 200 ? 'HTTP status' : null;
    return { status, marker: found, error };
  } catch {
    return { status, marker: '', error: signal.aborted ? 'timeout' : 'request failed' };
  }
}

export async function run(sites: number, repeat: number, profile: Profile,
                          out: string, base = 'http://127.0.0.1:3000') {
  if (![1,10,50].includes(sites) || ![1,2,3].includes(repeat) ||
      !['smoke','full','extended'].includes(profile) || (profile === 'extended' && sites !== 50) || !out)
    throw new Error('Expected OUT and arguments: 1|10|50 1|2|3 smoke|full|extended');
  const phases = ['warm','normal','peak'] as const;
  const planned = 2 * sites + phases.reduce((n, p) => n + schedule(p, profile).count * 11 / 10, 0);
  const clients: Client[] = [];
  let completed = 0, errors = 0, id = 0, foreign = false;
  let phase = '', origin = 0;
  let buffer: string[] = [];
  function log(row: object) {
    buffer.push(JSON.stringify({ at: Date.now(), phase, ...row }) + '\n');
  }
  function flush() {
    appendFileSync(out, buffer.join(''));
    buffer = [];
  }
  function start(next: string) {
    phase = next;
    log({ kind: 'phase', event: 'start' });
    flush();
    origin = now();
  }
  function end() {
    log({ kind: 'phase', event: 'end', durationUs: now() - origin });
    flush();
  }
  function fault(error: string, client?: number, code?: number) {
    errors++;
    log({ kind: 'fault', error, client, code });
  }
  async function idle(name: string) {
    start(name);
    await Bun.sleep(profile === 'smoke' ? 1000 : 60000);
    end();
  }
  async function operation(site: number, plannedUs: number, windowUs: number,
                           page?: number, client?: number) {
    const current = ++id;
    const started = now();
    const startUs = started - origin;
    const response = client === undefined ? await read(base, site, page!) :
      { status: null, ...await clients[client].subscribe(current) };
    const durationUs = now() - started;
    const inWindow = startUs >= 0 && startUs < windowUs;
    const expected = marker(site);
    if (markers(response.marker).some(m => m !== expected)) foreign = true;
    const error = durationUs > timeout * 1000 ? 'timeout' : response.error;
    if (error) errors++;
    completed++;
    log({ kind: 'op', protocol: client === undefined ? 'http' : 'ws', id: current,
      site, page, client, expected, ...response, error, plannedUs, startUs,
      lagUs: startUs - plannedUs, durationUs, inWindow, ok: !error });
    if (buffer.length >= 500) flush();
    return inWindow;
  }
  async function walk(name: string) {
    start(name);
    for (let site = 0; site < sites && !foreign; site++)
      await operation(site, now() - origin, Infinity, 0);
    end();
  }
  let http = 0, ws = 0;
  async function load(name: Phase) {
    const { count, windowUs, intervalUs } = schedule(name, profile);
    const reads: Promise<boolean>[] = [], subscriptions: Promise<boolean>[] = [];
    start(name);
    async function until(offset: number) {
      while (now() < origin + offset && !foreign)
        await Bun.sleep(Math.max(1, Math.floor((origin + offset - now()) / 1000)));
    }
    for (let i = 0; i < count; i++) {
      const plannedUs = i * intervalUs;
      await until(plannedUs);
      if (foreign) break;
      reads.push(operation(http % sites, plannedUs, windowUs, Math.floor(http / sites) % 100));
      http++;
      if (i % 10 === 0) {
        const client = ws++ % 10;
        subscriptions.push(operation(clients[client].site, plannedUs, windowUs, undefined, client));
      }
    }
    await until(windowUs);
    const httpCount = (await Promise.all(reads)).filter(Boolean).length;
    const wsCount = (await Promise.all(subscriptions)).filter(Boolean).length;
    if (!sufficient(httpCount, count)) fault('HTTP schedule');
    if (!sufficient(wsCount, count / 10)) fault('WS schedule');
    end();
  }
  try {
    await walk('first');
    if (!foreign) {
      await idle('idle1');
      start('connect');
      await Promise.all(Array.from({ length: 10 }, async (_, client) => {
        const site = clientSite(client, repeat, sites);
        const started = now();
        const connection = connect(site, base, (error, code, wrong) => {
          if (wrong) foreign = true;
          fault(error, client, code);
        });
        clients[client] = connection;
        const readyError = await connection.ready;
        const error = now() - started > timeout * 1000 ? 'timeout' : readyError;
        if (error) errors++;
        log({ kind: 'connect', site, client, error, ok: !error, durationUs: now() - started });
      }));
      end();
      for (const p of phases) {
        await load(p);
        if (foreign) break;
      }
    }
    if (!foreign) {
      await idle('idle2');
      if (!foreign) await walk('reopen');
    }
  } finally {
    for (const client of clients) client?.close();
    flush();
  }
  phase = 'all';
  const result = { kind: 'result', ok: errors === 0 && completed === planned && !foreign,
    planned, completed, errors, skipped: planned - completed, foreign };
  log(result);
  flush();
  return result;
}

if (import.meta.main) {
  const [sites, repeat, profile] = process.argv.slice(2);
  const result = await run(Number(sites), Number(repeat), profile as Profile, process.env.OUT!);
  if (!result.ok) process.exitCode = 1;
}
