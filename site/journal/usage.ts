#!/usr/bin/env bun
// Sum the journal's model requests (one JSON line each, from gemini.ts) into a
// Markdown table: per build, and the run's total, in tokens and estimated USD.
// Lines written before 2026-11-29 hold one answered call each and no status.
//
//   bun site/journal/usage.ts <usage.jsonl>

import { existsSync, readFileSync } from "node:fs";

export interface Call {
  scope: string;
  model: string;
  tier: string;
  prompt: number;
  cached: number;
  output: number;
  thoughts: number;
  /** Old lines: the requests behind one answer. */
  attempts?: number;
  status?: "ok" | "http" | "timeout" | "network";
  code?: number | null;
  tier_reported?: boolean;
  cost_usd: number | null;
  cost_kind?: "estimate" | "reserve" | "none";
}

export interface Row {
  scope: string;
  /** Answered calls. */
  calls: number;
  /** Every request sent, answered or not. */
  attempts: number;
  prompt: number;
  cached: number;
  output: number;
  thoughts: number;
  /** Requests that got no answer. */
  unanswered: number;
  timeouts: number;
  standard: number;
  /** Answers whose reply named no tier, priced at the tier asked for. */
  unreported: number;
  cost: number;
  reserve: number;
  unpriced: number;
}

const blank = (scope: string): Row => ({
  scope,
  calls: 0,
  attempts: 0,
  prompt: 0,
  cached: 0,
  output: 0,
  thoughts: 0,
  unanswered: 0,
  timeouts: 0,
  standard: 0,
  unreported: 0,
  cost: 0,
  reserve: 0,
  unpriced: 0,
});

function add(r: Row, c: Call): void {
  const answered = c.status === undefined || c.status === "ok";
  if (c.status === undefined) {
    const n = Math.max(c.attempts ?? 1, 1);
    r.attempts += n;
    r.unanswered += n - 1;
  } else {
    r.attempts++;
    if (!answered) r.unanswered++;
    if (c.status === "timeout") r.timeouts++;
  }
  r.prompt += c.prompt;
  r.cached += c.cached;
  r.output += c.output;
  r.thoughts += c.thoughts;
  if (answered) {
    r.calls++;
    if (c.tier !== "flex") r.standard++;
    if (c.tier_reported === false) r.unreported++;
    if (c.cost_usd === null) r.unpriced++;
  }
  if (typeof c.cost_usd === "number") {
    r.cost += c.cost_usd;
    if (c.cost_kind === "reserve") r.reserve += c.cost_usd;
  }
}

export function summarize(calls: readonly Call[]): { rows: Row[]; total: Row } {
  const by = new Map<string, Row>();
  const total = blank("total");
  for (const c of calls) {
    const row = by.get(c.scope) ?? blank(c.scope);
    by.set(c.scope, row);
    add(row, c);
    add(total, c);
  }
  return { rows: [...by.values()], total };
}

const n = (x: number): string => x.toLocaleString("en-US");
export const usd = (x: number): string => `$${x.toFixed(2)}`;

export function markdown(calls: readonly Call[], budget: number | null = null): string {
  if (calls.length === 0) return "No model calls this run.\n";
  const { rows, total } = summarize(calls);
  const models = [...new Set(calls.map((c) => c.model))].join(", ");
  const line = (r: Row, bold = false): string => {
    const b = (s: string) => (bold ? `**${s}**` : s);
    return `| ${b(r.scope || "(unlabelled)")} | ${r.calls} | ${r.attempts} | ${n(r.prompt)} | ${n(r.cached)} | ${n(r.output)} | ${n(r.thoughts)} | ${b(usd(r.cost))} |`;
  };
  const out = [
    `Model: ${models}. Estimated from list prices; the Google bill is the record.`,
    "",
    "| Build | Answers | Requests | Input tokens | Cached | Output tokens | Thinking tokens | Est. cost |",
    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ...rows.map((r) => line(r)),
    line(total, true),
    "",
  ];
  if (budget !== null) out.push(`Budget for this run: ${usd(budget)}.`);
  if (total.unanswered > 0) out.push(`${total.unanswered} request(s) got no answer.`);
  if (total.timeouts > 0) out.push(`${total.timeouts} request(s) timed out.`);
  if (total.reserve > 0)
    out.push(
      `${usd(total.reserve)} of the cost is reserved for requests that may have been billed without an answer.`,
    );
  if (total.standard > 0) out.push(`${total.standard} call(s) were answered on the Standard tier.`);
  if (total.unreported > 0)
    out.push(
      `${total.unreported} answer(s) did not say which tier served them; they are priced at the tier asked for.`,
    );
  if (total.unpriced > 0) out.push(`${total.unpriced} call(s) on a model with no price on file.`);
  return `${out.join("\n")}\n`;
}

export function readCalls(path: string): Call[] {
  if (!existsSync(path)) return [];
  const calls: Call[] = [];
  for (const l of readFileSync(path, "utf8").split("\n")) {
    if (!l.trim()) continue;
    try {
      calls.push(JSON.parse(l) as Call);
    } catch {
      // a torn line from a concurrent writer
    }
  }
  return calls;
}

if (import.meta.main) {
  const path = process.argv[2];
  if (!path) {
    console.error("usage: usage.ts <usage.jsonl>");
    process.exit(2);
  }
  const calls = readCalls(path);
  const raw = Number(process.env.JOURNAL_BUDGET_USD);
  process.stdout.write(markdown(calls, raw > 0 ? raw : null));
  const total = summarize(calls).total;
  console.error(
    `journal: ${total.calls} answers, ${total.attempts} requests, est. ${usd(total.cost)}`,
  );
}
