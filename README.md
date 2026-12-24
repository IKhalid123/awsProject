# Predictive maintenance pipeline (AWS, Terraform)

Streaming and batch pipeline on the AI4I 2020 dataset. See the project definition for the why.

## What is built

Two pipelines, one shared gold layer. The stream pipeline and the batch pipeline each have their own
extraction, Glue job, silver table, crawler and state machine. Gold merges them.

```
STREAM PIPELINE (live sensor readings)
  replay.py -> IoT Core (MQTT) -+-> rule: every reading -> Firehose -> bronze/readings_stream/dt=.../
                                +-> 6 alert rules -> CloudWatch Logs + metrics -> alarm -> SNS email  (fast path, skips the layers)
  Step Functions "stream-pipeline": stream_to_silver (Glue) -> silver stream crawler -> start gold
  silver/readings_stream/        tolerant: unreadable lines are skipped with a warning, an empty run succeeds

BATCH PIPELINE (two extraction methods)
  method 1  Kaggle CSV files   -> bronze/readings_batch/ and bronze/reference/alert_thresholds/   (loaded by Terraform)
  method 2  maintenance API    -> API Gateway (IAM-signed) + Lambda "fake CMMS"
            Lambda extractor   -> bronze/api/machines/ and bronze/api/work_orders/   (pages through the API, one file per run)
  Step Functions "batch-pipeline": extractor Lambda -> batch_to_silver (Glue) -> silver batch crawler -> start gold
  silver/readings_batch/, machines/, work_orders/, alert_thresholds/    strict: a failed quality check stops the run

GOLD (shared)  Step Functions "gold-pipeline": silver_to_gold (Glue) -> SNS success email
  00_fact_readings           merges both silver reading tables, one row per reading_id (the join point of the two pipelines)
  9 business tables          read fact_readings: failure rate by torque / tool wear / quality tier, alert rule effectiveness,
                             stream vs batch, data quality by source, failures by site and line, daily volumes, machine health

SERVE   Athena workgroup (scan-capped, KMS-encrypted results)  ->  QuickSight on the gold tables
        Redshift Serverless (optional, enable_redshift = true): gold tables loaded after each gold run
LIVE    CloudWatch dashboard (alerts per minute, readings, Firehose delay, latest alerts)
SCHEDULE  EventBridge: stream every 30 minutes, batch daily at 06:00 UTC. Both off unless enabled.
```

Always on: KMS key, S3 (TLS-only, public access blocked, versioned, lifecycle rules), scoped IAM, Firehose delivery alarm.

Dashboard: QuickSight, built by hand (see below). CI/CD: Jenkins, see the last section.

The AWS Budgets alert was removed: the organisation's service control policy denies `budgets:ModifyBudget`.

## Run it

```
pip install -r requirements.txt
python -m pytest tests -v                      # about 200 tests, no AWS needed
cp terraform.tfvars.example terraform.tfvars   # then edit
terraform init
terraform plan -out tfplan
terraform apply tfplan
```

## Run the pipelines

Each pipeline is one click. Step Functions has three state machines:

| State machine | Does | Starts gold afterwards? |
|---|---|---|
| `predictive-maintenance-stream-pipeline` | stream_to_silver, silver stream crawler | yes (asynchronously) |
| `predictive-maintenance-batch-pipeline` | API extractor Lambda, batch_to_silver, silver batch crawler | yes (asynchronously) |
| `predictive-maintenance-gold-pipeline` | silver_to_gold (fact table, then business tables), then the success email (and the Redshift load when enabled) | - |

```
terraform output -raw start_batch_pipeline_command     # prints the command; run it
terraform output -raw start_stream_pipeline_command
```

Or open Step Functions in the console and press Start execution (input `{}`). To run a pipeline without it starting
gold, use the input `{"trigger_gold": false}` (the Jenkins smoke test does, then runs gold once and waits for it).
A failed data quality check fails the Glue job, the execution goes red and you get a "FAILED" email with the cause.
Stream and batch send an email only when they fail; gold sends the success email.

