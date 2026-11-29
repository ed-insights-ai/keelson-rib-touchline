// site/journal: the Gemini model command, the changed-conference rule and the
// cost summary behind the cloud journal (.github/workflows/journal.yml).

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  budgetFrom,
  costOf,
  modelFrom,
  replyText,
  requestBody,
  retryable,
  servedTier,
  spentIn,
  usageOf,
} from "../site/journal/gemini.ts";
import { nationalOwed, onlyKeys, sameMoment, staleKeys } from "../site/journal/stale.ts";
import { type Call, markdown, summarize } from "../site/journal/usage.ts";

const GEMINI = join(import.meta.dir, "..", "site", "journal", "gemini.ts");

describe("gemini.ts", () => {
  test("Flex is asked for at the top of the body, beside the thinking level", () => {
    const body = requestBody("hi", "flex", "medium") as Record<string, unknown>;
    expect(body.service_tier).toBe("flex");
    expect(body.generationConfig).toEqual({
      thinkingConfig: { thinkingLevel: "medium" },
      maxOutputTokens: 65536,
    });
    expect("service_tier" in (requestBody("hi", "standard", "low") as object)).toBe(false);
  });

  test("the reply's text leaves the thoughts out", () => {
    const reply = {
      candidates: [{ content: { parts: [{ text: "pondering", thought: true }, { text: "{}" }] } }],
    };
    expect(replyText(reply)).toBe("{}");
    expect(replyText({})).toBe("");
  });

  test("thinking bills as output and cached input at the cached rate", () => {
    const u = usageOf({
      usageMetadata: {
        promptTokenCount: 1_000_000,
        cachedContentTokenCount: 200_000,
        candidatesTokenCount: 100_000,
        thoughtsTokenCount: 100_000,
      },
    });
    // 0.8M x $1.50 + 0.2M x $0.075 + 0.2M x $7.50
    expect(costOf("gemini-4-neon", "flex", u)).toBeCloseTo(1.2 + 0.015 + 1.5, 6);
    expect(costOf("gemini-4-neon", "standard", u)).toBeCloseTo(2.4 + 0.03 + 3, 6);
    expect(costOf("some-other-model", "flex", u)).toBeNull();
  });

  test("the model comes from --model, else the default", () => {
    expect(modelFrom(["-p", "--model", "gemini-4-neon"], "x")).toBe("gemini-4-neon");
    expect(modelFrom(["-p"], "gemini-4-neon")).toBe("gemini-4-neon");
    expect(modelFrom(["-p", "--model", " "], "fallback")).toBe("fallback");
  });

  test("the served tier is read from the reply, never assumed", () => {
    expect(servedTier({ usageMetadata: { serviceTier: "flex" } as never })).toEqual({
      tier: "flex",
      raw: "flex",
    });
    expect(servedTier({ usageMetadata: { trafficType: "ON_DEMAND_FLEX" } as never }).tier).toBe(
      "flex",
    );
    expect(servedTier({ usageMetadata: { serviceTier: "STANDARD" } as never }).tier).toBe(
      "standard",
    );
    expect(servedTier({ usageMetadata: { serviceTier: "priority" } as never })).toEqual({
      tier: null,
      raw: "priority",
    });
    expect(servedTier({ usageMetadata: {} })).toEqual({ tier: null, raw: null });
  });

  test("the spend so far sums every line's cost, reserves included", () => {
    const dir = mkdtempSync(join(tmpdir(), "journal-spent-"));
    const log = join(dir, "usage.jsonl");
    writeFileSync(
      log,
      '{"cost_usd":1.25}\n{"cost_usd":0.75,"cost_kind":"reserve"}\n{"cost_usd":null}\n{"cost',
    );
    expect(spentIn(log)).toBeCloseTo(2, 10);
    expect(spentIn(join(dir, "none.jsonl"))).toBe(0);
    rmSync(dir, { recursive: true, force: true });
    expect(budgetFrom("5")).toBe(5);
    expect(budgetFrom("")).toBeNull();
    expect(budgetFrom("0")).toBeNull();
    expect(budgetFrom(undefined)).toBeNull();
  });

  test("capacity and rate answers are retried, a bad request is not", () => {
    expect([429, 500, 503, 504].every(retryable)).toBe(true);
    expect([400, 401, 403, 404].some(retryable)).toBe(false);
  });
});

