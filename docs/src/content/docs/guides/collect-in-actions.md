---
title: Collect in GitHub Actions
description: "The daily collect without Keelson or a model: the Collect workflow, its hosted and PrestoSports jobs, the shadow branch, the raw-HTML cache in S3, the run record, the dry run, and what has to be set up before it runs for real."
sidebar:
  order: 12
---

The `Collect` workflow (`.github/workflows/collect.yml`) runs the same
collector as the [daily cadence](../daily-cadence/), `collect-board`, straight
from a GitHub Actions job. There is no Keelson server and no model call: a
small driver, `uv run collect-direct` (`pipeline/scripts/collect_direct.py`),
does what the cadence's `collect` mode does around each `collect-board` call.

Until cutover it writes only to the **`shadow`** branch of each data home and
to the data bucket. The Mac's cadence stays production through the season,
and the parity check compares `shadow` with `main`.

## What one run does

1. **Plan.** For every level in the one levels list (`src/levels.ts`, the same
   list as `divisions` in `infra/main/variables.tf`; a test holds them
   together) and each gender, the conferences with a member this season
   resolve from membership (`pipeline/src/membership.py`; a test holds it to the
   cadence's `bin/resolve-membership.ts`),
   and each conference's programmes with them. A level with no conference yet
   (d3 today) gets no job. Each season unit is routed:
   - **presto** when any of its programmes collects through PrestoSports,
     which answers GitHub-hosted runners with HTTP 405 (measured by the
     cloud trial of PR #155, since removed);
   - **hosted** otherwise (Sidearm, WMT, and Harding's StatCrew school, whose
     live pages are Sidearm).

   The split is by unit, never by programme, because `collect-board` writes a
   unit's season files whole. In 2026 that is 80 hosted and 14 presto units.
2. **Collect the hosted units** on `ubuntu-latest`, one job per division.
3. **Collect the presto units** on the self-hosted runner labelled `presto`,
   after the hosted units of that division have landed.
4. **Land** each changed unit on `shadow` as one commit, and archive the raw
   pages to S3.

## The change rules

They are the cadence's, line for line, so the two pipelines agree on what a
change is:

| Result | When | Lands? |
| --- | --- | --- |
| `changed` | a new board file, or a board diff beyond the `collected_at` stamp | yes, one commit `collect(shadow): {CONF} {gender} {season}` |
| `no-change` | the only diff is `collected_at` | no; the stamp is kept in the run record |
| `lost` | a programme HEAD held is now a named gap (`missing`) | no, unless `accept_loss` names the conference |
| `failed` | `collect-board` exited non-zero or passed its 40-minute unit budget | no |
| `skipped` | a presto unit with no presto runner set up | no |

A run with a `failed` or `lost` unit lands every other unit and then ends red,
as the cadence exits 1.

## Work homes and landing

Each job collects into a **work home**: a slim copy of the data home's
`shadow` (the marker, `data/reference/`, `data/coverage.json` and every season
file of the season being collected, since `collect-board` reads sibling
conferences' rosters and boxes for identities) with its own throwaway git
repository. Each changed unit is one commit there.

`collect-direct land` replays those commits onto the `shadow` checkout. Board
and errors files are copied; `coverage.json` takes only the cells that commit
changed, so the hosted and presto jobs never overwrite each other's cells. If
the push is refused because `shadow` moved, it refetches and replays again.

`shadow` is its own lineage: created from `main` on the first run, then
written only by this workflow, so it is what the new pipeline would hold on
its own.

## The raw-HTML cache

The pages `collect-board` fetches, and their `.state.json` sidecars, live in
the data bucket in the same layout as a data home's `data/raw_html/`:

```
s3://touchline-data-{account}/raw/{division}/raw_html/{slug}/{season}-{gender}-{kind}.html (and .state.json)
```

Before collecting, a job restores the season's pages for its units'
programmes (`.github/scripts/raw-sync.sh down`); afterwards it archives what
the work home holds (`up`). Downloads keep the bucket's timestamps, so the
upload sends only new or changed pages. Nothing is ever deleted, and the
Actions cache is never used. The first runs start with an empty cache, which
only means every page is parsed as new; to bring the Mac's cache across, sync
`~/keelson/d2-soccer/data/raw_html/` to `raw/d2/raw_html/` (and d1 the same)
with Daniel's AWS CLI.

## The run record

Every job uploads `collect-record-{division}-{job}` (90 days), a
`touchline.collect-record/1` JSON document:

```json
{
  "schema": "touchline.collect-record/1",
  "division": "d2", "season": 2026, "job": "hosted",
  "run_id": "…", "rib_sha": "…", "started_at": "…", "finished_at": "…",
  "work_base": "…", "target_base": "…", "target_head": "…",
  "target_branch": "shadow", "main_sha": "…", "landed": ["collect(shadow): GAC men 2026"], "pushed": true,
  "units": [
    {"conference": "GAC", "gender": "men", "job": "hosted", "result": "no-change",
     "programmes": 7, "collected_at": "2026-11-24T14:21:07+00:00", "reason": null, "lost": [], "seconds": 41.2}
  ]
}
```

`collected_at` is the new pipeline's own collection time, set for `changed`
and `no-change` units. The parity check (`uv run check-parity`) reads it to
tell a unit this pipeline reproduced from one it merely inherited from `main`.

## The dry run

A pull request that touches the workflow or the driver, or a manual run with
`mode: dry-run`, collects the sample homes' conferences (GAC and A10, from
`samples/*/data/sample.json`) live into copies of `samples/d1-soccer` and
`samples/d2-soccer`. It uses no secrets, no bucket and no push. It passes when
every unit collected without a failure or a loss and `check-contracts` passes
on both copies, and it runs `check-parity` against the samples when that tool
is in the checkout. The copies and records are uploaded as `collect-dry-run`.

## Running it by hand

**Actions → Collect → Run workflow** takes `mode`, `divisions`,
`conferences`, `genders`, `accept_loss` (conferences whose loss is real) and
`refetch`. Manual runs work whatever `TOUCHLINE_COLLECT_UNTIL` says.

## Setting it up

Real runs need, on the rib's `production` environment:

| Setting | Kind | Who | Note |
| --- | --- | --- | --- |
| `AWS_ACCOUNT_ID` | variable | Daniel (infra/RUNBOOK.md) | the OIDC role `touchline-publish` trusts only `production` on `main` |
| `TOUCHLINE_APP_ID`, `TOUCHLINE_APP_PRIVATE_KEY` | variable, secret | Daniel ([GitHub App](https://github.com/ed-insights-ai/keelson-rib-touchline/blob/main/infra/GITHUB_APP.md)) | the App must be installed on `d1-soccer` and `d2-soccer`; it creates and pushes `shadow` |

A `ready` job checks these first and mints a test App token. If anything is
missing or wrong, a scheduled run ends green with a warning and collects
nothing, so it costs a few seconds; a manual run fails with the reason.

Four repository variables steer it:

| Variable | Effect |
| --- | --- |
| `TOUCHLINE_COLLECT_UNTIL` | `YYYY-MM-DD`. The schedule (14:17 UTC daily) collects through this date. Unset, scheduled runs do nothing. `2026-12-15` ends with the season. |
| `TOUCHLINE_COLLECT_TARGET` | `main` makes this workflow production: real runs land on each data home's `main`, with commits `collect(actions): {CONF} {gender} {season}`. Unset or anything else, they land on `shadow`. Before setting it, stop the Mac's cadence for the same units (it may keep the PrestoSports conferences until a presto runner exists). To roll back, unset it and revert the commits on `main`. |
| `TOUCHLINE_PRESTO_RUNNER` | `true` once a self-hosted runner labelled `presto` is registered. Otherwise the presto units are recorded `skipped` and everything else still lands. |
| `TOUCHLINE_PRESTO_RUNNER_INSTANCE` | The instance id of the AWS presto runner. Set, a small hosted job starts that instance once every division's hosted job is done. Unset, the runner is taken to be a machine that is always on. |

### The PrestoSports runner

PrestoSports answers GitHub-hosted runners with HTTP 405, and serves AWS
addresses: schedule pages read from AWS CloudShell on 2026-11-23 came back
whole. So the presto job runs on a self-hosted runner labelled `presto`,
registered to this repo only. While the repo is public, a pull request from a
fork could name the runner's label in its own copy of a workflow, so
**Settings → Actions → General → Approval for running fork pull request
workflows** must be **Require approval for all external contributors**, and
no such run is approved without reading its workflow changes. It needs no AWS
or GitHub App credentials: the job receives only its work home, and a hosted
job lands the result. The work home and the result travel as artifacts, which
any signed-in GitHub user can download while the repo is public, so both are
encrypted under the `TOUCHLINE_ARTIFACT_KEY` secret
(`.github/scripts/presto-artifact.sh`); without the secret the hand-over
fails rather than store them in the clear.

**The AWS runner** (`infra/bootstrap/runner.tf`) is one small EC2 instance
with one fixed address. A hosted job starts it just before the presto job is
queued, and it stops itself after 15 minutes with no job, so it runs about an
hour a day. Daniel sets it up once a season, from his signed-in CLIs:

```bash
cd ~/source/edinsights/keelson-rib-touchline/infra/bootstrap
aws login --profile touchline
export AWS_PROFILE=touchline-apply
terraform init -backend-config="bucket=touchline-tfstate-$(aws sts get-caller-identity --query Account --output text)"
terraform plan -out=tfplan      # adds the runner and one boundary statement
terraform apply tfplan

# Tell the workflow which instance to start.
gh variable set TOUCHLINE_PRESTO_RUNNER_INSTANCE -R ed-insights-ai/keelson-rib-touchline \
  --body "$(terraform output -raw presto_runner_instance_id)"

# The key the presto artifacts are encrypted under. It opens nothing else.
openssl rand -hex 32 | gh secret set TOUCHLINE_ARTIFACT_KEY -R ed-insights-ai/keelson-rib-touchline

# About three minutes after the apply, register the runner. The token lasts
# an hour and is used once.
export AWS_PROFILE=touchline
aws ssm send-command --region us-east-1 --document-name AWS-RunShellScript \
  --instance-ids "$(terraform output -raw presto_runner_instance_id)" \
  --parameters "commands=['/usr/local/bin/touchline-register-runner $(gh api -X POST repos/ed-insights-ai/keelson-rib-touchline/actions/runners/registration-token --jq .token)']" \
  --query Command.CommandId --output text

# A minute later this prints: touchline-presto-aws online
gh api repos/ed-insights-ai/keelson-rib-touchline/actions/runners --jq '.runners[] | "\(.name) \(.status)"'

gh variable set TOUCHLINE_PRESTO_RUNNER -R ed-insights-ai/keelson-rib-touchline --body true
```

A new instance that is not registered within an hour stops itself; start it
again with `aws ec2 start-instances --instance-ids {id}`. Its setup log is
`/var/log/touchline-runner-setup.log`, read through Systems Manager; no
inbound port is open.

**A presto job that ends in "The runner has received a shutdown signal"**
while the same runner goes on to take the next job was restarted, not
stopped: the idle stop powers the machine off, and a machine powering off
takes no more work. The usual cause is a package upgrade (the daily upgrade
timer catches up soon after each start) whose needrestart pass restarted the
runner service. A machine built from the current setup script has needrestart
set to list only. A machine built before that change (the setup script runs
on first boot only, and Terraform ignores edits to it) takes the setting
once, while it is running:

```bash
export AWS_PROFILE=touchline
id=$(terraform output -raw presto_runner_instance_id)   # in infra/bootstrap
aws ec2 start-instances --instance-ids "$id"            # if it is stopped; it idles off after 15 minutes
cat > /tmp/runner-no-restart.sh <<'EOF'
journalctl --no-pager -o short-iso --since '-3 days' -u 'actions.runner.*' \
  -u apt-daily-upgrade.service -u unattended-upgrades.service |
  grep -i -E 'stop|start|restart|upgrade' | tail -40
grep -h -i restart /var/log/unattended-upgrades/*.log 2>/dev/null | tail -20
install -d /etc/needrestart/conf.d
echo "\$nrconf{restart} = 'l';" > /etc/needrestart/conf.d/touchline.conf
cat /etc/needrestart/conf.d/touchline.conf
EOF
cmd=$(aws ssm send-command --region us-east-1 --document-name AWS-RunShellScript \
  --instance-ids "$id" --parameters "$(jq -Rs '{commands: [.]}' /tmp/runner-no-restart.sh)" \
  --query Command.CommandId --output text)
sleep 10; aws ssm get-command-invocation --region us-east-1 --command-id "$cmd" --instance-id "$id" \
  --query StandardOutputContent --output text
```

The journal and upgrade lines show what restarted the runner; the last line
reads `$nrconf{restart} = 'l';`.

After the season, set `presto_runner = false` in `terraform.tfvars` and apply:
the instance, its network and its address are destroyed and cost nothing.
GitHub forgets a runner it has not seen for 14 days, so the next season starts
with these same steps. To rebuild the machine on purpose, run
`terraform apply -replace='aws_instance.runner[0]'` and register again.

**A machine at home** works the same way and needs no instance variable:

1. **Settings → Actions → Runners → New self-hosted runner** on
   `keelson-rib-touchline`; follow the commands it shows, and at
   `config.sh` add `--labels presto`.
2. Install it as a service (`./svc.sh install && ./svc.sh start`) so it comes
   back after a restart. It needs `git`, `tar` and network access to the
   schools' sites; the job installs `uv` itself.
3. Set `TOUCHLINE_PRESTO_RUNNER` to `true`.

Keep one presto runner, not both: the schools' sites should see the collector
from one address. If the runner is off or cannot be started, the presto job
waits in the queue; the hosted units have already landed, and the next day's
run replaces the waiting job rather than stacking a backlog. Those 14 units
are then a day stale.

## Minutes

The hosted jobs run in parallel per division. A daily run is roughly the
cadence's collect time per division plus about two minutes of setup; the dry
run on a pull request is a few minutes. The presto job runs on the home
machine and costs no Actions minutes.
