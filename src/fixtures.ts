import assert from 'node:assert/strict';
import postgres from 'postgres';
import { siteConfig } from '../vendor/zveno/site.config.ts';
import { createCmsModule } from '../vendor/zveno/modules/cms/src/index.ts';
import { backfillSearchIndex } from '../vendor/zveno/modules/cms/src/search/backfill.ts';
import { backfillLocalizedSettings } from '../vendor/zveno/modules/cms/src/site/backfill.ts';
import { runMigrations } from '../vendor/zveno/packages/db/src/migrate.ts';

export const url = (role: string) => 'postgres://' + role + '@127.0.0.1:5432/probe';
export function descriptor(i: number, prefix: string) {
  return {
    schema: prefix + 'site_' + i, owner: prefix + 'owner_' + i, role: prefix + 'app_' + i,
    marker: 'SITE_' + i + '_END', host: 'site' + i + '.test',
    config: { ...siteConfig, name: 'Site ' + i, modules: [createCmsModule()] },
  };
}
export type Site = ReturnType<typeof descriptor>;

async function pages(site: Site) {
  const db = postgres(url(site.role), { max: 1 });
  try {
    const doc = { type: 'doc', content: [{ type: 'paragraph', content: [
      { type: 'text', text: site.marker.padEnd(4096, 'x') },
    ] }] };
    const blocks = JSON.stringify([{ type: 'rich-text', version: 2, props: { doc } }]);
    await db`INSERT INTO entries(type, locale, translation_group, slug, status, title, blocks, published_at)
      SELECT 'page', ${site.config.defaultLocale}, md5('961-' || ${site.marker} || '-' || i)::uuid,
        CASE WHEN i = 0 THEN 'about' ELSE 'page-' || i END,
        'published', ${site.marker} || ' page ' || i, ${blocks}::text::jsonb, TIMESTAMPTZ '2026-01-01 00:00:00 UTC'
      FROM generate_series(0,99) i`;
    await db`INSERT INTO revisions(entry_id,version,snapshot,action)
      SELECT id,version,jsonb_build_object('schemaVersion',1,'title',title,'slug',slug,'data',data,
        'blocks',blocks,'seo',seo,'termIds','[]'::jsonb),'backfill' FROM entries`;
    const rows = await db`UPDATE entries e SET published_revision_id=r.id, published_slug=e.slug
      FROM revisions r WHERE r.entry_id=e.id RETURNING e.id`;
    assert.equal(rows.length, 100);
  } finally { await db.end(); }
}

export async function prepare(count: number, prefix: string, seed: boolean) {
  assert.equal(process.env.RESEARCH_LAB, 'disposable', 'Requires an isolated disposable cluster');
  assert.match(prefix, /^[a-z0-9_]{0,30}$/);
  assert(Number.isInteger(count) && count > 0 && count <= 50);
  const admin = postgres(url('postgres'), { max: 1, onnotice: () => {} });
  const sites = Array.from({ length: count }, (_, i) => descriptor(i, prefix));
  try {
    await admin`DO $$ BEGIN CREATE ROLE observer LOGIN;
      EXCEPTION WHEN duplicate_object THEN NULL; END $$`;
    await admin`GRANT pg_read_all_stats TO observer`;
    await admin`CREATE EXTENSION IF NOT EXISTS pgcrypto`;
    await admin`REVOKE CREATE, TEMPORARY ON DATABASE probe FROM PUBLIC`;
    await admin`REVOKE CREATE ON SCHEMA public FROM PUBLIC`;
    for (const site of sites) {
      const { owner, role, schema, config } = site;
      await admin`CREATE ROLE ${admin(owner)} LOGIN`;
      await admin`CREATE ROLE ${admin(role)} LOGIN`;
      await admin`CREATE SCHEMA ${admin(schema)} AUTHORIZATION ${admin(owner)}`;
      for (const user of [owner, role]) await admin`ALTER ROLE ${admin(user)} SET search_path TO ${admin(schema)}`;
      await runMigrations([
        ...config.coreMigrations, ...config.modules.flatMap(module => module.migrations ?? []),
      ], url(owner), async db => {
        await backfillLocalizedSettings(db, config.locales);
        await backfillSearchIndex(db);
      });
      await admin`GRANT USAGE ON SCHEMA ${admin(schema)} TO ${admin(role)}`;
      await admin`GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ${admin(schema)} TO ${admin(role)}`;
      await admin`GRANT USAGE ON ALL SEQUENCES IN SCHEMA ${admin(schema)} TO ${admin(role)}`;
      if (seed) await pages(site);
    }
    return sites;
  } finally { await admin.end(); }
}

export async function cleanup(sites: Site[]) {
  assert.equal(process.env.RESEARCH_LAB, 'disposable', 'Requires an isolated disposable cluster');
  const admin = postgres(url('postgres'), { max: 1, onnotice: () => {} });
  try {
    for (const { schema, role, owner } of sites) {
      await admin`DROP SCHEMA ${admin(schema)} CASCADE`;
      await admin`DROP ROLE ${admin(role)}, ${admin(owner)}`;
    }
  } finally { await admin.end(); }
}
