from backend.app.gateway.base import Message, ModelGateway, ModelRequest, ModelResponse

MOCK_MODEL = "mock/fixture-v1"
FIXTURES = {
    "arithmetic": ("What is 2 + 2?", "4"),
    "structured_output": ("Return JSON with status set to ready.", '{"status":"ready"}'),
}


class MockModelGateway:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        if request.model_id != MOCK_MODEL or request.secret_ref is not None:
            raise ValueError("The mock gateway requires its mock model and no secret reference")
        for prompt, response in FIXTURES.values():
            if request.messages == [Message(role="user", content=prompt)]:
                return ModelResponse(model_id=MOCK_MODEL, text=response)
        raise ValueError("No response fixture matches the model request")


class MockTarget:
    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    async def execute(self, fixture: str) -> ModelResponse:
        if fixture not in FIXTURES:
            raise ValueError("Unknown target fixture")
        prompt, _ = FIXTURES[fixture]
        request = ModelRequest(model_id=MOCK_MODEL, messages=[Message(role="user", content=prompt)])
        return await self.gateway.generate(request)