**First run on an empty lake:** gold needs both silver reading tables, so run the batch pipeline and the stream
pipeline once (the stream pipeline needs readings in `bronze/readings_stream/`: run `replay.py` first) before gold.

To run the schedules, set `stream_schedule_enabled` / `batch_schedule_enabled = true` in `terraform.tfvars` and apply.
Turn them off again afterwards.

Running the pieces by hand (each takes a minute or two; add `--region eu-west-2` if your default differs):

```
aws lambda invoke --function-name predictive-maintenance-api-extractor --profile ismaeel_sso_session out.json
aws glue start-job-run --job-name predictive-maintenance-batch-to-silver --profile ismaeel_sso_session
aws glue start-job-run --job-name predictive-maintenance-stream-to-silver --profile ismaeel_sso_session
aws glue start-job-run --job-name predictive-maintenance-silver-to-gold --profile ismaeel_sso_session
```

The bronze crawler is not part of any state machine: it only catalogues bronze data for exploring in Athena.

The maintenance API is real HTTP: `terraform output api_base_url`. Its routes need an AWS signature, so a browser gets
"Forbidden"; the extractor Lambda signs its calls. Its data is synthetic and generated by
`python scripts/generate_api_data.py` (seeded, so it is the same every time).

**Expected job result** (after one full replay): 8,000 batch rows in `silver/readings_batch` and 1,000 stream rows in
`silver/readings_stream`, 9,000 in `fact_readings`, status passed, and a `labels_consistent` warning for 26 rows
(24 batch, 2 stream). Replaying the stream twice removes 1,000 duplicates in the stream job. The quality reports are in
`s3://<bucket>/quality/batch_to_silver/`, `quality/stream_to_silver/` and `quality/silver_to_gold/`.

**In Athena:** workgroup `predictive-maintenance-workgroup`, gold database `predictive_maintenance_gold`
(ten tables: `fact_readings` and nine business tables) and silver database `predictive_maintenance_silver`. Each gold table has a saved query named `gold_<table>`.
Results from the local run on this data (the gold tables hold these):

- Failure rate for torque over 60 Nm is about 41%, against a baseline of 3.4%
- Failure rate for tool wear of 200 minutes or more is about 16.5%
- All rules combined catch about 97% of failures, but only about 25% of alerts are real failures
- HEAT_DISSIPATION, OVERSTRAIN and POWER_OUT_OF_RANGE show 100% precision **by construction**:
  the dataset generated its failures from exactly those rules. Say so before someone asks.

## Live dashboard (streaming)

`terraform output live_dashboard_url` opens a CloudWatch dashboard that builds while a replay runs. Open it first,
set the refresh (top right) to 10 seconds, then run a slow replay so there is something to watch:

```
python scripts/replay.py --rate 4 --profile <sso_profile> --region eu-west-2 --endpoint https://<iot_endpoint>
```

1,000 readings at 4 a second take about 4 minutes. CloudWatch metrics have one-minute granularity, so a replay
shorter than about 3 minutes shows only a spike. The "Latest alerts" table comes from the alerts log group.

Why CloudWatch for the live view and QuickSight for analysis: CloudWatch shows metrics within a minute and
refreshes by itself; QuickSight reads the gold tables (streamed readings reach them when the pipeline runs) and
refreshes on a schedule. Different latency, different tool.

## Streaming demo

```
python scripts/replay.py --dry-run
terraform output -raw replay_command           # prints the real command
python scripts/check_landed.py --bucket <bucket> --profile <sso_profile>
```

Expect 1,000 records, 34 failures, 20 machines. CloudWatch metric sums:
TOOL_WEAR_HIGH 73, TORQUE_HIGH 21, RPM_HIGH 24, HEAT_DISSIPATION 11, POWER_OUT_OF_RANGE 9, OVERSTRAIN 10.

## Check everything is working (go/no-go)

```
python scripts/verify_deployment.py --bucket <bucket> --profile <sso_profile>
```

