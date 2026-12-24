"""Guards against the mistakes that are easy to make when pushing to GitHub."""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MUST_IGNORE = [".terraform/", "terraform.tfvars", "*.tfstate", "*.tfstate.*", ".venv/", ".idea/", "tfplan", ".ci-home/"]


def test_gitignore_covers_secrets_state_and_environments():
    lines = {l.strip() for l in (ROOT / ".gitignore").read_text().splitlines()}
    assert [p for p in MUST_IGNORE if p not in lines] == []


def test_lock_file_is_not_ignored():
    # Commit .terraform.lock.hcl so CI uses the same provider versions as you.
    rules = [l.strip() for l in (ROOT / ".gitignore").read_text().splitlines() if not l.strip().startswith("#")]
    assert ".terraform.lock.hcl" not in rules


def test_nothing_sensitive_is_tracked_by_git():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
    bad = [f for f in tracked if re.search(r"(\.tfstate|terraform\.tfvars$|^\.terraform/|^\.venv/|^tfplan$|\.pem$)", f)]
    assert bad == []


def test_jenkinsfile_references_things_that_exist():
    jenkinsfile = (ROOT / "Jenkinsfile").read_text()
    for script in re.findall(r"scripts/\w+\.py", jenkinsfile):
        assert (ROOT / script).exists(), script
    outputs = (ROOT / "outputs.tf").read_text()
    for name in re.findall(r"terraform output -raw (\w+)", jenkinsfile):
        assert f'output "{name}"' in outputs, name
    # The smoke test loops over batch and stream (${pipeline}_pipeline_arn), then runs gold.
    assert "for pipeline in batch stream" in jenkinsfile and "${pipeline}_pipeline_arn" in jenkinsfile
    for name in ("batch_pipeline_arn", "stream_pipeline_arn", "gold_pipeline_arn"):
        assert f'output "{name}"' in outputs, name
    assert "terraform output -raw gold_pipeline_arn" in jenkinsfile
    assert jenkinsfile.count("{") == jenkinsfile.count("}")
    assert "pm-notification-email" in (ROOT / "README.md").read_text()


def test_aws_config_is_prepared_before_any_terraform_or_aws_stage():
    """HOME is moved into the workspace, so the AWS config copy must exist before terraform runs."""
    import re
    jenkinsfile = (ROOT / "Jenkinsfile").read_text()
    stages = re.findall(r"stage\('([^']+)'\)", jenkinsfile)
    prepare = stages.index("Prepare AWS config")
    for name in ("Terraform checks", "AWS login check", "Terraform plan", "Terraform apply", "Smoke test"):
        assert prepare < stages.index(name), f"'Prepare AWS config' must come before '{name}'"
