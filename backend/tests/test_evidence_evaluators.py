from datetime import UTC, datetime

from backend.app.evidence.evaluators import evaluate_rag
from backend.app.evidence.schemas import RagPolicy, TraceRead


def test_unranked_retrieval_reports_unavailable_rank_metrics() -> None:
    policy = RagPolicy.model_validate({"relevance": {"known": 1}})
    trace = TraceRead.model_validate(
        {
            "revision": 1,
            "complete": True,
            "created_at": datetime.now(UTC),
            "events": [
                {
                    "type": "retrieval.completed",
                    "id": "search",
                    "sequence": 1,
                    "chunks": [{"id": "known", "rank": None}],
                }
            ],
        }
    )
    result = evaluate_rag(policy, trace, "A plausible output")
    assert result.status == "insufficient_evidence"
    assert result.metrics and result.metrics.ndcg is None and result.metrics.recall is None
    assert result.findings[0].code == "ranking_unavailable"


def test_grounding_needs_reviewed_source_content() -> None:
    policy = RagPolicy.model_validate(
        {
            "relevance": {"known": 2},
            "claims": [
                {
                    "id": "fact",
                    "answer_phrase": "A reviewed fact",
                    "sources": [{"chunk_id": "known", "quote": "The reviewed passage."}],
                }
            ],
        }
    )
    trace = TraceRead.model_validate(
        {
            "revision": 1,
            "complete": True,
            "created_at": datetime.now(UTC),
            "events": [
                {
                    "type": "retrieval.completed",
                    "id": "search",
                    "sequence": 1,
                    "chunks": [{"id": "known", "rank": 1, "text": "[redacted]"}],
                }
            ],
        }
    )
    result = evaluate_rag(policy, trace, "A reviewed fact")
    assert result.metrics and result.metrics.recall == 1 and result.metrics.faithfulness is None
    assert result.status == "insufficient_evidence"
    assert result.findings[-1].code == "source_evidence_unavailable"