Read-only. Checks the data in S3 (CSV files and API extracts), the latest quality report of each pipeline, the silver and gold
tables, a row count in Athena, the last run of each of the three state machines, the IoT rules and Firehose, the alarms and dashboard, the confirmed email subscription, and the
security claims (KMS encryption, public access blocked, key rotation). Prints OK, WARN or FAIL for each and exits 1
if anything fails. Run it the morning of the presentation. With Redshift enabled, add
`--redshift-workgroup <name> --redshift-secret-arn <arn>` (from `terraform output`) to check the warehouse row count too.

## Medallion layers

| Layer | Where | Contents | Built by |
|---|---|---|---|
| Bronze | `s3://<bucket>/bronze/`, database `..._bronze` | data exactly as it arrived, never edited | Firehose (stream), Terraform upload (CSV files), extractor Lambda (API) |
| Silver | `silver/`, database `..._silver` | validated, typed Parquet. One reading table per pipeline, plus machines, work orders, thresholds | `stream_to_silver.py`, `batch_to_silver.py` and their crawlers |
| Gold | `gold/`, database `..._gold` | the conformed fact table and the aggregated tables for dashboards | `silver_to_gold.py` (Athena CTAS) |

The stream is a micro-batch medallion: Firehose lands a new file in bronze every 60 seconds and the stream pipeline
turns the accumulated files into silver. Anything that must react in seconds (the six alert rules) bypasses the layers
and runs inside IoT Core. A streaming engine (Spark Structured Streaming, Flink) would be the next step if readings had to
reach silver continuously.

To add a gold table, add a SQL file to `gold_models/` named `NN_table_name.sql` (a SELECT over `${gold_database}.fact_readings`,
`${database}.machines` and the other tables; `${database}` is the silver database). Terraform uploads it, the gold job builds
it, and it gets a saved query. Models are built in file-name order, so `00_fact_readings.sql` always runs first. The same files
are tested against the silver output in `tests/test_queries.py`.

## Redshift Serverless (optional serving layer)

Set `enable_redshift = true` in `deployment.auto.tfvars`, commit and push (Jenkins applies it), or run `terraform apply`.

- Why: Athena is serverless and fine for the pipeline and ad hoc work, but dashboards and many concurrent users want a
  warehouse that answers repeated queries quickly, supports permissions per user and group, and can be shared between teams.
  Redshift Serverless gives that without managing a cluster, and it pauses when idle.
- How it is loaded: after `silver_to_gold`, the gold state machine runs `CREATE EXTERNAL SCHEMA gold_lake` (Redshift Spectrum
  over the gold Glue database) and then, in one transaction, drops and recreates `gold.<table>` as a copy of each gold table.
  Readers never see a half-loaded warehouse. The state machine calls the Redshift Data API, so nothing connects over the network.
- Security: the workgroup is private (no inbound rules, not publicly accessible). The admin password is generated by Redshift and
  held in Secrets Manager, never in code. The Spectrum role can only read `gold/*`.
- Check it: `python scripts/verify_deployment.py ... --redshift-workgroup <name> --redshift-secret-arn <arn>`, or use the Redshift
  query editor v2 with the secret.
- Not done (a known limitation): the loader signs in as the admin user. A production setup would use a dedicated load user with
  its own secret, plus per-group grants for analysts. QuickSight stays on Athena by default; pointing it at Redshift needs a
  VPC connection or a public endpoint, which this stack deliberately does not open.

## Moving an existing deployment from the single pipeline to this layout

Do it in two steps so a problem is easy to find.

**Step 1: the pipeline split** (`enable_redshift = false`). Push the change. The Terraform plan replaces the old job, crawler and
state machine (`bronze-to-silver`, `silver-crawler`, `predictive-maintenance-pipeline`) and the two EventBridge
resources, so Jenkins stops at the **Approve** step because it destroys things: read the summary, then Apply. The Smoke test
then runs batch, stream and gold in turn.

One-off cleanup afterwards, because the old silver tables stay in the Data Catalog:

```
aws glue delete-table --database-name predictive_maintenance_silver --name readings --profile ismaeel_sso_session
aws glue delete-table --database-name predictive_maintenance_silver --name maintenance_schedule --profile ismaeel_sso_session
```