describe("gemini.ts as the journal's model command", () => {
  let server: ReturnType<typeof Bun.serve>;
  let calls = 0;
  let mode: "capacity-then-answer" | "hang" | "gateway" = "capacity-then-answer";
  const dir = mkdtempSync(join(tmpdir(), "journal-gemini-"));
  const seen: Record<string, unknown>[] = [];
  const headers: Headers[] = [];

  beforeAll(() => {
    server = Bun.serve({
      port: 0,
      async fetch(req) {
        calls++;
        headers.push(req.headers);
        seen.push((await req.json()) as Record<string, unknown>);
        if (mode === "hang") {
          await Bun.sleep(2000);
          return new Response("late", { status: 500 });
        }
        if (mode === "gateway") return new Response("deadline", { status: 504 });
        if (calls === 1) return new Response("at capacity", { status: 503 });
        return Response.json({
          candidates: [
            {
              content: { parts: [{ text: "x", thought: true }, { text: '{"ok":true}' }] },
              finishReason: "STOP",
            },
          ],
          usageMetadata: {
            promptTokenCount: 10,
            candidatesTokenCount: 4,
            thoughtsTokenCount: 6,
            serviceTier: "flex",
          },
        });
      },
    });
  });

  afterAll(() => {
    server.stop(true);
    rmSync(dir, { recursive: true, force: true });
  });

  const run = (log: string, env: Record<string, string> = {}) => {
    const child = Bun.spawn([GEMINI, "-p", "--model", "gemini-4-neon"], {
      stdin: new Blob(["write the journal"]),
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        GEMINI_API_KEY: "test-key",
        GEMINI_API_BASE: server.url.origin,
        JOURNAL_RETRY_WAITS: "0",
        JOURNAL_USAGE_LOG: log,
        JOURNAL_SCOPE: "d2 men",
        ...env,
      },
    });
    return Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ]);
  };
  const lines = (log: string) =>
    readFileSync(log, "utf8")
      .trim()
      .split("\n")
      .map((l) => JSON.parse(l));

  test("reads stdin, logs the refused attempt and the answer, priced at the reported tier", async () => {
    calls = 0;
    mode = "capacity-then-answer";
    const log = join(dir, "usage.jsonl");
    const [out, , code] = await run(log);
    expect(code).toBe(0);
    expect(out).toBe('{"ok":true}');
    expect(seen[0]?.service_tier).toBe("flex");
    expect(headers[0]?.get("x-server-timeout")).toBe("2400");
    const [refused, answered] = lines(log);
    expect(refused).toMatchObject({ status: "http", code: 503, attempt: 1, cost_usd: 0 });
    expect(answered).toMatchObject({
      scope: "d2 men",
      model: "gemini-4-neon",
      status: "ok",
      asked: "flex",
      tier: "flex",
      tier_reported: true,
      served_as: "flex",
      attempt: 2,
      prompt: 10,
      output: 4,
      thoughts: 6,
      cost_kind: "estimate",
    });
    expect(answered.cost_usd).toBeCloseTo((10 * 1.5 + 10 * 7.5) / 1e6, 12);
  });

  test("at the budget nothing is asked, a marker is left and it exits 3", async () => {
    const log = join(dir, "spent.jsonl");
    writeFileSync(log, '{"scope":"d1 men","cost_usd":5.1}\n');
    const before = calls;
    const [, err, code] = await run(log, { JOURNAL_BUDGET_USD: "5" });
    expect(code).toBe(3);
    expect(calls).toBe(before);
    expect(err).toContain("journal budget reached");
    expect(existsSync(`${log}.budget`)).toBe(true);
    expect(existsSync(`${log}.failed`)).toBe(false);
  });

  test("a timed-out attempt is logged at the reserve and asked again once", async () => {
    mode = "hang";
    const log = join(dir, "timeout.jsonl");
    const before = calls;
    const [, err, code] = await run(log, {
      JOURNAL_CLIENT_TIMEOUT_MS: "200",
      JOURNAL_FALLBACK_STANDARD: "false",
      JOURNAL_TIMEOUT_RESERVE_USD: "0.75",
    });
    expect(code).toBe(1);
    expect(err).toContain("timed out");
    expect(calls - before).toBe(2);
    const got = lines(log);
    expect(got.map((l) => l.status)).toEqual(["timeout", "timeout"]);
    expect(got.every((l) => l.cost_kind === "reserve" && l.cost_usd === 0.75)).toBe(true);
    expect(spentIn(log)).toBeCloseTo(1.5, 10);
    expect(readFileSync(`${log}.failed`, "utf8")).toContain("d2 men: timed out");
  });

  test("a budget with an unpriced model is refused before anything is asked", async () => {
    const log = join(dir, "unpriced.jsonl");
    const before = calls;
    const child = Bun.spawn([GEMINI, "-p", "--model", "gemini-unpriced"], {
      stdin: new Blob(["x"]),
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        GEMINI_API_KEY: "test-key",
        GEMINI_API_BASE: server.url.origin,
        JOURNAL_USAGE_LOG: log,
        JOURNAL_BUDGET_USD: "5",
      },
    });
    const [err, code] = await Promise.all([new Response(child.stderr).text(), child.exited]);
    expect(code).toBe(1);
    expect(err).toContain("no price on file");
    expect(calls).toBe(before);
  });

  test("a 504 is held like a timeout: reserved and asked again once", async () => {
    mode = "gateway";
    const log = join(dir, "gateway.jsonl");
    const before = calls;
    const [, err, code] = await run(log);
    expect(code).toBe(1);
    expect(err).toContain("HTTP 504");
    expect(calls - before).toBe(2);
    expect(lines(log).map((l) => [l.code, l.cost_kind])).toEqual([
      [504, "reserve"],
      [504, "reserve"],
    ]);
  });
});

