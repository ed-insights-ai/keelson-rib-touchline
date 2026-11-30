#!/usr/bin/env bun
// The journal's model command for Gemini (touchline-ui scripts/journal/cli.ts
// runs it with --command): reads the prompt on stdin, writes the reply on
// stdout, takes the same `-p [--model <id>]` argv as `claude -p`.
//
// Each attempt, answered or not, appends one line to the file named by
// JOURNAL_USAGE_LOG (site/journal/usage.ts sums them): its outcome, the tier
// Google says served it, its tokens and its estimated cost. An answer is priced
// at the tier the reply reports, or at the tier asked for when the reply
// reports none (marked tier_reported false). An attempt that timed out may
// still be billed, so it is charged a reserve. Before every attempt the log's
// total is held against JOURNAL_BUDGET_USD: at or over it, nothing is asked,
// `<log>.budget` is written and the command exits 3, and run.sh leaves the
// remaining conferences stale for the next run. Environment:
//   GEMINI_API_KEY             required
//   JOURNAL_MODEL              when --model is absent (default gemini-4-neon)
//   JOURNAL_SERVICE_TIER       flex (default) or standard
//   JOURNAL_THINKING           low, medium (default), high or xhigh
//   JOURNAL_FALLBACK_STANDARD  "true": once Flex has refused every retry, ask
//                              Standard once rather than fail (default true)
//   JOURNAL_SCOPE              a label for the usage line (the build)
//   JOURNAL_BUDGET_USD         the run's estimated spend at which no more is
//                              asked (default none; needs JOURNAL_USAGE_LOG)
//   JOURNAL_TIMEOUT_RESERVE_USD charged per timed-out attempt (default 0.75)
//   JOURNAL_SERVER_TIMEOUT     seconds Google may spend on one answer (default
//                              2400: Flex queues, and the old 15-minute abort
//                              re-asked calls Google still billed; sent as
//                              X-Server-Timeout); the client waits 120s more
//   JOURNAL_RETRY_WAITS        seconds between attempts (default 10,30,90,180)
//   GEMINI_API_BASE            the API root, for tests

import { appendFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";

export type Tier = "flex" | "standard";

/** USD per million tokens, Gemini 4 Neon, from Google's Neon page (Nov 2026).
 *  Thinking tokens bill as output. Estimates: the bill is the record. */
export const PRICES: Record<
  string,
  Record<Tier, { input: number; cached: number; output: number }>
> = {
  "gemini-4-neon": {
    flex: { input: 1.5, cached: 0.075, output: 7.5 },
    standard: { input: 3, cached: 0.15, output: 15 },
  },
};

export interface Usage {
  prompt: number;
  cached: number;
  output: number;
  thoughts: number;
}

export function requestBody(prompt: string, tier: Tier, thinking: string): unknown {
  return {
    contents: [{ role: "user", parts: [{ text: prompt }] }],
    generationConfig: { thinkingConfig: { thinkingLevel: thinking }, maxOutputTokens: 65536 },
    ...(tier === "flex" ? { service_tier: "flex" } : {}),
  };
}

interface Part {
  text?: string;
  thought?: boolean;
}

interface Reply {
  candidates?: { content?: { parts?: Part[] }; finishReason?: string }[];
  usageMetadata?: Record<string, number | undefined>;
}

/** The answer's text: every part that is not a thought, in order. */
export function replyText(reply: Reply): string {
  const parts = reply.candidates?.[0]?.content?.parts ?? [];
  return parts
    .filter((p) => !p.thought && typeof p.text === "string")
    .map((p) => p.text)
    .join("");
}

export function usageOf(reply: Reply): Usage {
  const u = reply.usageMetadata ?? {};
  return {
    prompt: u.promptTokenCount ?? 0,
    cached: u.cachedContentTokenCount ?? 0,
    output: u.candidatesTokenCount ?? 0,
    thoughts: u.thoughtsTokenCount ?? 0,
  };
}

/** Estimated USD for one call. Cached prompt tokens bill at the cached rate. */
export function costOf(model: string, tier: Tier, u: Usage): number | null {
  const p = PRICES[model]?.[tier];
  if (!p) return null;
  const fresh = Math.max(u.prompt - u.cached, 0);
  return (fresh * p.input + u.cached * p.cached + (u.output + u.thoughts) * p.output) / 1e6;
}

/** Statuses worth asking again: capacity (503), rate (429), and the server's own trouble. */
export const retryable = (status: number): boolean =>
  status === 429 || status === 500 || status === 503 || status === 504;

export function modelFrom(argv: readonly string[], fallback: string): string {
  const i = argv.indexOf("--model");
  const named = i >= 0 ? argv[i + 1]?.trim() : undefined;
  return named || fallback;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** The tier the reply says served it: usageMetadata.serviceTier (the API
 *  reference) or trafficType (Vertex's spelling), if Google sent either. */
export function servedTier(reply: Reply): { tier: Tier | null; raw: string | null } {
  const u = (reply.usageMetadata ?? {}) as Record<string, unknown>;
  const v = u.serviceTier ?? u.trafficType;
  if (typeof v !== "string" || !v.trim()) return { tier: null, raw: null };
  const raw = v.trim();
  if (/flex/i.test(raw)) return { tier: "flex", raw };
  if (/standard|on_demand|default/i.test(raw)) return { tier: "standard", raw };
  return { tier: null, raw };
}

export interface Attempt {
  at: string;
  scope: string;
  model: string;
  /** The tier this attempt asked for. */
  asked: Tier;
  /** The tier the reply reported, else the tier asked for (see tier_reported). */
  tier: Tier;
  tier_reported: boolean;
  /** What the reply's usageMetadata said, verbatim, when it said anything. */
  served_as: string | null;
  thinking: string;
  attempt: number;
  /** ok, http (see code), timeout or network. */
  status: "ok" | "http" | "timeout" | "network";
  code: number | null;
  ms: number;
  finish: string | null;
  prompt: number;
  cached: number;
  output: number;
  thoughts: number;
  cost_usd: number | null;
  /** "reserve" when cost_usd is a timed-out attempt's assumed charge. */
  cost_kind: "estimate" | "reserve" | "none";
}

/** The estimated spend so far in a usage log: every line's cost_usd. */
export function spentIn(path: string): number {
  if (!existsSync(path)) return 0;
  let total = 0;
  for (const l of readFileSync(path, "utf8").split("\n")) {
    if (!l.trim()) continue;
    try {
      const c = (JSON.parse(l) as { cost_usd?: unknown }).cost_usd;
      if (typeof c === "number" && Number.isFinite(c)) total += c;
    } catch {
      // a torn line from a concurrent writer: count what can be read
    }
  }
  return total;
}

export const budgetFrom = (raw: string | undefined): number | null => {
  const n = Number(raw?.trim());
  return raw?.trim() && Number.isFinite(n) && n > 0 ? n : null;
};

export class BudgetReached extends Error {}

/** Timed-out (and 504) attempts are asked again once at most: Google may have billed them. */
const TIMEOUT_TRIES = 2;

interface Asked {
  reply: Reply;
}

interface Ctx {
  model: string;
  tier: Tier;
  thinking: string;
  scope: string;
  log: string | undefined;
  budget: number | null;
  reserve: number;
}

function record(ctx: Ctx, a: Attempt): void {
  if (ctx.log) appendFileSync(ctx.log, `${JSON.stringify(a)}\n`);
}

function holdBudget(ctx: Ctx): void {
  if (!ctx.log || ctx.budget === null) return;
  const spent = spentIn(ctx.log);
  if (spent < ctx.budget) return;
  const why = `journal budget reached: est. $${spent.toFixed(2)} of $${ctx.budget.toFixed(2)}; nothing more is asked this run`;
  writeFileSync(`${ctx.log}.budget`, `${why}\n`);
  throw new BudgetReached(why);
}

async function ask(prompt: string, ctx: Ctx): Promise<Asked> {
  const key = process.env.GEMINI_API_KEY?.trim();
  if (!key) throw new Error("GEMINI_API_KEY is not set");
  const base = process.env.GEMINI_API_BASE ?? "https://generativelanguage.googleapis.com";
  const url = `${base}/v1beta/models/${ctx.model}:generateContent`;
  const waits = (process.env.JOURNAL_RETRY_WAITS ?? "10,30,90,180").split(",").map(Number);
  const fallback = (process.env.JOURNAL_FALLBACK_STANDARD ?? "true") === "true";
  const serverTimeout = Number(process.env.JOURNAL_SERVER_TIMEOUT) || 2400;
  const clientTimeout =
    Number(process.env.JOURNAL_CLIENT_TIMEOUT_MS) || (serverTimeout + 120) * 1000;
  let attempts = 0;
  let timeouts = 0;
  let last = "";
  const tiers: Tier[] = ctx.tier === "flex" && fallback ? ["flex", "standard"] : [ctx.tier];
  for (const t of tiers) {
    const tries = t === ctx.tier ? waits.length + 1 : 1;
    for (let n = 0; n < tries; n++) {
      if (n > 0) await sleep((waits[n - 1] ?? 60) * 1000);
      holdBudget(ctx);
      attempts++;
      const started = performance.now();
      const row: Omit<Attempt, "status" | "code" | "ms"> = {
        at: new Date().toISOString(),
        scope: ctx.scope,
        model: ctx.model,
        asked: t,
        tier: t,
        tier_reported: false,
        served_as: null,
        thinking: ctx.thinking,
        attempt: attempts,
        finish: null,
        prompt: 0,
        cached: 0,
        output: 0,
        thoughts: 0,
        cost_usd: 0,
        cost_kind: "none",
      };
      const ms = () => Math.round(performance.now() - started);
      // The body is read inside the same guard: a reply cut off or late is a
      // timeout or network failure like one that never started.
      let status = 0;
      let text = "";
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "x-goog-api-key": key,
            "X-Server-Timeout": String(serverTimeout),
          },
          body: JSON.stringify(requestBody(prompt, t, ctx.thinking)),
          signal: AbortSignal.timeout(clientTimeout),
          // Bun gives up on a quiet connection after five minutes whatever
          // the signal says; a long answer is quiet for longer than that.
          timeout: false,
        } as RequestInit);
        status = res.status;
        text = await res.text();
      } catch (err) {
        const e = err as Error;
        const timedOut = e.name === "TimeoutError" || e.name === "AbortError";
        last = timedOut ? `timed out after ${ms()} ms` : `request failed: ${e.message}`;
        // A timeout, or a reply that broke off after an answering status, may
        // have been billed: reserved, and asked again once at most.
        const billable = timedOut || (status >= 200 && status < 300) || status === 504;
        record(ctx, {
          ...row,
          status: timedOut ? "timeout" : "network",
          code: status || null,
          ms: ms(),
          ...(billable ? { cost_usd: ctx.reserve, cost_kind: "reserve" as const } : {}),
        });
        if (billable && ++timeouts >= TIMEOUT_TRIES) throw new Error(last);
        continue;
      }
      let reply: Reply | null = null;
      if (status >= 200 && status < 300) {
        try {
          reply = JSON.parse(text) as Reply;
        } catch {
          last = `HTTP ${status}: the reply was not JSON`;
        }
      }
      if (reply !== null) {
        const usage = usageOf(reply);
        const served = servedTier(reply);
        const priced = served.tier ?? t;
        const cost = costOf(ctx.model, priced, usage);
        record(ctx, {
          ...row,
          tier: priced,
          tier_reported: served.tier !== null,
          served_as: served.raw,
          status: "ok",
          code: status,
          ms: ms(),
          finish: reply.candidates?.[0]?.finishReason ?? null,
          ...usage,
          cost_usd: cost,
          cost_kind: cost === null ? "none" : "estimate",
        });
        if (served.raw !== null && served.tier !== t) {
          process.stderr.write(`asked ${t}, the reply says it was served as ${served.raw}\n`);
        }
        return { reply };
      }
      if (status < 200 || status >= 300) last = `HTTP ${status}: ${text.slice(0, 400)}`;
      // A 504 may mean Google worked until its deadline, and an unreadable 200
      // was answered: neither is known to be free, so each is held like a
      // timeout, reserved and asked again once at most.
      const billable = status === 504 || (status >= 200 && status < 300);
      record(ctx, {
        ...row,
        status: "http",
        code: status,
        ms: ms(),
        ...(billable ? { cost_usd: ctx.reserve, cost_kind: "reserve" as const } : {}),
      });
      if (billable) {
        if (++timeouts >= TIMEOUT_TRIES) throw new Error(last);
        continue;
      }
      if (!retryable(status)) throw new Error(last);
    }
    if (t === "flex" && tiers.length > 1) {
      process.stderr.write(`flex refused every try (${last}); asking standard once\n`);
    }
  }
  throw new Error(last);
}

