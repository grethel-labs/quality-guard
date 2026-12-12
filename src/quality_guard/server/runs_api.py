"""The interface for pipelines: start a run, follow it, fetch its SARIF.

A pipeline token names the repositories and modes it may use. Runs of other
repositories do not exist for it: the answer is 404, as for a run that is not there.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from quality_guard.platforms.base import PlatformError
from quality_guard.sarif import to_sarif
from quality_guard.server.auth import CallingPipeline, controller_of
from quality_guard.server.runs import RunError, Runs, StoredResult
from quality_guard.server.store import PipelineToken, Repository, Run, RunState

router = APIRouter(prefix="/api/v1/runs", tags=["runs"])

_NOT_FOUND = "no such run"


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo: str = Field(description="the repository's full name, such as acme/app")
    mode: Literal["check", "full"] = "check"
    sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    ref: str | None = Field(default=None, min_length=1, max_length=250)
    base: str = Field(default="", max_length=250, description="check: the branch to compare with")
    branch: str = Field(
        default="",
        max_length=250,
        description="full: the branch whose baseline it makes; default: the default branch",
    )
    ai: bool = True

    @model_validator(mode="after")
    def _one_commit(self) -> RunRequest:
        if (self.sha is None) == (self.ref is None):
            raise ValueError("name the commit by exactly one of sha and ref")
        return self


class RunView(BaseModel):
    id: int
    repo: str
    mode: str
    sha: str
    base: str
    branch: str
    state: str
    conclusion: str
    summary: str
    error: str
    findings: dict[str, int]
    notes: list[str]


def _allowed(token: PipelineToken, repository: Repository | None) -> Repository:
    if repository is None or repository.id not in token.repositories:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such repository")
    return repository


def _repository(request: Request, token: PipelineToken, name: str) -> Repository:
    found = [
        r for r in controller_of(request).store.repositories(name) if r.id in token.repositories
    ]
    if len(found) != 1:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such repository")
    return found[0]


def _stored(run: Run) -> StoredResult | None:
    return None if run.result is None else StoredResult.model_validate(run.result)


def _view(repository: Repository, run: Run) -> RunView:
    stored = _stored(run)
    return RunView(
        id=run.id,
        repo=repository.full_name,
        mode=run.mode,
        sha=run.sha,
        base=run.base,
        branch=run.branch,
        state=run.state.value,
        conclusion=run.conclusion,
        summary=run.summary,
        error=run.error,
        findings={
            "total": len(stored.result.findings) if stored else 0,
            "failing": len(stored.failing) if stored else 0,
        },
        notes=stored.result.notes if stored else [],
    )


def _run(request: Request, token: PipelineToken, run_id: int) -> tuple[Repository, Run]:
    store = controller_of(request).store
    run = store.run(run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND)
    try:
        repository = _allowed(token, store.repository(run.repository_id))
    except HTTPException as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _NOT_FOUND) from error
    return repository, run


@router.post("", status_code=status.HTTP_201_CREATED, responses={200: {"model": RunView}})
async def start_run(
    request: Request, response: Response, body: RunRequest, token: CallingPipeline
) -> RunView:
    """Starts a run, or answers 200 with the open run that checks the same commit."""
    repository = _repository(request, token, body.repo)
    if body.mode not in token.modes:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"this token may not start {body.mode} runs")
    if not repository.enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "the repository is switched off")
    if (
        body.mode == "full"
        and not body.branch
        and body.ref not in (None, repository.default_branch)
    ):
        # A tag or a commit is no branch: its result would become a baseline under its name.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "a full run of a ref other than the default branch needs `branch`",
        )
    controller = controller_of(request)
    runs: Runs = request.app.state.runs
    sha = body.sha
    if sha is None:
        assert body.ref is not None
        platform = controller.platform(repository)
        try:
            sha = await platform.resolve(body.ref)
        except PlatformError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        finally:
            await platform.aclose()
    branch = body.branch or (repository.default_branch if body.mode == "full" else "")
    before = {r.id for r in controller.store.open_runs(repository.id)}
    try:
        run = await runs.request(
            repository, body.mode, sha, base=body.base, branch=branch, ai=body.ai
        )
    except PlatformError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
    except RunError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    if run.id in before:
        response.status_code = status.HTTP_200_OK
    return _view(repository, run)


@router.get("/{run_id}")
async def show_run(request: Request, run_id: int, token: CallingPipeline) -> RunView:
    repository, run = _run(request, token, run_id)
    return _view(repository, run)


@router.get("/{run_id}/sarif")
async def run_sarif(request: Request, run_id: int, token: CallingPipeline) -> dict[str, Any]:
    """SARIF 2.1.0 of every finding of a finished run."""
    _, run = _run(request, token, run_id)
    stored = _stored(run)
    if run.state is not RunState.DONE or stored is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"the run is {run.state.value}")
    findings = [f.to_finding() for f in stored.result.findings]
    return to_sarif(findings, stored.result.tools)
