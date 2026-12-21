import json
from functools import partial
from uuid import uuid4

import httpx2

from backend import cli


def test_cli_timeout_returns_operational_error(monkeypatch, capsys) -> None:
    run_id = str(uuid4())
    monkeypatch.setenv("EVALFORGE_TOKEN", "synthetic-key")
    ticks = iter([0.0, 0.1, 0.2, 1.5])
    monkeypatch.setattr(cli, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    def send(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == f"/api/v1/runs/{run_id}/gate"
        return httpx2.Response(
            200, json={"run_id": run_id, "status": "queued", "verdict": "pending"}
        )

    monkeypatch.setattr(
        httpx2, "Client", partial(httpx2.Client, transport=httpx2.MockTransport(send))
    )
    assert cli.main(["--timeout", "1", "wait", "--run-id", run_id]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "outcome": "operational_error",
        "run_id": run_id,
        "reason": "Timed out waiting for the release gate.",
    }


def test_cli_uses_a_secret_without_disclosing_api_error_content(monkeypatch, capsys) -> None:
    token = "synthetic-confidential-token"
    monkeypatch.setenv("EVALFORGE_TOKEN", token)

    def send(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {token}"
        return httpx2.Response(403, json={"error": {"message": token}})

    monkeypatch.setattr(
        httpx2, "Client", partial(httpx2.Client, transport=httpx2.MockTransport(send))
    )
    assert cli.main(["wait", "--run-id", str(uuid4())]) == 2
    captured = capsys.readouterr()
    assert token not in captured.out + captured.err
    assert json.loads(captured.out)["reason"] == "The EvalForge API returned HTTP 403."