async function main(): Promise<number> {
  const ctx: Ctx = {
    model: modelFrom(process.argv.slice(2), process.env.JOURNAL_MODEL || "gemini-4-neon"),
    tier: process.env.JOURNAL_SERVICE_TIER === "standard" ? "standard" : "flex",
    thinking: process.env.JOURNAL_THINKING || "medium",
    scope: process.env.JOURNAL_SCOPE ?? "",
    log: process.env.JOURNAL_USAGE_LOG || undefined,
    budget: budgetFrom(process.env.JOURNAL_BUDGET_USD),
    reserve: Number(process.env.JOURNAL_TIMEOUT_RESERVE_USD ?? "0.75") || 0,
  };
  // A failure that is not the budget's is also noted beside the log, so run.sh
  // can tell a deferral from a failure in the same batch.
  const fail = (why: string): number => {
    process.stderr.write(`${why}\n`);
    if (ctx.log) appendFileSync(`${ctx.log}.failed`, `${ctx.scope}: ${why}\n`);
    return 1;
  };
  if (
    ctx.budget !== null &&
    costOf(ctx.model, ctx.tier, { prompt: 0, cached: 0, output: 0, thoughts: 0 }) === null
  ) {
    return fail(`${ctx.model} has no price on file, so a budget cannot be held; add it to PRICES`);
  }
  const prompt = await Bun.stdin.text();
  let asked: Asked;
  try {
    asked = await ask(prompt, ctx);
  } catch (err) {
    if (err instanceof BudgetReached) {
      process.stderr.write(`${err.message}\n`);
      return 3;
    }
    return fail((err as Error).message);
  }
  const text = replyText(asked.reply);
  if (!text.trim()) {
    return fail(
      `the model returned no text (finish ${asked.reply.candidates?.[0]?.finishReason ?? "none"})`,
    );
  }
  process.stdout.write(text);
  return 0;
}

if (import.meta.main) {
  main().then(
    (code) => process.exit(code),
    (err) => {
      process.stderr.write(`${(err as Error).message}\n`);
      process.exit(1);
    },
  );
}
