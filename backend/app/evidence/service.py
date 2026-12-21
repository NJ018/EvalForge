import json
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings
from backend.app.core.errors import ApiError
from backend.app.db.models import CaseAttempt, TraceBatch
from backend.app.evidence.schemas import (
    MAX_TRACE_BYTES,
    MAX_TRACE_EVENTS,
    REDACTED,
    Scalar,
    ToolCall,
    ToolResult,
    TraceAppend,
    TraceEvent,
    TraceRead,
    TraceReceipt,
)

SENSITIVE_KEY = re.compile(
    r"authorization|password|passwd|secret|credential|token|cookie|apikey|privatekey|"
    r"accesskey|sessionid|email|phone|cardnumber|creditcard|ssn"
)
SENSITIVE_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*"
    r"|\b(?:api[_ -]?key|password|secret|access[_ -]?token)\s*[:=]\s*[\"']?[^\s,\"';]{4,}"
    r"|\b[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@"
    r"|\b[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
    re.IGNORECASE | re.DOTALL,
)
IDENTIFIER_FIELDS = {
    "id",
    "batch_id",
    "tool",
    "action_id",
    "call_id",
    "scope",
    "key",
    "retrieval_id",
}


class TraceRedactor:
    def __init__(self, settings: Settings, organization: UUID) -> None:
        secrets = [
            settings.dev_organization_tokens.get(organization),
            *(
                credential.token
                for credential in settings.access_credentials.values()
                if credential.organization_id == organization
            ),
            settings.trace_verifier_tokens.get(organization),
            *settings.live_model_keys.get(organization, {}).values(),
            *settings.model_secrets.get(organization, {}).values(),
            *(
                entry.bearer_token
                for entry in settings.http_target_endpoints.get(organization, {}).values()
            ),
        ]
        self.secrets = sorted(
            {
                secret.get_secret_value()
                for secret in secrets
                if secret and secret.get_secret_value()
            },
            key=len,
            reverse=True,
        )

    def text(self, value: str) -> str:
        value = value.replace("\0", REDACTED)
        for secret in self.secrets:
            value = value.replace(secret, REDACTED)
        return SENSITIVE_TEXT.sub(REDACTED, value)

    def identifier(self, value: str) -> str:
        if self.text(value) != value:
            raise ApiError(
                422, "sensitive_trace_id", "Use opaque identifiers for trace events and fields."
            )
        return value

    def field(self, key: str, value: Scalar) -> Scalar:
        if SENSITIVE_KEY.search(re.sub(r"[^a-z0-9]", "", key.lower())):
            return REDACTED
        return self.text(value)[:2000] if isinstance(value, str) else value

    def redact(self, batch: TraceAppend) -> TraceAppend:
        raw = batch.model_dump(mode="json")
        self.identifier(raw["batch_id"])
        for event in raw["events"]:
            for key in event.keys() & IDENTIFIER_FIELDS:
                self.identifier(event[key])
            if "arguments" in event:
                event["arguments"] = {
                    self.identifier(key): self.field(key, value)
                    for key, value in event["arguments"].items()
                }
            if "value" in event:
                event["value"] = self.field(event["key"], event["value"])
            for chunk in event.get("chunks", []):
                self.identifier(chunk["id"])
                if chunk["text"] is not None:
                    chunk["text"] = self.text(chunk["text"])[:2000]
        return TraceAppend.model_validate(raw)


AttemptKey = tuple[UUID, str, int, int]


def trace_receipt(batch: TraceBatch) -> TraceReceipt:
    return TraceReceipt(
        revision=batch.revision, complete=batch.complete, created_at=batch.created_at
    )


def trace_snapshot(batches: list[TraceBatch]) -> TraceRead:
    latest = batches[-1]
    events = [event for batch in batches for event in batch.events]
    return TraceRead(
        **trace_receipt(latest).model_dump(),
        events=sorted(events, key=lambda event: event["sequence"]),
    )


