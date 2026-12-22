# Predictive maintenance pipeline (AWS, Terraform)

Streaming and batch pipeline on the AI4I 2020 dataset. See the project definition for the why.

## What is built so far

```
INGEST (two ways in)
  STREAM  replay.py -> IoT Core -+-> rule: every reading -> Firehose -> bronze/readings_stream/dt=.../
                                 +-> 6 alert rules -> CloudWatch Logs + metrics -> alarm -> SNS email
  BATCH   historical readings + reference tables (loaded by Terraform for now) -> bronze/

BRONZE  data exactly as it arrived (CSV with original Kaggle headers, newline-delimited JSON, kept unchanged)
   |  Glue Python shell job bronze_to_silver.py: reconcile schemas, drop replayed duplicates,
   |  run data quality checks (errors stop the run; warnings are reported), write typed Parquet
SILVER  clean, validated, typed Parquet, partitioned by event date            (silver/)
   |  Glue Python shell job silver_to_gold.py: every SQL file in gold_models/ becomes a table
   |  via Athena CTAS
GOLD    business-ready tables for dashboards                                   (gold/)
           failure rate by torque / tool wear / quality tier, alert rule effectiveness,
           stream vs batch, data quality by source, machine health, daily volumes

SERVE   Athena workgroup (scan-capped, results KMS-encrypted by default)  ->  QuickSight on gold tables
LIVE    CloudWatch dashboard (alerts per minute, readings, Firehose delay, latest alerts)
ORCHESTRATE  Step Functions: bronze_to_silver (waits) -> silver crawler (polls) -> silver_to_gold (waits)
             -> SNS success or failure email.  EventBridge schedule: daily 06:00 UTC, off unless enabled.
```

Always on: KMS key, S3 (TLS-only, public access blocked, versioned, lifecycle rules), scoped IAM, Firehose delivery alarm.

Dashboard: QuickSight, built by hand (see below). CI/CD: Jenkins, see the last section.

The AWS Budgets alert was removed: the organisation's service control policy denies `budgets:ModifyBudget`.

## Run it

```
pip install -r requirements.txt
python -m pytest tests -v                      # 40 tests, no AWS needed
cp terraform.tfvars.example terraform.tfvars   # then edit
terraform init
terraform plan -out tfplan
terraform apply tfplan
```

## Run the pipeline

One click (Step Functions runs bronze to silver, the silver crawler, silver to gold, then emails the result):

```
terraform output -raw start_pipeline_command   # prints the command; run it
```

Or open Step Functions in the console, choose `predictive-maintenance-pipeline`, and press Start execution
(input can be `{}`). The graph view shows each step turning green. A failed data quality check fails the
Glue job, the execution goes red, and you get a "FAILED" email with the cause.

To run the daily schedule, set `schedule_enabled = true` in `terraform.tfvars` and apply. Turn it off again afterwards.

Running the pieces by hand (each takes a minute or two; add `--region eu-west-2` if your default differs):

```
aws glue start-job-run --job-name predictive-maintenance-bronze-to-silver --profile ismaeel_sso_session
aws glue start-crawler --name predictive-maintenance-silver-crawler --profile ismaeel_sso_session
aws glue start-job-run --job-name predictive-maintenance-silver-to-gold --profile ismaeel_sso_session
```

The bronze crawler is not part of the state machine: it only catalogues bronze data for exploring in Athena.

**Expected job result** (after one full replay): 8,000 batch rows + 1,000 stream rows = 9,000 silver rows,
0 duplicates removed (replaying twice would remove 1,000), status passed, and a `labels_consistent`
warning for 26 rows (24 batch, 2 stream). The quality reports are in `s3://<bucket>/quality/bronze_to_silver/` and `quality/silver_to_gold/`.

**In Athena:** workgroup `predictive-maintenance-workgroup`, gold database `predictive_maintenance_gold`
(nine tables) and silver database `predictive_maintenance_silver`. Each gold table has a saved query named `gold_<table>`.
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

Read-only. Checks the data in S3, the latest quality report, the silver and gold tables, a row count in Athena, the last
Step Functions run, the IoT rules and Firehose, the alarms and dashboard, the confirmed email subscription, and the
security claims (KMS encryption, public access blocked, key rotation). Prints OK, WARN or FAIL for each and exits 1
if anything fails. Run it the morning of the presentation.

## Medallion layers

| Layer | Where | Contents | Built by |
|---|---|---|---|
| Bronze | `s3://<bucket>/bronze/`, database `..._bronze` | data exactly as it arrived, never edited | Firehose (stream), Terraform upload (batch) |
| Silver | `silver/`, database `..._silver` | merged, de-duplicated, validated, typed Parquet | `bronze_to_silver.py` + silver crawler |
| Gold | `gold/`, database `..._gold` | aggregated tables for dashboards | `silver_to_gold.py` (Athena CTAS) |

To add a gold table, add a SQL file to `gold_models/` (a SELECT over `${database}.readings` and the other silver tables, named
`NN_table_name.sql`). Terraform uploads it, the gold job builds it, and it gets a saved query. The same files are tested
against the silver output in `tests/test_queries.py`.

## Is Redshift the right fit?

Not deployed. The data is 9,000 rows, Athena queries it serverlessly and charges per query, and Redshift adds a warehouse to
run, secure and pay for. It would make sense when most of these are true:

- hundreds of GB or more in gold, joined and aggregated repeatedly
- many people querying at once, and dashboards that must answer in about a second
- repeated heavy joins that benefit from distribution keys, materialized views or result caching
- a need to share data between teams or accounts, or workload isolation

If it were adopted, gold would stay in S3 as Parquet, Redshift Serverless would read it through Spectrum (or `COPY` it in),
and QuickSight would point at Redshift instead of Athena. Nothing upstream would change. Check current Redshift Serverless
pricing before quoting a cost.

## Moving an existing deployment from the old layout (raw and curated)

This restructure renames S3 prefixes, databases, crawlers and jobs, so the plan shows resources being replaced and
Jenkins will stop at the approval step (it destroys things). Review, then approve. Afterwards:

```
aws s3 sync s3://<bucket>/raw/readings_stream s3://<bucket>/bronze/readings_stream    # keep the streamed data (or just replay again)
aws s3 rm s3://<bucket>/raw/ --recursive
aws s3 rm s3://<bucket>/curated/ --recursive
```

Then start the pipeline once so silver and gold are built.

## Shutting down for the night

Nothing in the stack starts by itself while the daily schedule is off (the default). To confirm, and to stop anything running:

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
- Both jobs do a full refresh each run. At scale this becomes overwrite-by-partition or incremental.
- Firehose partitions by arrival time; silver partitions by event time
- Glue's AWS managed policy is broader than ideal; data access is scoped separately
- The state machine has no CloudWatch logging (execution history in the console is the audit trail)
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
| Smoke test | runs the real Step Functions pipeline and fails the build if it, or its data quality checks, fail | `main` only |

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

