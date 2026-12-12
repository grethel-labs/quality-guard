"""What runners may call: take a run, send its log, hand in the result.

Shape from repo-guard 568ca0f (server/runner_api.py).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from quality_guard.platforms.base import PlatformError
from quality_guard.server.auth import CallingRunner, controller_of
from quality_guard.server.runs import RunError, Runs
from quality_guard.server.store import Run, RunnerRow, RunState
from quality_guard.wire import Completion, Hello, LogLines, Order

log = logging.getLogger(__name__)
router = APIRouter(prefix="/runner/v1", tags=["runner"])

MAX_LOG_CHARS = 200_000


def _held(request: Request, runner: RunnerRow, run_id: int) -> Run:
    run = controller_of(request).store.run(run_id)
    if run is None or run.runner_id != runner.id or run.state is not RunState.RUNNING:
        raise HTTPException(status.HTTP_409_CONFLICT, "this runner does not hold that run")
    return run


@router.post("/claim", response_model=None)
async def claim(request: Request, hello: Hello, runner: CallingRunner) -> Order | Response:
    """Hands out the oldest queued run, or answers 204 when there is none."""
    store = controller_of(request).store
    runs: Runs = request.app.state.runs
    store.runner_seen(runner.id, hello.version[:40])
    run = store.claim(runner.id)
    if run is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    try:
        return await runs.order(run)
    except (PlatformError, RunError) as error:
        log.warning("run %s could not be handed out: %s", run.id, error)
        await runs.complete(run.id, Completion(ok=False, error=f"not handed out: {error}"))
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as error:
        # The run is already this runner's: without an answer it would hang until the
        # sweep. Details stay in the controller's log; they may name secrets.
        log.exception("run %s could not be handed out", run.id)
        why = f"not handed out: {type(error).__name__}; see the controller's log"
        await runs.complete(run.id, Completion(ok=False, error=why))
        return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/runs/{run_id}/log", status_code=status.HTTP_204_NO_CONTENT)
async def add_log(request: Request, run_id: int, lines: LogLines, runner: CallingRunner) -> None:
    run = _held(request, runner, run_id)
    controller_of(request).store.append_log(run.id, lines.text[:MAX_LOG_CHARS])


@router.post("/runs/{run_id}/complete", status_code=status.HTTP_204_NO_CONTENT)
async def complete(
    request: Request, run_id: int, completion: Completion, runner: CallingRunner
) -> None:
    run = _held(request, runner, run_id)
    runs: Runs = request.app.state.runs
    await runs.complete(run.id, completion)