def validate_events(events: list[TraceEvent], complete: bool) -> None:
    unique_ids = {item.id for item in events}
    sequences = {item.sequence for item in events}
    if len(unique_ids) != len(events) or len(sequences) != len(events):
        raise ApiError(
            409,
            "duplicate_trace_event",
            "Event IDs and sequence numbers must be unique within a trace.",
        )
    retrievals = [event.retrieval_id for event in events if event.type == "retrieval.completed"]
    if len(retrievals) != len(set(retrievals)):
        raise ApiError(409, "duplicate_retrieval", "Each retrieval ID can have one ranked result.")
    calls = {event.id: event for event in events if isinstance(event, ToolCall)}
    actions: dict[str, tuple[str, str]] = {}
    for call in calls.values():
        signature = (call.tool, json.dumps(call.arguments, sort_keys=True))
        if actions.setdefault(call.action_id, signature) != signature:
            raise ApiError(
                422,
                "changed_trace_action",
                "Use a distinct action ID when the tool or arguments change.",
            )
    results = [event for event in events if isinstance(event, ToolResult)]
    if len({event.call_id for event in results}) != len(results):
        raise ApiError(409, "duplicate_tool_result", "Each tool call can have one result event.")
    if complete:
        if sequences != set(range(1, len(events) + 1)):
            raise ApiError(
                422, "trace_sequence_gap", "Fill sequence gaps before sealing the trace."
            )
        for event in results:
            if event.call_id not in calls or calls[event.call_id].sequence >= event.sequence:
                raise ApiError(
                    422, "invalid_tool_result", "Each result must follow its matching tool call."
                )


async def attempt_batches(
    session: AsyncSession, key: AttemptKey, revision: int | None = None
) -> list[TraceBatch]:
    run_id, case_id, number, repeat = key
    statement = select(TraceBatch).where(
        TraceBatch.run_id == run_id,
        TraceBatch.case_id == case_id,
        TraceBatch.number == number,
        TraceBatch.repeat == repeat,
    )
    if revision is not None:
        statement = statement.where(TraceBatch.revision <= revision)
    return list(await session.scalars(statement.order_by(TraceBatch.revision)))


async def append_trace(
    session: AsyncSession, key: AttemptKey, batch: TraceAppend, redactor: TraceRedactor
) -> TraceReceipt:
    run_id, case_id, number, repeat = key
    attempt = await session.get(CaseAttempt, key, with_for_update=True)
    if attempt is None:
        raise ApiError(404, "attempt_not_found", "Case attempt not found.")
    sanitized = redactor.redact(batch)
    events = sanitized.model_dump(mode="json")["events"]
    batches = await attempt_batches(session, key)
    for previous in batches:
        if previous.batch_id == batch.batch_id:
            if (previous.events, previous.complete) == (events, batch.complete):
                return trace_receipt(previous)
            raise ApiError(
                409, "trace_batch_conflict", "This batch ID already has different evidence."
            )
    if batches and batches[-1].complete:
        raise ApiError(409, "trace_sealed", "The trace is sealed.")
    earlier = trace_snapshot(batches).events if batches else []
    combined = [*earlier, *sanitized.events]
    combined_size = len(
        json.dumps(
            [item.model_dump(mode="json") for item in combined],
            ensure_ascii=False,
        ).encode("utf-8")
    )
    if len(combined) > MAX_TRACE_EVENTS or combined_size > MAX_TRACE_BYTES:
        raise ApiError(
            422, "trace_too_large", "An attempt trace can contain up to 100 events and 64 KB."
        )
    validate_events(combined, batch.complete)
    stored = TraceBatch(
        run_id=run_id,
        case_id=case_id,
        number=number,
        repeat=repeat,
        revision=batches[-1].revision + 1 if batches else 1,
        batch_id=batch.batch_id,
        schema_version=batch.schema_version,
        complete=batch.complete,
        events=events,
    )
    session.add(stored)
    await session.flush()
    return trace_receipt(stored)


async def run_traces(session: AsyncSession, run_id: UUID) -> dict[tuple[str, int, int], TraceRead]:
    rows = await session.scalars(
        select(TraceBatch)
        .where(TraceBatch.run_id == run_id)
        .order_by(
            TraceBatch.case_id,
            TraceBatch.repeat,
            TraceBatch.number,
            TraceBatch.revision,
        )
    )
    batches: dict[tuple[str, int, int], list[TraceBatch]] = {}
    for row in rows:
        batches.setdefault((row.case_id, row.repeat, row.number), []).append(row)
    return {key: trace_snapshot(events) for key, events in batches.items()}
