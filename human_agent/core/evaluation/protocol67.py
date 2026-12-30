"""Authenticated, purpose-bound records. The trusted key and freeze digest travel separately."""
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AfterValidator, Field, PositiveInt, model_validator

from human_agent.contracts import SemanticReview

from .advanced_review import _independent, _verify
from .paired import Digest, Identifier, Record, Signature, Tag, fingerprint

Purpose = Literal["replay", "preregister", "audit"]


class Seal(Record):
    purpose: Purpose
    owner: Digest
    payload: dict
    signature: Signature


def sign67(purpose: Purpose, payload: dict, key: Ed25519PrivateKey) -> dict:
    owner = key.public_key().public_bytes_raw().hex()
    record = dict(purpose=purpose, owner=owner, payload=payload)
    signature = key.sign(bytes.fromhex(fingerprint(record))).hex()
    return Seal(**record, signature=signature).model_dump()


def verify67(record: dict, purpose: Purpose, owner: str, frozen: str) -> dict:
    signed = Seal.model_validate(record)
    if (signed.owner != owner or signed.purpose != purpose or fingerprint(record) != frozen):
        raise ValueError("Wrong owner, purpose or independently archived digest")
    try:
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(owner))
        unsigned = signed.model_dump(exclude={"signature"})
        public.verify(bytes.fromhex(signed.signature), bytes.fromhex(fingerprint(unsigned)))
    except InvalidSignature as exc:
        raise ValueError("Invalid signature") from exc
    return signed.payload


# Only inert text files enter a replay. No archive paths, .env, executable files or commands.
_FNAME_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_FNAME_REST = _FNAME_FIRST | frozenset(".")
_FNAME_EXTS = (".txt", ".csv", ".md")


def _validate_filename(value: str) -> str:
    for ext in _FNAME_EXTS:
        if value.endswith(ext):
            stem = value[: -len(ext)]
            if 1 <= len(stem) <= 81 and stem[0] in _FNAME_FIRST and all(ch in _FNAME_REST for ch in stem[1:]):
                return value
    raise ValueError("Invalid replay filename")


Filename = Annotated[str, AfterValidator(_validate_filename)]
Text = Annotated[str, Field(min_length=1, max_length=65536)]


class ReplayMaterial(Record):
    instruction: Text
    acceptance: Text
    artifact: Filename
    sources: dict[Filename, Text] = Field(min_length=1, max_length=16)
    draft: Text | None
    merge: Literal["approve", "reject"]
    simulated_reviews: dict[Digest, SemanticReview] = Field(default_factory=dict, max_length=2)

    @model_validator(mode="after")
    def unique_paths(self):
        paths = [self.artifact, *self.sources]
        if len(set(p.lower() for p in paths)) != len(paths):
            raise ValueError("Overlapping source and target paths")
        return self


class ReplayTask(Record):
    id: Identifier
    material: Digest
    permit: Digest
    deidentification: Digest


class ReplayPlan(Record):
    scope: Literal["simulated", "approved_pilot", "ablation"]
    purpose: Literal["evaluation_only"]
    tasks: list[ReplayTask] = Field(min_length=1, max_length=60)
    excluded_materials: list[Digest]
    retain_until: PositiveInt
    channel: Literal["offline", "openai_compatible"]
    endpoint_sha256: Digest | None
    model: Tag
    prices: dict[str, dict]
    timeout_seconds: Annotated[int, Field(ge=1, le=600)]
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)]
    # Zero by default. Only infrastructure failures before any external call are retryable.
    retries: Literal[0, 1] = 0
    rubric: Digest | None = None
    reviewers: list[Digest] = Field(default_factory=list, max_length=3)
    enhanced: list[bool] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def check(self):
        if (len({t.id.lower() for t in self.tasks}) != len(self.tasks)
                or len({t.material for t in self.tasks}) != len(self.tasks)
                or any(t.material in self.excluded_materials for t in self.tasks)):
            raise ValueError("Duplicate or excluded replay inputs")
        if (self.scope != "simulated" or self.reviewers) and (len(set(self.reviewers)) != 3 or not self.rubric):
            raise ValueError("Require a frozen rubric and three independent reviewers")
        if self.channel == "offline":
            if self.endpoint_sha256 or self.model != "offline":
                raise ValueError("Offline replay cannot have an endpoint")
        elif self.scope == "simulated" or not self.endpoint_sha256 or self.retries:
            raise ValueError("Live replay requires explicit authorization, endpoint and no retries")
        return self


def replay_slots(plan: ReplayPlan):
    for position, task in enumerate(plan.tasks):
        for repeat in range(3):
            for order in range(2):
                arm = (order + position + repeat) % 2
                yield task, ("baseline", "candidate")[arm], repeat, order, plan.enhanced[arm]

def review_pilot(packet, votes, reviewers, ruling=None):
    """Verify two blind ballots against the locked packet. Return disputes for the third key only."""
    if len(set(reviewers)) != 3 or not packet["items"]:
        raise ValueError("Missing pilot reviewers or blind items")
    labels, conflicts = _independent(packet, votes, reviewers)
    if conflicts["items"] and ruling is None:
        return conflicts
    if ruling is not None:
        if not conflicts["items"]:
            raise ValueError("Adjudication only for disputed items")
        labels.update(_verify(conflicts, ruling, reviewers[2]))
    for key, item in packet["items"].items():
        if (item["raw_first"] == item["raw_final"]
                and labels[key]["first_sha256"] != labels[key]["measured_sha256"]):
            raise ValueError("Cannot give an unchanged file two labels")
    return dict(packet=fingerprint(packet), ballots=fingerprint(votes), adjudication=fingerprint(ruling),
                labels=labels, disposition="hold", release_ready=False, stop_required=False,
                release_blockers=["pilot_only"])
