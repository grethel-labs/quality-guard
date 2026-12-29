"""trivy: configuration checks of committed infrastructure files (images, Terraform,
Kubernetes and the like), with the checks built into the pinned binary. Secrets are
kingfisher's job."""

from __future__ import annotations

import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, read_json
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

# Files trivy would take settings or ignores from.
_SETTINGS = re.compile(r"trivy\.ya?ml|\.trivyignore(\.ya?ml)?")
# An error, or a chart Trivy left out with only a warning: something was not read.
_ERROR = re.compile(
    r"\t(?:ERROR\t|WARN\t(?=\[[^\]]*\] Skipping))"
    r"(?P<what>\[[^\]]*\][^\t]*)(?:.*?file_path=\"(?P<file>[^\"]*)\")?"
)


# Logged as an error, but exactly what is asked for here: nothing is downloaded.
_OFFLINE = "Falling back to embedded checks"


class Trivy(BaseAdapter):
    keys: frozenset[str] | None = frozenset()
    name = "trivy"
    scope: Scope = "part"
    timeout: float = 600

    def version_from(self, output: str) -> str:
        return output.strip().split("\n", 1)[0].removeprefix("Version:").strip()[:100]

    def cwd(self, unit: RunUnit) -> Path:
        """A copy of the part's files without any that would configure the scan."""
        return unit.config_dir / "project"

    def render(self, unit: RunUnit) -> None:
        project = self.cwd(unit)
        project.mkdir()
        for name in unit.files:
            if _SETTINGS.fullmatch(PurePosixPath(name).name):
                continue
            target = project / name.removeprefix(unit.part_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(unit.root / name, target)
        (unit.config_dir / "trivy.yaml").write_text("", encoding="utf-8")
        (unit.config_dir / "trivyignore").write_text("", encoding="utf-8")

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "trivy",
            "config",
            "--config",
            str(unit.config_dir / "trivy.yaml"),
            "--ignorefile",
            str(unit.config_dir / "trivyignore"),
            "--cache-dir",
            str(unit.output_dir / "trivy"),
            "--skip-check-update",
            "--skip-version-check",
            "--format",
            "json",
            ".",
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0,))
        # A file trivy could not read leaves exit code 0 and only a line in its log.
        # Only the check's name and the file are repeated, nothing quoted from the file.
        lines = (line for line in result.stderr.splitlines() if _OFFLINE not in line)
        if errors := [m for m in map(_ERROR.search, lines) if m]:
            what = sorted({f"{m['what'].strip()} {m['file'] or ''}".strip() for m in errors})
            raise AdapterError(f"not everything was read: {'; '.join(what)[:500]}")
        report = read_json(result.stdout)
        if not isinstance(report, dict):
            raise AdapterError("trivy printed no report")
        findings = []
        for part in report.get("Results") or []:
            target = str(part.get("Target", ""))
            for entry in part.get("Misconfigurations") or []:
                path, line, known = _place(unit, target, entry.get("CauseMetadata") or {})
                title = entry["Title"] if known else f"{entry['Title']} (reported for {target})"
                grave = entry["Severity"] in ("HIGH", "CRITICAL")
                findings.append(
                    Finding(
                        tool=self.name,
                        rule=entry["ID"],
                        path=path,
                        line=line,
                        message=title,
                        level="error" if grave else "warning",
                    )
                )
        return findings


def _place(unit: RunUnit, target: str, cause: dict[str, Any]) -> tuple[str, int, bool]:
    """The file and line of a finding, and whether Trivy's target itself is that file.

    A target can be a module, a chart or an entry of a packaged chart. Such a finding
    goes to the closest file that was checked; none is ever dropped.
    """
    # Entry of a packaged chart: "web-0.1.0.tgz:templates/x.yaml".
    if (path := _checked(unit, target)) is not None:
        return path, cause.get("StartLine") or 0, True
    if (path := _checked(unit, target.split(":", 1)[0])) is not None:
        return path, 0, False
    for found in cause.get("Occurrences") or []:
        if (path := _checked(unit, str(found.get("Filename", "")))) is not None:
            return path, (found.get("Location") or {}).get("StartLine") or 0, False
    files = sorted(name for name in unit.files if not _SETTINGS.fullmatch(PurePosixPath(name).name))
    folder = f"{unit.part_path}{target}/"
    below = [name for name in files if name.startswith(folder)]
    return (below or files or sorted(unit.files))[0], 0, False


def _checked(unit: RunUnit, name: str) -> str | None:
    path = unit.part_path + name
    return path if path in unit.files else None