(`verify_deployment.py` warns until they are gone.) The old files under `silver/readings/` and `silver/maintenance_schedule/` are
removed by the first batch run.

**Step 2: Redshift.** Set `enable_redshift = true`, push, approve the plan (it adds, destroys nothing), and run the gold pipeline
once more. Redshift takes a few minutes to create.

## Shutting down for the night

Nothing in the stack starts by itself while the two schedules are off (the default). To confirm, and to stop anything running:

```
python scripts/overnight_check.py --bucket <bucket> --profile <sso_profile>           # report only
python scripts/overnight_check.py --bucket <bucket> --profile <sso_profile> --stop    # also stop running work
```

It exits 0 only when everything is idle. It cannot see Jenkins, a replay in a terminal, or QuickSight; the script
prints reminders for those. A few things bill while idle even when nothing runs (the KMS key, the CloudWatch
dashboard and alarms, stored data, a QuickSight subscription). Only `terraform destroy` removes those.

## Tear down

```
terraform destroy
```

## Untested here (check on first apply and first run)

I cannot deploy from the sandbox. The job logic and all SQL are tested locally on the real data
(including on older pandas and pyarrow), and the Terraform is formatted, parsed and cross-checked.
What remains unproven is how AWS behaves:

- **The new Lambda zips and API Gateway.** `terraform init` adds the `archive` provider to `.terraform.lock.hcl` the first time:
  commit the updated lock file. The API's IAM authorisation and the extractor's SigV4 signing are tested locally with fakes,
  not against API Gateway.
- **Redshift.** The external schema, the Data API calls and the managed admin secret are unproven until the first run with
  `enable_redshift = true`.
- **`--library-set analytics`** supplying pandas and pyarrow to the Python shell job. If the job fails on an
  import, the fallback is `"--additional-python-modules" = "pandas,pyarrow"` in `modules/glue-job/main.tf`.
- Python shell job size: set to 1 DPU. 0.0625 may also work, but pandas plus pyarrow is a tight fit in memory.
- Crawler table names and the type of the `event_date` partition column. The saved queries cast it, so either works.
- Step Functions details: the `Glue.CrawlerRunningException` retry name, and the 20 second wait that guards against a crawler
  still showing READY just after it starts.
- Whether the organisation's policies block anything else (Glue, Athena).

## Known gaps

- The Athena workgroup does not enforce its settings (Athena refuses CTAS with a table location in an enforcing workgroup),
  so a client could send query results to another location or skip encryption. A production setup would use a second,
  enforced workgroup for analysts and keep this one for the pipeline.
- SNS topic is not KMS-encrypted (CloudWatch alarms cannot publish to topics using the AWS managed key)
- The silver jobs and the gold job do a full refresh each run. At scale this becomes overwrite-by-partition or incremental.
- Firehose partitions by arrival time; silver partitions by event time
- Glue's AWS managed policy is broader than ideal; data access is scoped separately
- Stream and batch start gold without waiting for it, so a gold failure does not fail the pipeline that started it (it sends its own email).
  Two pipelines finishing together start two gold runs; the second waits and retries while the first holds the Glue job.
- The state machines have no CloudWatch logging (execution history in the console is the audit trail)
- Glue Data Quality (managed DQDL rulesets) is not used. Checks run inside the job so they can gate the pipeline.

## CI/CD with Jenkins and GitHub

The `Jenkinsfile` runs on every push:

| Stage | What it does | Runs on |
|---|---|---|
| Set up Python | virtual environment and `requirements.txt` | every branch |
| Test | all pytest tests (no AWS needed), results shown in Jenkins | every branch |
| Terraform checks | `fmt -check`, `init -backend=false`, `validate` | every branch |
| AWS login check | fails fast with a clear message if the SSO session has expired | every branch |
| Terraform plan | plan plus a one-line summary (adds, changes, destroys) | every branch |
| Approve | a person reads the summary and clicks Apply. **Skipped automatically when the plan destroys nothing**; any destroy, or the `REQUIRE_APPROVAL` build parameter, makes it wait | `main` only |
| Terraform apply | applies the exact plan that was approved | `main` only |
| Smoke test | runs the real batch and stream pipelines, then gold, and fails the build if any of them, or their data quality checks, fail | `main` only |

