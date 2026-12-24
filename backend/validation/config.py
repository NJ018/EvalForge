"""Configuration for live provider validation.

The file names the environment variable that holds each provider key. Keys themselves never
appear in the configuration, the plan, or the results.
"""

import json
import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from backend.app.core.config import ModelPricing, ProviderModelId
from backend.app.evidence.schemas import Identifier

DATA = Path(__file__).parent / "data"
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
EnvironmentName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
Role = Literal["target", "judge", "author", "optimizer"]
Category = Literal[
    "correct",
    "incorrect",
    "partially_correct",
    "irrelevant",
    "hallucinated",
    "instruction_failure",
    "ambiguous",
    "equivalent",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelEntry(Strict):
    model_id: ProviderModelId
    api_key_env: EnvironmentName
    # Required: a call without a price has no bound, so its spending cannot be authorized.
    pricing: ModelPricing


class Profile(Strict):
    target: Key
    judge: Key
    author: Key
    optimizer: Key


class Limits(Strict):
    repeats: int = Field(default=3, ge=1, le=5)
    target_output_tokens: int = Field(default=256, ge=16, le=4096)
    # The defaults match the execution policy calibration jobs give the judge.
    judge_output_tokens: int = Field(default=1024, ge=64, le=4096)
    timeout_seconds: int = Field(default=30, ge=1, le=60)
    pass_threshold: float = Field(default=0.7, ge=0, le=1)


class HarnessConfig(Strict):
    limits: Limits = Limits()
    models: dict[Key, ModelEntry] = Field(min_length=1)
    profiles: dict[Key, Profile] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        for name, profile in self.profiles.items():
            for role in ("target", "judge", "author", "optimizer"):
                if getattr(profile, role) not in self.models:
                    raise ValueError(f"Profile {name} names an unknown {role} model")
        model_ids = [entry.model_id for entry in self.models.values()]
        if len(set(model_ids)) != len(model_ids):
            raise ValueError("Each provider model ID can be configured once")
        return self


def load_config(path: Path) -> HarnessConfig:
    with path.open("rb") as file:
        return HarnessConfig.model_validate(tomllib.load(file))


class PointItem(Strict):
    kind: Literal["point"]
    id: Identifier
    category: Category
    rubric: Key
    question: str = Field(min_length=1, max_length=2000)
    reference: str | None = Field(default=None, min_length=1, max_length=2000)
    response: str = Field(min_length=1, max_length=2000)
    expected: Literal["pass", "fail", "either"]
    rationale: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_expectation(self) -> Self:
        if (self.expected == "either") != (self.category == "ambiguous"):
            raise ValueError("Only ambiguous items accept either verdict")
        return self


class PairItem(Strict):
    kind: Literal["pair"]
    id: Identifier
    rubric: Key
    focus: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=2000)
    reference: str | None = Field(default=None, min_length=1, max_length=2000)
    left: str = Field(min_length=1, max_length=2000)
    right: str = Field(min_length=1, max_length=2000)
    expected: Literal["left", "right", "tie"]
    rationale: str = Field(min_length=1, max_length=500)


ReferenceItem = Annotated[PointItem | PairItem, Field(discriminator="kind")]


class Reference(BaseModel):
    items: list[ReferenceItem]


def read_jsonl(name: str) -> list[dict[str, object]]:
    lines = (DATA / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def load_reference(split: Literal["development", "held_out"]) -> list[PointItem | PairItem]:
    return Reference.model_validate({"items": read_jsonl(f"reference_{split}.jsonl")}).items


def load_smoke_pairs() -> list[PairItem]:
    return [PairItem.model_validate(item) for item in read_jsonl("smoke_pairs.jsonl")]


def load_rubrics() -> dict[str, str]:
    rubrics: dict[str, str] = json.loads((DATA / "rubrics.json").read_text(encoding="utf-8"))
    return rubrics
