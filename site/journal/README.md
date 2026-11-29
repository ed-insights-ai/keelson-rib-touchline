# The cloud journal

The AI journals on the site (one per conference and build, plus a national one
per build) are written by `.github/workflows/journal.yml`. It runs
touchline-ui's own journal CLI (`bun run journal run --write`) and uses
Gemini as its model command. The validator still drops every claim the data
cannot recompute. Until 2026-11-21 the Mac wrote the journals with `claude -p`.

| File | Does |
|---|---|
| `gemini.ts` | The model command. It reads the prompt on stdin, calls `generateContent` on the Flex tier with retries, and prints the answer. It appends one line per request, answered or not, to `JOURNAL_USAGE_LOG`: the outcome, the tier the reply says served it, tokens and estimated cost. It refuses to ask once the log's total reaches `JOURNAL_BUDGET_USD`. |
| `stale.ts` | Lists a build's conferences collected since their journal was written: the journal's `data_collected_at` is not the season file's `collected_at`. A collect commits only what changed, so a quiet conference calls no model. It also says when the national journal is older than a conference journal. |
| `run.sh` | For each division and gender, it writes the stale conferences, then the national journal when any conference was written. |
| `usage.ts` | Sums the usage log into the run summary's cost table. |

## Switches

- **`TOUCHLINE_JOURNALS=on`** (repository variable): Publish site calls the
  journal job before its site job. Unset, Publish site writes no journals.
  A failed journal job never holds back the site or the snapshot release.
- **`GEMINI_API_KEY`**: a secret in the `production` environment.
- **The touchline-publisher App on touchline-ui**: needs Contents read and
  write. The job commits the journals to touchline-ui main as
  `chore(journal): cloud run DATE [keys]`.
- **Optional variables:** `TOUCHLINE_JOURNAL_MODEL` (default `gemini-4-neon`),
  `TOUCHLINE_JOURNAL_TIER` (`flex` default, or `standard`) and
  `TOUCHLINE_JOURNAL_THINKING` (`low`, `medium` default, `high`, `xhigh`) and
  `TOUCHLINE_JOURNAL_BUDGET` (USD per run, default `5`).

## Trial

```sh
gh workflow run journal.yml -R ed-insights-ai/keelson-rib-touchline \
  -f conferences=gac,psac -f divisions=d2 -f genders=men -f national=false -f commit=false
```

A trial keeps the journals as the run's `journals` artifact instead of
committing them. The run summary has the token and cost table, and the
`journal-usage` artifact keeps the raw lines for 90 days.

## Cost

Prices are Google's list prices for Gemini 4 Neon as of November 2026, in USD
per million tokens:

| Tier | Input | Cached input | Output, thinking included |
|---|---|---|---|
| Flex | $1.50 | $0.075 | $7.50 |
| Standard | $3 | $0.15 | $15 |

Flex can refuse a request when Google's capacity is short. `gemini.ts` retries
after 10, 30, 90 and 180 seconds, then asks the Standard tier once, and the
summary counts those fallbacks. Flex also queues: one answer can take 25
minutes. Until 2026-11-29 the client gave up at 15 minutes and asked again,
and Google very likely billed the abandoned request too, which fits about $30 of credit
going in three days while the log estimated far less. Now Google is given 40
minutes (`X-Server-Timeout`), a timed-out request (or a 504, or an unreadable
reply) is asked again only once,
and each one is charged a $0.75 reserve in the log because it may have been
billed.

Every request is a line in the log, so the summary shows answers and requests
apart. An answer is priced at the tier its reply reports
(`usageMetadata.serviceTier`); when the reply names none, it is priced at the
tier asked for and the summary says how many were.

**Budget.** Before each request `gemini.ts` sums the log. At or over
`JOURNAL_BUDGET_USD` it asks nothing, leaves `usage.jsonl.budget`, and exits 3.
`run.sh` then stops, with a warning rather than a failure; any other model
failure is noted in `usage.jsonl.failed` and still fails the run. With a budget
set, a model with no price in `gemini.ts` is refused before anything is asked. The conferences not
written stay stale, so the next run writes them. A national journal older
than one of its conference journals is written by the next run too, even when
no conference changed (`stale.ts` prints `national` for it). Up to eight requests
are in flight at once, so a run can pass the budget by what those cost.

The figures are estimates; the Google bill is the record.
