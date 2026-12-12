"""What controller and runner say to each other.

A runner's answers are checked against these shapes before the controller uses them.
Shape from repo-guard 568ca0f (wire.py); the messages are quality-guard's own.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quality_guard.findings import Finding, Level


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GitCredential(_Wire):
    username: str
    token: str


class RepositoryRef(_Wire):
    kind: str
    base_url: str
    full_name: str
    clone_url: str
    default_branch: str
    ca_pem: str = ""


class RulesRef(_Wire):
    clone_url: str
    sha: str
    credential: GitCredential
    ca_pem: str = ""


class Order(_Wire):
    """One run as a runner gets it: what to scan, with which rules, and the credentials."""

    run_id: int
    repository: RepositoryRef
    credential: GitCredential
    rules: RulesRef
    mode: Literal["check", "full"]
    sha: str
    base: str  # the branch a check compares with; "" for a full run
    fetch_ref: str  # the ref that carries the commit; "" to fetch the commit itself
    titles: list[str] = []  # the pull request's title; the runner adds the commit subjects
    overrides_from: Literal["head", "base"] = "head"
    prepare: bool = True


class FindingWire(_Wire):
    tool: str
    rule: str
    path: str
    line: int
    message: str
    level: Level = "error"
    end_line: int | None = None
    fixable: bool = False
    fingerprint: str = ""

    @classmethod
    def of(cls, finding: Finding) -> FindingWire:
        return cls(**finding.__dict__)

    def to_finding(self) -> Finding:
        return Finding(**self.model_dump())


class Reason(_Wire):
    path: str
    reason: str


class RunResult(_Wire):
    sha: str  # the commit the runner scanned
    base_sha: str = ""  # where the check's changes start
    changed: list[str] | None = None  # None in a full run
    findings: list[FindingWire] = []
    trial_findings: list[FindingWire] = []
    tools: dict[str, str] = {}
    notes: list[str] = []
    overrides: list[Reason] = []
    excluded: list[Reason] = []
    gate: str = ""  # the gate the rules set; "" when they set none
    seconds: float = 0.0


class Completion(_Wire):
    ok: bool
    error: str = ""
    result: RunResult | None = None


class LogLines(_Wire):
    text: str


class Hello(_Wire):
    version: str = ""


AUTHORITY_LABEL = b"quality-guard authority v1\n"


def authority_proof(token: str, ca_pem: str) -> str:
    """Says that whoever holds ``token`` hands out ``ca_pem``: the controller to the
    runner beside it (``--local-runner``, ``--ca-from-server``)."""
    message = AUTHORITY_LABEL + ca_pem.encode("ascii")
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()