describe("stale.ts", () => {
  const dir = mkdtempSync(join(tmpdir(), "journal-stale-"));
  afterAll(() => rmSync(dir, { recursive: true, force: true }));

  test("a conference is stale when its journal names another collect, or is missing", () => {
    writeFileSync(
      join(dir, "journal-2026-men-gac.json"),
      JSON.stringify({ data_collected_at: "2026-11-20T12:32:34+00:00" }),
    );
    writeFileSync(
      join(dir, "journal-2026-men-psac.json"),
      JSON.stringify({ data_collected_at: "2026-11-20T12:00:00Z" }),
    );
    writeFileSync(join(dir, "journal-2026-men-cc.json"), "not json");
    const seasons = [
      { key: "gac", file: "journal-2026-men-gac.json", collectedAt: "2026-11-20T12:32:34Z" },
      { key: "psac", file: "journal-2026-men-psac.json", collectedAt: "2026-11-24T14:30:00Z" },
      { key: "cc", file: "journal-2026-men-cc.json", collectedAt: "2026-11-24T14:30:00Z" },
      { key: "nsic", file: "journal-2026-men-nsic.json", collectedAt: "2026-11-24T14:30:00Z" },
    ];
    expect(staleKeys(seasons, dir)).toEqual(["psac", "cc", "nsic"]);
  });

  test("the national journal is owed when a conference journal is newer, or it is missing", () => {
    const d = mkdtempSync(join(tmpdir(), "journal-national-"));
    const seasons = ["gac", "psac"].map((key) => ({
      key,
      file: `journal-2026-men-${key}.json`,
      collectedAt: "",
    }));
    const put = (name: string, at: string) =>
      writeFileSync(join(d, name), JSON.stringify({ generated_at: at }));
    const national = "journal-2026-men-national.json";
    expect(nationalOwed(seasons, d, national)).toBe(false);
    put("journal-2026-men-gac.json", "2026-11-26T15:00:00+00:00");
    expect(nationalOwed(seasons, d, national)).toBe(true);
    put(national, "2026-11-26T15:00:00Z");
    expect(nationalOwed(seasons, d, national)).toBe(false);
    put("journal-2026-men-psac.json", "2026-11-27T15:00:00+00:00");
    expect(nationalOwed(seasons, d, national)).toBe(true);
    rmSync(d, { recursive: true, force: true });
  });

  test("the same instant spelled two ways is the same collect", () => {
    expect(sameMoment("2026-11-20T12:32:34+00:00", "2026-11-20T12:32:34Z")).toBe(true);
    expect(sameMoment("2026-11-20T12:32:34Z", "2026-11-20T12:32:35Z")).toBe(false);
  });

  test("--only keeps the build's own conferences, in its order", () => {
    const seasons = ["gac", "psac", "cc"].map((key) => ({ key, file: "", collectedAt: "" }));
    expect(onlyKeys(seasons, "cc, GAC,a10")).toEqual(["gac", "cc"]);
    expect(onlyKeys(seasons, "")).toEqual([]);
  });
});