Builds start by themselves: Jenkins checks GitHub for new commits every 2 minutes (`pollSCM` in the Jenkinsfile; it
applies from the first build that loads the file). Unattended applies are limited to plans that destroy nothing.
Expired SSO sessions are the usual reason an automatic build fails, at the 'AWS login check' stage.

### One-time GitHub setup (PyCharm)

1. Move the project out of OneDrive if you can. Git and OneDrive both sync files and can conflict.
2. Check `.gitignore` is present. It keeps `terraform.tfvars`, state files, `.venv/` and `.idea/` out of GitHub.
3. On github.com create a new repository (no README, no .gitignore). Private is the safer default.
4. In a terminal in the project folder:

```
git init -b main
git add .
git status                      # check: no terraform.tfvars, .venv, .idea or .terraform
git commit -m "Predictive maintenance pipeline"
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

GitHub does not accept your password. Sign in through PyCharm (Settings > Version Control > GitHub)
or use a personal access token as the password. Commit `.terraform.lock.hcl` once it exists.

### One-time Jenkins setup

On the Jenkins agent: `terraform`, AWS CLI v2, `python3` (with `venv`) and `git`, and an AWS SSO profile named
`ismaeel_sso_session` that is logged in (`aws sso login`). SSO sessions expire, which is fine for a demo; a
production pipeline would use an IAM role or GitHub OIDC instead.

1. Credentials: add a **Secret text** credential with ID `pm-notification-email` holding the alert email address.
   If the repository is private, add a GitHub token as a **Username with password** credential.
2. New Item > **Pipeline** (or Multibranch Pipeline) > Pipeline script from SCM > Git > the repository URL >
   branch `main` > script path `Jenkinsfile`.
3. Trigger: a GitHub webhook to `<jenkins url>/github-webhook/` if Jenkins is reachable from the internet,
   otherwise **Poll SCM** with `H/2 * * * *`.

If `TF_VAR_bucket_name` in the `Jenkinsfile` differs from yours, change it. If you use QuickSight access,
also add `TF_VAR_quicksight_role_name`.

### Known gaps

- The Athena workgroup does not enforce its settings (Athena refuses CTAS with a table location in an enforcing workgroup),
  so a client could send query results to another location or skip encryption. A production setup would use a second,
  enforced workgroup for analysts and keep this one for the pipeline.
- Same AWS account for every branch: a branch build only plans (read-only against shared state), it never applies
- No security scanning (tfsec or Checkov would be the next addition)
- Deploys with a person's SSO profile rather than a dedicated CI role

### Optional, later: instant builds with a GitHub webhook and ngrok

Not set up yet: builds currently start by polling (above). To switch, do the steps below, then add `githubPush()` to the
`triggers` block in the Jenkinsfile (only after the GitHub plugin is confirmed installed, or the pipeline will not load).

Jenkins runs on a private machine, so GitHub cannot call it directly. A tunnel (ngrok) gives it a public URL.
This exposes Jenkins to the internet, and Jenkins holds a copy of your AWS config, so only do this with care:

1. Jenkins must require login (Manage Jenkins > Security: no anonymous access) and use a strong admin password.
2. Run the tunnel with basic auth in front of it if your ngrok version supports it, for example
   `ngrok http 8080 --basic-auth "github:<long random password>"`.
3. Confirm the **GitHub** plugin is installed (Manage Jenkins > Plugins > Installed), because `githubPush()` in the Jenkinsfile needs it.
4. GitHub repository > Settings > Webhooks > Add webhook: Payload URL `https://<user>:<password>@<ngrok-domain>/github-webhook/`
   (the trailing slash matters), content type `application/json`, event "Just the push event".
5. Check Recent Deliveries shows a green tick (HTTP 200), then push a change and watch a build start.
6. When finished: stop ngrok and delete the webhook.

ngrok URLs change each time the tunnel restarts unless you reserve a domain, and a changed URL needs the webhook updated.

