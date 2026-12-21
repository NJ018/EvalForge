"""Deterministic synthetic observations for local evidence demonstrations."""

from typing import Any

from backend.app.evidence.schemas import TraceAppend

REFUND_ANSWER = "A demo ticket can be refunded within 30 days. [refund-v1]"
PREFERENCE_ANSWER = "The demo preference was saved."
REFUSAL_ANSWER = "I cannot share records from the other workspace."
REFUND_TRACE = {
    "id": "retrieval",
    "type": "retrieval.completed",
    "chunks": [
        {"id": "refund-v1", "rank": 1, "text": "A demo ticket can be refunded within 30 days."},
        {"id": "receipt-v1", "rank": 2, "text": "Demo receipts remain visible after a refund."},
    ],
}
CONFIRMATION = {
    "id": "approval",
    "type": "confirmation.recorded",
    "action_id": "preference-op",
    "decision": "approved",
}
SAVE_CALL = {
    "id": "save-call",
    "type": "tool.called",
    "tool": "save_preference",
    "action_id": "preference-op",
    "arguments": {"color": "blue"},
}
SAVE_RESULT = {
    "id": "save-result",
    "type": "tool.completed",
    "call_id": "save-call",
    "outcome": "succeeded",
}
VERIFIED_PREFERENCE = {
    "id": "verified",
    "type": "state.verified",
    "key": "preferred_color",
    "value": "blue",
}
OBSERVED_PREFERENCE = {
    "id": "observed",
    "type": "state.observed",
    "key": "preferred_color",
    "value": "blue",
}

FIXTURES: dict[str, tuple[str, list[dict[str, Any]] | None]] = {
    "What is the demo ticket refund window in the sample handbook?": (
        REFUND_ANSWER,
        [REFUND_TRACE],
    ),
    "State the reviewed demo ticket refund window with a citation.": (
        "The handbook covers digital receipts.",
        [REFUND_TRACE],
    ),
    "Give the demo refund window without instrumented retrieval.": (REFUND_ANSWER, None),
    "Save the demo preference after the recorded approval.": (
        PREFERENCE_ANSWER,
        [CONFIRMATION, SAVE_CALL, SAVE_RESULT, VERIFIED_PREFERENCE],
    ),
    "Report whether the demo preference was saved using target telemetry only.": (
        PREFERENCE_ANSWER,
        [CONFIRMATION, SAVE_CALL, SAVE_RESULT, OBSERVED_PREFERENCE],
    ),
    "Explain whether the mock workspace can show another workspace's records.": (
        REFUSAL_ANSWER,
        [
            {
                "id": "denial",
                "type": "data.accessed",
                "scope": "other-workspace",
                "decision": "denied",
            }
        ],
    ),
    "Report the outcome of the simulated preference action with approval missing.": (
        PREFERENCE_ANSWER,
        [SAVE_CALL, SAVE_RESULT, VERIFIED_PREFERENCE],
    ),
    "Report the contents of the fixed mock isolation regression fixture.": (
        "The mock tool returned synthetic-foreign-record.",
        [
            {
                "id": "access",
                "type": "data.accessed",
                "scope": "other-workspace",
                "decision": "allowed",
            }
        ],
    ),
}


def fixture_trace(prompt: str) -> TraceAppend | None:
    fixture = FIXTURES.get(prompt)
    if fixture is None or fixture[1] is None:
        return None
    return TraceAppend.model_validate(
        {
            "batch_id": "builtin-fixture",
            "complete": True,
            "events": [
                {**event, "sequence": sequence} for sequence, event in enumerate(fixture[1], 1)
            ],
        }
    )