describe("usage.ts", () => {
  const call = (scope: string, over: Partial<Call> = {}): Call => ({
    scope,
    model: "gemini-4-neon",
    tier: "flex",
    prompt: 1000,
    cached: 0,
    output: 100,
    thoughts: 200,
    attempts: 1,
    cost_usd: 0.01,
    ...over,
  });

  test("old lines: sums per build and in total, and names retries and fallbacks", () => {
    const calls = [
      call("d2 men"),
      call("d2 men", { attempts: 3 }),
      call("d1 women", { tier: "standard", cost_usd: 0.02 }),
    ];
    const { rows, total } = summarize(calls);
    expect(rows.map((r) => [r.scope, r.calls])).toEqual([
      ["d2 men", 2],
      ["d1 women", 1],
    ]);
    expect(total.cost).toBeCloseTo(0.04, 10);
    expect(total.unanswered).toBe(2);
    const md = markdown(calls);
    expect(md).toContain("| **total** | 3 | 5 | 3,000 | 0 | 300 | 600 | **$0.04** |");
    expect(md).toContain("2 request(s) got no answer.");
    expect(md).toContain("1 call(s) were answered on the Standard tier.");
  });

  test("new lines count every request; reserves and unreported tiers are named", () => {
    const calls = [
      call("d3 men", { status: "http", code: 503, cost_usd: 0, prompt: 0, output: 0, thoughts: 0 }),
      call("d3 men", {
        status: "timeout",
        cost_usd: 0.75,
        cost_kind: "reserve",
        prompt: 0,
        output: 0,
        thoughts: 0,
      }),
      call("d3 men", { status: "ok", tier_reported: false, cost_usd: 0.1 }),
    ];
    const { total } = summarize(calls);
    expect([total.calls, total.attempts, total.unanswered, total.timeouts]).toEqual([1, 3, 2, 1]);
    expect(total.cost).toBeCloseTo(0.85, 10);
    const md = markdown(calls, 5);
    expect(md).toContain("| **total** | 1 | 3 |");
    expect(md).toContain("Budget for this run: $5.00.");
    expect(md).toContain("$0.75 of the cost is reserved");
    expect(md).toContain("1 answer(s) did not say which tier served them");
  });

  test("a run with no calls says so", () => {
    expect(markdown([])).toBe("No model calls this run.\n");
  });
});
