#!/usr/bin/env bun
// Which conferences of one build need a new journal: those whose data was
// collected since their journal was written (data_collected_at differs from
// the season file's collected_at), or that have no journal yet. A collect
// commits only what changed, so an unchanged conference keeps its stamp and
// its journal.
//
//   cd <touchline-ui checkout> && TOUCHLINE_DATA_DIR=… TOUCHLINE_NCAA_DIVISION=… \
//     TOUCHLINE_GENDER=… bun <rib>/site/journal/stale.ts [--only a,b]
//
// Prints one line: this build's journal directory (journal/ or journal/d1,
// under the checkout), a tab, the keys comma-separated (empty when none), a
// tab, and "national" when the build's national journal is older than one of
// its conference journals (a run the budget stopped before the national one),
// else nothing.
// --only names the conferences to write whatever their stamps, kept to the
// ones this build follows: a trial, or a rewrite asked for by hand.
//
// Runs inside touchline-ui so its own loader and configuration decide what a
// conference and its season are.

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

export interface Seasonish {
  key: string;
  file: string;
  collectedAt: string;
}

/** The same instant, however the two files spell it. */
export function sameMoment(a: string, b: string): boolean {
  const x = Date.parse(a);
  const y = Date.parse(b);
  return Number.isNaN(x) || Number.isNaN(y) ? a === b : x === y;
}

export function staleKeys(seasons: readonly Seasonish[], dir: string): string[] {
  const out: string[] = [];
  for (const s of seasons) {
    const path = join(dir, s.file);
    if (!existsSync(path)) {
      out.push(s.key);
      continue;
    }
    let wrote: unknown;
    try {
      wrote = JSON.parse(readFileSync(path, "utf8"))?.data_collected_at;
    } catch {
      out.push(s.key);
      continue;
    }
    if (typeof wrote !== "string" || !sameMoment(wrote, s.collectedAt)) out.push(s.key);
  }
  return out;
}

const generatedAt = (path: string): number | null => {
  try {
    const t = Date.parse(JSON.parse(readFileSync(path, "utf8"))?.generated_at);
    return Number.isNaN(t) ? null : t;
  } catch {
    return null;
  }
};

/** Whether the national journal is owed: missing beside conference journals,
 *  or written before the newest of them. */
export function nationalOwed(
  seasons: readonly Seasonish[],
  dir: string,
  national: string,
): boolean {
  const written = seasons
    .map((s) => generatedAt(join(dir, s.file)))
    .filter((t): t is number => t !== null);
  if (written.length === 0) return false;
  const path = join(dir, national);
  if (!existsSync(path)) return true;
  const own = generatedAt(path);
  return own === null || Math.max(...written) > own;
}

interface UiSeason {
  key: string;
  collectedAt: string;
  fixtures: { season: number; gender: string };
}

/** --only's keys that this build follows, in the build's own order. */
export function onlyKeys(seasons: readonly Seasonish[], only: string): string[] {
  const asked = new Set(
    only
      .split(",")
      .map((k) => k.trim().toLowerCase())
      .filter(Boolean),
  );
  return seasons.filter((s) => asked.has(s.key)).map((s) => s.key);
}

async function main(): Promise<number> {
  const argv = process.argv.slice(2);
  const i = argv.indexOf("--only");
  const only = i >= 0 ? (argv[i + 1] ?? "") : "";
  const ui = process.cwd();
  const { homeSeasons } = await import(join(ui, "src/lib/home.ts"));
  const { journalDir } = await import(join(ui, "src/lib/journal.ts"));
  const dir = journalDir() as string;
  const seasons = (homeSeasons() as UiSeason[]).map((s) => ({
    key: s.key,
    file: `journal-${s.fixtures.season}-${s.fixtures.gender}-${s.key}.json`,
    collectedAt: s.collectedAt,
  }));
  const keys = only.trim() ? onlyKeys(seasons, only) : staleKeys(seasons, dir);
  const first = (homeSeasons() as UiSeason[])[0];
  const owed =
    !only.trim() &&
    first !== undefined &&
    nationalOwed(
      seasons,
      dir,
      `journal-${first.fixtures.season}-${first.fixtures.gender}-national.json`,
    );
  process.stdout.write(`${dir}\t${keys.join(",")}\t${owed ? "national" : ""}\n`);
  return 0;
}

if (import.meta.main) process.exit(await main());
