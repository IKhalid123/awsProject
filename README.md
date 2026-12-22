# Predictive maintenance pipeline (AWS, Terraform)

Streaming and batch pipeline on the AI4I 2020 dataset. See the project definition for the why.

## What is built so far

```
STREAM  replay.py -> IoT Core -+-> rule: every reading -> Firehose -> S3 raw/readings_stream/dt=.../
                               +-> 6 alert rules -> CloudWatch Logs + metrics -> alarm -> SNS email

BATCH   Terraform uploads readings_batch.csv + 3 reference tables -> S3 raw/

CURATE  Glue Python shell job (curate_readings.py)
          reads raw batch CSV (original Kaggle headers) + raw stream JSON (device names)
          -> reconciles schemas, drops replayed duplicates, runs data quality checks
          -> writes typed Parquet to curated/ (partitioned by event_date)
          -> writes a JSON quality report to quality/curate_readings/

LIVE    CloudWatch dashboard (alerts per minute, readings, Firehose delay, latest alerts) fed by the stream

QUERY   Glue crawlers -> Data Catalog (raw and curated databases) -> Athena workgroup + 7 saved queries

ORCHESTRATE  Step Functions: curate job (waits) -> curated crawler (polls) -> SNS success or failure email
             EventBridge schedule starts it daily at 06:00 UTC (disabled unless schedule_enabled = true)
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

One click (Step Functions runs the curate job, then the curated crawler, then emails the result):

```
terraform output -raw start_pipeline_command   # prints the command; run it
```

Or open Step Functions in the console, choose `predictive-maintenance-pipeline`, and press Start execution
(input can be `{}`). The graph view shows each step turning green. A failed data quality check fails the
Glue job, the execution goes red, and you get a "FAILED" email with the cause.

To run the daily schedule, set `schedule_enabled = true` in `terraform.tfvars` and apply. Turn it off again afterwards.

Running the pieces by hand (each takes a minute or two; add `--region eu-west-2` if your default differs):

```
aws glue start-crawler --name predictive-maintenance-raw-crawler --profile ismaeel_sso_session
aws glue start-job-run --job-name predictive-maintenance-curate-readings --profile ismaeel_sso_session
aws glue start-crawler --name predictive-maintenance-curated-crawler --profile ismaeel_sso_session
```

The raw crawler is not part of the state machine: it only catalogues raw data for exploring in Athena.

**Expected job result** (after one full replay): 8,000 batch rows + 1,000 stream rows = 9,000 curated rows,
0 duplicates removed (replaying twice would remove 1,000), status passed, and a `labels_consistent`
warning for 26 rows (24 batch, 2 stream). The quality report is in `s3://<bucket>/quality/curate_readings/`.

**In Athena:** workgroup `predictive-maintenance-workgroup`, database `predictive_maintenance_curated`,
then open Saved queries (the queries name the database themselves, so the editor's dropdown does not matter).
Results from the local run on this data:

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
refreshes by itself; QuickSight reads the curated tables (the stream arrives there when the pipeline runs) and
refreshes on a schedule. Different latency, different tool.

## Streaming demo

```
python scripts/replay.py --dry-run
terraform output -raw replay_command           # prints the real command
python scripts/check_landed.py --bucket <bucket> --profile <sso_profile>
```

Expect 1,000 records, 34 failures, 20 machines. CloudWatch metric sums:
TOOL_WEAR_HIGH 73, TORQUE_HIGH 21, RPM_HIGH 24, HEAT_DISSIPATION 11, POWER_OUT_OF_RANGE 9, OVERSTRAIN 10.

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

- SNS topic is not KMS-encrypted (CloudWatch alarms cannot publish to topics using the AWS managed key)
- The curate job does a full refresh each run. At scale this becomes overwrite-by-partition or incremental.
- Firehose partitions by arrival time; the curated layer partitions by event time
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

Builds start by themselves: Jenkins checks GitHub for new commits every 5 minutes (`pollSCM` in the Jenkinsfile; it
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
   otherwise **Poll SCM** with `H/5 * * * *`.

If `TF_VAR_bucket_name` in the `Jenkinsfile` differs from yours, change it. If you use QuickSight access,
also add `TF_VAR_quicksight_role_name`.

### Known gaps

- Same AWS account for every branch: a branch build only plans (read-only against shared state), it never applies
- No security scanning (tfsec or Checkov would be the next addition)
- Deploys with a person's SSO profile rather than a dedicated CI role

