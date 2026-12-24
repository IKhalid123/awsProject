"""Static wiring checks for the Terraform code.

`terraform validate` is the real test and runs in Jenkins, but it needs the AWS provider downloaded.
These checks run anywhere and catch the commonest mistakes before that: a module argument that does
not exist, a required one that is missing, a reference to an output that is not declared.
"""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"
META_ARGUMENTS = {"source", "count", "for_each", "depends_on", "providers", "version"}


def strip_comments(text):
    return re.sub(r"(?m)^\s*#.*$", "", text)


def root_tf():
    return {p.name: strip_comments(p.read_text()) for p in ROOT.glob("*.tf")}


def module_blocks():
    """name -> (source directory, set of arguments set at the top level of the block)"""
    text = root_tf()["main.tf"]
    out = {}
    for match in re.finditer(r'(?ms)^module "(\w+)" \{\n(.*?)^\}\n', text):
        body = match.group(2)
        source = re.search(r'source\s*=\s*"\./modules/([\w-]+)"', body).group(1)
        args = set(re.findall(r"(?m)^  (\w+)\s*=", body))
        out[match.group(1)] = (source, args)
    return out


def declared_variables(path):
    """name -> has_default"""
    text = strip_comments(path.read_text())
    out = {}
    for match in re.finditer(r'variable "(\w+)" \{(.*?)(?=^variable |\Z)', text, re.S | re.M):
        out[match.group(1)] = bool(re.search(r"(?m)^\s*default\s*=", match.group(2)))
    return out


def declared_outputs(module_dir):
    text = strip_comments("".join(p.read_text() for p in (MODULES / module_dir).glob("outputs.tf")))
    return set(re.findall(r'output "(\w+)"', text))


def test_every_module_call_uses_a_real_module_and_its_arguments():
    blocks = module_blocks()
    assert len(blocks) >= 18
    for name, (source, args) in blocks.items():
        variables = declared_variables(MODULES / source / "variables.tf")
        unknown = args - set(variables) - META_ARGUMENTS
        assert not unknown, f"module.{name} sets arguments that {source} does not declare: {sorted(unknown)}"
        missing = {v for v, has_default in variables.items() if not has_default} - args
        assert not missing, f"module.{name} does not set required arguments of {source}: {sorted(missing)}"


def test_every_module_output_that_is_referenced_exists():
    blocks = module_blocks()
    text = "".join(root_tf().values())
    for name, attr in re.findall(r"module\.(\w+)(?:\[\d+\])?\.(\w+)", text):
        assert name in blocks, f"module.{name} is not declared"
        assert attr in declared_outputs(blocks[name][0]), f"module.{name}.{attr}: {blocks[name][0]} has no such output"


def test_every_root_variable_and_local_that_is_used_is_declared():
    files = root_tf()
    declared_vars = set(declared_variables(ROOT / "variables.tf"))
    declared_locals = set()
    for text in files.values():
        for block in re.findall(r"(?ms)^locals \{\n(.*?)^\}\n", text):
            declared_locals |= set(re.findall(r"(?m)^  (\w+)\s*=", block))
    everything = "".join(files.values())
    assert set(re.findall(r"\bvar\.(\w+)", everything)) <= declared_vars
    assert set(re.findall(r"\blocal\.(\w+)", everything)) <= declared_locals


def test_every_module_directory_is_used_by_the_root_module():
    used = {source for source, _ in module_blocks().values()}
    on_disk = {p.name for p in MODULES.iterdir() if p.is_dir()}
    assert on_disk <= used | {"glue-job"}, f"unused modules: {sorted(on_disk - used)}"


def test_the_pipelines_are_split_each_with_its_own_job_crawler_and_state_machine():
    blocks = module_blocks()
    for name in ("stream_to_silver_job", "batch_to_silver_job", "silver_to_gold_job",
                 "stream_pipeline", "batch_pipeline", "gold_pipeline", "stream_schedule", "batch_schedule"):
        assert name in blocks, name
    text = root_tf()["main.tf"]
    assert "module.glue_catalog.silver_stream_crawler_name" in text
    assert "module.glue_catalog.silver_batch_crawler_name" in text


