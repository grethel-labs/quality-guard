"""Trivy's configuration checks: what counts, what is never read from the repository, and
that a file Trivy could not read is never a clean result."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quality_guard.adapters.base import AdapterError, RunUnit
from quality_guard.adapters.trivy import Trivy
from quality_guard.execute import ProcessResult
from quality_guard.suppressions import find_suppressions


def unit(tmp_path: Path, *files: str, part: str = "") -> RunUnit:
    root, config = tmp_path / "repo", tmp_path / "config"
    config.mkdir()
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("FROM scratch\n")
    return RunUnit(root, part, files, {"trivy": {}}, config, tmp_path, tmp_path / "out")


def said(*found: tuple[str, str, str, int | None], stderr: str = "") -> ProcessResult:
    results = [
        {
            "Target": target,
            "Misconfigurations": [
                {
                    "ID": rule,
                    "Severity": severity,
                    "Title": "title of " + rule,
                    "Message": "quotes the file",
                    "CauseMetadata": {"StartLine": line} if line else {},
                }
            ],
        }
        for target, rule, severity, line in found
    ]
    return ProcessResult(0, json.dumps({"Results": results}), stderr)


def test_high_and_critical_fail_the_gate_and_the_rest_warns(tmp_path: Path) -> None:
    one = unit(tmp_path, "app/Dockerfile", part="app/")
    Trivy().render(one)
    report = said(
        ("Dockerfile", "DS-0002", "HIGH", None),
        ("Dockerfile", "DS-0031", "CRITICAL", 3),
        ("Dockerfile", "DS-0026", "LOW", None),
    )
    found = Trivy().parse(report, one)
    assert [(f.rule, f.path, f.line, f.level) for f in found] == [
        ("DS-0002", "app/Dockerfile", 0, "error"),
        ("DS-0031", "app/Dockerfile", 3, "error"),
        ("DS-0026", "app/Dockerfile", 0, "warning"),
    ]
    assert found[0].message == "title of DS-0002"


def test_the_repository_cannot_configure_the_scan(tmp_path: Path) -> None:
    one = unit(tmp_path, "Dockerfile", "trivy.yaml", ".trivyignore", "a/.trivyignore.yaml")
    Trivy().render(one)
    argv = Trivy().argv(one)
    copied = Trivy().cwd(one)
    assert [p.name for p in sorted(copied.rglob("*")) if p.is_file()] == ["Dockerfile"]
    for option in ("--config", "--ignorefile"):
        assert Path(argv[argv.index(option) + 1]).parent == one.config_dir
    assert {"--skip-check-update", "--skip-version-check"} <= set(argv)


@pytest.mark.parametrize(
    "result",
    [
        said(stderr='x\tERROR\t[dockerfile scanner] Failed to parse file\tfile_path="Dockerfile"'),
        ProcessResult(1, "", "boom"),
        ProcessResult(0, "", ""),
        ProcessResult(0, "[]", ""),
    ],
)
def test_a_scan_that_did_not_read_everything_is_an_error(
    tmp_path: Path, result: ProcessResult
) -> None:
    one = unit(tmp_path, "Dockerfile")
    Trivy().render(one)
    with pytest.raises(AdapterError):
        Trivy().parse(result, one)


@pytest.mark.parametrize("comment", ["# trivy:ignore:DS-0002", "#tfsec:ignore:aws-s3"])
def test_switching_a_check_off_in_a_file_is_a_finding(comment: str) -> None:
    found = find_suppressions("Dockerfile", comment + "\n", "dockerfile", ())
    assert [f.message for f in found] == ["switches off a trivy check; fix the cause instead"]


def test_the_fallback_to_the_embedded_checks_is_what_is_wanted(tmp_path: Path) -> None:
    fallback = 'x\tERROR\t[misconfig] Falling back to embedded checks\terr="no cache"'

    assert Trivy().parse(said(stderr=fallback), unit(tmp_path, "Dockerfile")) == []


@pytest.mark.parametrize(
    ("target", "path"),
    [
        ("charts/web-0.1.0.tgz:templates/d.yaml", "app/charts/web-0.1.0.tgz"),
        ("tf", "app/tf/main.tf"),
        (".", "app/Dockerfile"),
        ("some-chart-name", "app/Dockerfile"),
        ("../elsewhere", "app/Dockerfile"),
    ],
)
def test_a_finding_is_never_dropped_when_its_target_is_no_file(
    tmp_path: Path, target: str, path: str
) -> None:
    names = (".trivyignore", "Dockerfile", "charts/web-0.1.0.tgz", "tf/main.tf")
    one = unit(tmp_path, *(f"app/{name}" for name in names), part="app/")

    [found] = Trivy().parse(said((target, "KSV-0017", "HIGH", 7)), one)

    assert (found.path, found.line, found.level) == (path, 0, "error")
    assert target in found.message


def test_a_finding_goes_to_the_file_that_its_cause_names(tmp_path: Path) -> None:
    one = unit(tmp_path, "Dockerfile", "modules/open/main.tf")
    cause = {"Occurrences": [{"Filename": "modules/open/main.tf", "Location": {"StartLine": 9}}]}
    entry = {"ID": "AWS-0107", "Severity": "HIGH", "Title": "open", "CauseMetadata": cause}
    report = {"Results": [{"Target": "module.open", "Misconfigurations": [entry]}]}

    [found] = Trivy().parse(ProcessResult(0, json.dumps(report), ""), one)

    assert (found.path, found.line) == ("modules/open/main.tf", 9)


def test_a_chart_that_trivy_skips_means_the_scan_did_not_work(tmp_path: Path) -> None:
    skipped = 'x\tWARN\t[helm scanner] Skipping chart\tfile_path="."\terr="set it"'

    with pytest.raises(AdapterError, match="Skipping chart"):
        Trivy().parse(said(stderr=skipped), unit(tmp_path, "Chart.yaml"))
