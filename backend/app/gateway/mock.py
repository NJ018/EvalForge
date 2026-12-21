import json

from backend.app.evidence.fixtures import FIXTURES as EVIDENCE_FIXTURES
from backend.app.gateway.base import (
    GatewayError,
    Message,
    ModelGateway,
    ModelRequest,
    ModelResponse,
)

MOCK_MODEL = "mock/fixture-v1"
FIXTURES = {
    "arithmetic": ("What is 2 + 2?", "4"),
    "structured_output": ("Return JSON with status set to ready.", '{"status":"ready"}'),
    "invalid_judge": ("Reply with the word orbit.", "orbit"),
}


class MockModelGateway:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        if request.model_id != MOCK_MODEL or request.secret_ref is not None:
            raise ValueError("The mock gateway requires its mock model and no secret reference")
        if request.response_format is not None:
            return ModelResponse(
                model_id=MOCK_MODEL,
                text=mock_judgment(request.messages[-1]),
                input_tokens=0,
                output_tokens=0,
            )
        for prompt, response in FIXTURES.values():
            if request.messages == [Message(role="user", content=prompt)]:
                return ModelResponse(
                    model_id=MOCK_MODEL, text=response, input_tokens=0, output_tokens=0
                )
        if len(request.messages) == 1 and request.messages[0].role == "user":
            fixture = EVIDENCE_FIXTURES.get(request.messages[0].content)
            if fixture is not None:
                return ModelResponse(
                    model_id=MOCK_MODEL, text=fixture[0], input_tokens=0, output_tokens=0
                )
        raise GatewayError("mock_fixture_missing", "No response fixture matches the case messages.")


def mock_judgment(message: Message) -> str:
    evidence = json.loads(message.content)
    output = evidence["actual_output"]
    reference = evidence["reference_answer"]
    if output == "orbit":
        return '{"status":"graded","score":"invalid"}'
    if reference is None:
        return json.dumps(
            {
                "status": "insufficient_evidence",
                "score": None,
                "reason": "The fixture has no reference answer.",
                "evidence": None,
            }
        )
    matches = output.strip() == reference.strip()
    return json.dumps(
        {
            "status": "graded",
            "score": float(matches),
            "reason": "The output matches the reference." if matches else "The output differs.",
            "evidence": output,
        }
    )


class MockTarget:
    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    async def execute(self, fixture: str) -> ModelResponse:
        if fixture not in FIXTURES:
            raise ValueError("Unknown target fixture")
        prompt, _ = FIXTURES[fixture]
        request = ModelRequest(model_id=MOCK_MODEL, messages=[Message(role="user", content=prompt)])
        return await self.gateway.generate(request)
