"""Reading and writing SARIF 2.1.0."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote, urlsplit

from quality_guard.findings import Finding, Level

SCHEMA_URI = (
    "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json"
)
FINGERPRINT_KEY = "qualityGuard/v1"


def to_sarif(findings: Sequence[Finding], tools: Mapping[str, str]) -> dict[str, Any]:
    """One run per tool; tools without findings are listed too, with their version."""
    by_tool: dict[str, list[Finding]] = {name: [] for name in tools}
    for finding in findings:
        by_tool.setdefault(finding.tool, []).append(finding)
    runs = []
    for name in sorted(by_tool):
        driver: dict[str, Any] = {"name": name}
        if name in tools:
            driver["version"] = tools[name]
        runs.append({"tool": {"driver": driver}, "results": [_result(f) for f in by_tool[name]]})
    return {"$schema": SCHEMA_URI, "version": "2.1.0", "runs": runs}


def _result(finding: Finding) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ruleId": finding.rule,
        "level": finding.level,
        "message": {"text": finding.message},
    }
    if finding.path:
        physical: dict[str, Any] = {"artifactLocation": {"uri": quote(finding.path)}}
        if finding.line > 0:
            region = {"startLine": finding.line}
            if finding.end_line:
                region["endLine"] = finding.end_line
            physical["region"] = region
        result["locations"] = [{"physicalLocation": physical}]
    if finding.fingerprint:
        result["partialFingerprints"] = {FINGERPRINT_KEY: finding.fingerprint}
    return result


def parse_sarif(document: Mapping[str, Any], tool: str, root: Path) -> list[Finding]:
    """Findings of a SARIF document, with paths relative to ``root``.

    Results that point outside ``root`` and results suppressed in the source are left
    out; suppressions are reported by a check of their own.
    """
    findings = []
    for run in document.get("runs", []):
        rules = {r.get("id"): r for r in run.get("tool", {}).get("driver", {}).get("rules", [])}
        bases = run.get("originalUriBaseIds", {})
        for result in run.get("results", []):
            if result.get("suppressions"):
                continue
            rule_id = str(result.get("ruleId") or result.get("rule", {}).get("id") or "unknown")
            path, line, end_line = "", 0, None
            locations = result.get("locations") or []
            if locations:
                physical = locations[0].get("physicalLocation", {})
                artifact = physical.get("artifactLocation", {})
                relative = _relative(artifact, bases, root)
                if relative is None:
                    continue
                path = relative
                region = physical.get("region", {})
                line = int(region.get("startLine", 0))
                end_line = region.get("endLine")
            findings.append(
                Finding(
                    tool=tool,
                    rule=rule_id,
                    path=path,
                    line=line,
                    message=str(result.get("message", {}).get("text", "")),
                    level=_level(result, rules.get(rule_id, {})),
                    end_line=end_line,
                    fixable=bool(result.get("fixes")),
                    fingerprint=result.get("partialFingerprints", {}).get(FINGERPRINT_KEY, ""),
                )
            )
    return findings


def _level(result: Mapping[str, Any], rule: Mapping[str, Any]) -> Level:
    level = result.get("level") or rule.get("defaultConfiguration", {}).get("level") or "warning"
    return cast(Level, level) if level in ("error", "warning") else "note"


def _relative(artifact: Mapping[str, Any], bases: Mapping[str, Any], root: Path) -> str | None:
    uri = str(artifact.get("uri", ""))
    base = bases.get(artifact.get("uriBaseId", ""), {}).get("uri", "")
    if base and not urlsplit(uri).scheme and not uri.startswith("/"):
        uri = f"{base.rstrip('/')}/{uri}"
    parts = urlsplit(uri)
    if parts.scheme not in ("", "file"):
        return None
    raw = unquote(parts.path if parts.scheme else uri)
    root = root.resolve()
    target = (root / raw).resolve()
    if not raw or not target.is_relative_to(root) or target == root:
        return None
    return target.relative_to(root).as_posix()