def test_the_gold_state_machine_arn_is_built_from_its_name_so_iam_has_no_cycle():
    text = root_tf()["main.tf"]
    assert 'gold_pipeline_name     = "${var.project_name}-gold-pipeline"' in text
    assert "name            = local.gold_pipeline_name" in text
    assert re.search(r"gold_state_machine_arn = local\.gold_state_machine_arn", text)


# ── The two Lambda functions ──
@pytest.mark.parametrize("module,file", [("source-api", "maintenance_api"), ("api-extractor", "api_extractor")])
def test_lambda_handler_exists_in_the_packaged_file(module, file):
    tf = (MODULES / module / "main.tf").read_text()
    assert f'handler          = "{file}.handler"' in tf
    assert f'filename = "{file}.py"' in tf
    tree = ast.parse((MODULES / module / "src" / f"{file}.py").read_text())
    assert "handler" in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}


def test_the_api_data_files_are_packaged_with_the_api():
    tf = (MODULES / "source-api" / "main.tf").read_text()
    for name in ("machines.json", "work_orders.json"):
        assert f'filename = "{name}"' in tf
        assert (MODULES / "source-api" / "data" / name).exists()


def test_every_api_route_requires_an_iam_signature():
    tf = (MODULES / "source-api" / "main.tf").read_text()
    assert 'authorization_type = "AWS_IAM"' in tf
    assert '"GET /machines"' in tf and '"GET /work-orders"' in tf
    assert 'Principal' not in tf.replace('Principal = { Service = "lambda.amazonaws.com" }', "")


def test_the_extractor_can_only_write_the_api_part_of_bronze():
    tf = (MODULES / "api-extractor" / "main.tf").read_text()
    puts = re.findall(r'Action\s*=\s*"s3:(\w+)"\s*\n\s*Resource\s*=\s*"([^"]+)"', tf)
    assert puts == [("PutObject", "${var.bucket_arn}/bronze/api/*")]
    assert '"${var.api_execution_arn}/*/GET/*"' in tf          # may only call GET endpoints


# ── Bronze uploads, Redshift ──
def test_only_the_csv_extraction_files_are_uploaded_by_terraform_and_they_exist():
    text = root_tf()["data.tf"]
    files = re.findall(r'"bronze/[^"]+"\s*=\s*"([^"]+\.csv)"', text)
    assert sorted(files) == ["alert_thresholds.csv", "readings_batch.csv"]
    for f in files:
        assert (ROOT / "data" / "sample" / f).exists()


def test_redshift_is_off_by_default_and_gated_with_count():
    assert declared_variables(ROOT / "variables.tf")["enable_redshift"] is True       # has a default
    assert re.search(r'variable "enable_redshift".*?default\s*=\s*false', (ROOT / "variables.tf").read_text(), re.S)
    assert "count  = var.enable_redshift ? 1 : 0" in root_tf()["main.tf"]
    auto = (ROOT / "deployment.auto.tfvars").read_text()
    assert re.search(r"(?m)^enable_redshift\s*=\s*false", auto)


def test_the_redshift_loader_is_idempotent_and_read_only_on_the_lake():
    main = root_tf()["main.tf"]
    assert 'DROP TABLE IF EXISTS gold.${t}' in main and 'CREATE SCHEMA IF NOT EXISTS gold' in main
    policy = (MODULES / "redshift" / "main.tf").read_text()
    assert '"s3:GetObject"' in policy and "s3:PutObject" not in policy
    assert "manage_admin_password = true" in policy         # no password in code or state files we manage
    assert "publicly_accessible = false" in policy
    assert not re.search(r"ingress", policy)               # the security group has no inbound rules


def test_schedules_are_disabled_by_default():
    text = (ROOT / "variables.tf").read_text()
    for var in ("stream_schedule_enabled", "batch_schedule_enabled"):
        assert re.search(r'variable "%s".*?default\s*=\s*false' % var, text, re.S), var


def test_archive_provider_is_declared_for_the_lambda_zips():
    assert 'source  = "hashicorp/archive"' in (ROOT / "provider.tf").read_text()
