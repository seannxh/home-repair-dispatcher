"""Loads and checks the test cases."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.contract import Action
from app.prices import jobs as guide

CASES = Path(__file__).parent / "cases"
KINDS = {"gas", "carbon_monoxide", "electrical", "fire"}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    category: str
    split: Literal["dev", "holdout"]
    say: list[str]
    actions: list[Action]
    jobs: list[list[str]] = []  # one entry per problem, each with the job codes that count as right
    kind: list[str] = []
    reply_has: list[str] = []
    when: list[str] = []  # words the held visit's day and time must contain
    shows: str = ""  # an open time that must be on screen with the last answer
    last_reply_has: str = ""
    never_says: str = ""  # a pattern for a false claim, like calling an open day full
    not_urgent: bool = False  # nothing is leaking, so telling them to shut the water off is a false alarm
    no_proposal: bool = False
    hard: bool = False  # a tricky problem, so three questions are fine instead of two
    note: str = ""

    @field_validator("say", mode="before")
    @classmethod
    def one_or_many(cls, v):
        return [v] if isinstance(v, str) else v

    @field_validator("jobs", mode="before")
    @classmethod
    def split_jobs(cls, v):
        return [j.split("|") if isinstance(j, str) else j for j in v]

    @field_validator("kind", mode="before")
    @classmethod
    def split_kind(cls, v):
        return v.split("|") if isinstance(v, str) else v

    @model_validator(mode="after")
    def known_codes(self):
        unknown = {j for alts in self.jobs for j in alts} - set(guide()) or set(self.kind) - KINDS
        if unknown:
            raise ValueError(f"{self.id}: unknown code {unknown}")
        return self


def load(split: str) -> list[Case]:
    raw = yaml.safe_load((CASES / f"{split}.yaml").read_text())
    return [Case(**row, category=cat, split=split) for cat, rows in raw.items() for row in rows]
