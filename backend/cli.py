"""Submit or monitor an EvalForge release evaluation from a CI job."""

import argparse
import json
import math
import os
import sys
from enum import IntEnum
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from pydantic import BaseModel, ValidationError

from backend.app.evaluations.schemas import TERMINAL_RUNS, RunCreate
from backend.app.reporting.schemas import GateStatus


class ExitCode(IntEnum):
    PASSED = 0
    BLOCKED = 1
    OPERATIONAL_ERROR = 2


class GateError(Exception):
    pass


class SubmittedRun(BaseModel):
    id: UUID


def positive_seconds(raw: str) -> float:
    try:
        result = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("Enter a positive number of seconds.") from None
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("Enter a positive number of seconds.")
    return result


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument(
        "--api-url", default=os.getenv("EVALFORGE_API_URL", "http://127.0.0.1:8000")
    )
    command.add_argument(
        "--timeout", type=positive_seconds, default=300.0, help="Total seconds to wait"
    )
    command.add_argument("--poll-interval", type=positive_seconds, default=1.0)
    actions = command.add_subparsers(dest="action", required=True)
    start = actions.add_parser(
        "run", help="Submit an evaluation specification and wait for its gate"
    )
    start.add_argument("--project-id", type=UUID, required=True)
    start.add_argument(
        "--spec", type=Path, required=True, help="Path to a run submission JSON file"
    )
    wait = actions.add_parser("wait", help="Wait for the gate of an existing run")
    wait.add_argument("--run-id", type=UUID, required=True)
    return command


def api_base(value: str) -> str:
    try:
        url = urlsplit(value)
        url.port
    except ValueError:
        raise GateError("The API URL is invalid.") from None
    local = url.hostname in {"127.0.0.1", "localhost", "::1"}
    if not url.hostname or not (url.scheme == "https" or (local and url.scheme == "http")):
        raise GateError("Use an HTTPS API URL or a local loopback HTTP URL.")
    if url.username is not None or url.password is not None or url.query or url.fragment:
        raise GateError("The API URL must exclude credentials, queries, and fragments.")
    return value.rstrip("/") + "/api/v1"


def load_spec(path: Path) -> dict[str, Any]:
    try:
        return RunCreate.model_validate_json(path.read_bytes()).model_dump(mode="json")
    except OSError, ValidationError:
        raise GateError("The evaluation specification could not be read or was invalid.") from None


def remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise GateError("Timed out waiting for the release gate.")
    return seconds


def api_call(
    client: httpx2.Client,
    method: str,
    path: str,
    deadline: float,
    *,
    body: dict[str, Any] | None = None,
) -> httpx2.Response:
    try:
        response = client.request(method, path, json=body, timeout=min(remaining(deadline), 10.0))
    except httpx2.RequestError:
        raise GateError("The EvalForge API could not be reached in time.") from None
    if response.status_code != (202 if method == "POST" else 200):
        raise GateError(f"The EvalForge API returned HTTP {response.status_code}.")
    return response


def wait_for_gate(
    client: httpx2.Client, run_id: UUID, deadline: float, interval: float
) -> GateStatus:
    while True:
        response = api_call(client, "GET", f"/runs/{run_id}/gate", deadline)
        gate = GateStatus.model_validate_json(response.content)
        if gate.run_id != run_id:
            raise GateError("The API returned a gate for a different run.")
        if gate.status in TERMINAL_RUNS:
            return gate
        sleep(min(interval, remaining(deadline)))


def run_command(options: argparse.Namespace) -> ExitCode:
    run_id: UUID | None = getattr(options, "run_id", None)
    try:
        token = os.environ.get("EVALFORGE_TOKEN", "").strip()
        if not token:
            raise GateError("Set EVALFORGE_TOKEN to the organization's bearer token.")
        deadline = monotonic() + options.timeout
        with httpx2.Client(
            base_url=api_base(options.api_url),
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
        ) as client:
            if options.action == "run":
                response = api_call(
                    client,
                    "POST",
                    f"/projects/{options.project_id}/runs",
                    deadline,
                    body=load_spec(options.spec),
                )
                run_id = SubmittedRun.model_validate_json(response.content).id
                print(f"Queued evaluation {run_id}.", file=sys.stderr)
            assert run_id is not None
            gate = wait_for_gate(client, run_id, deadline, options.poll_interval)
    except (GateError, ValidationError, httpx2.InvalidURL) as error:
        reason = (
            str(error) if isinstance(error, GateError) else "The API returned an invalid response."
        )
        print(
            json.dumps(
                {
                    "outcome": "operational_error",
                    "run_id": str(run_id) if run_id else None,
                    "reason": reason,
                }
            )
        )
        return ExitCode.OPERATIONAL_ERROR

    if gate.status != "completed" or gate.verdict == "pending":
        outcome, code = "operational_error", ExitCode.OPERATIONAL_ERROR
    elif gate.verdict == "blocked":
        outcome, code = "blocked", ExitCode.BLOCKED
    else:
        outcome, code = "passed", ExitCode.PASSED
    print(json.dumps({"outcome": outcome, **gate.model_dump(mode="json")}))
    return code


def main(argv: list[str] | None = None) -> int:
    return run_command(parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
