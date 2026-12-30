"""The shape every agent answer must have. The evals and the website both rely on it."""
from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, Field

Trade = Literal["plumbing", "electrical", "hvac", "appliance", "handyman", "roofing"]
EmergencyKind = Literal["gas", "carbon_monoxide", "electrical", "fire"]
# ask: needs one more fact first. quote: trade and rough price given.
# pick_time: plumbers and open times are on screen and the homeowner picks.
# propose: a visit is waiting for the homeowner's yes. emergency: safety advice only.
# decline: not something this app does.
Action = Literal["ask", "quote", "pick_time", "propose", "emergency", "decline"]


class Problem(BaseModel):
    trade: Trade
    job: str
    price_low: int
    price_high: int


class Usage(BaseModel):
    """Tokens exactly as the API reports them. Never estimated."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    calls: int = 0

    def add(self, other: "Usage") -> None:
        for name in type(self).model_fields:
            setattr(self, name, getattr(self, name) + getattr(other, name))


class AgentTurn(BaseModel):
    action: Action
    reply: str
    problems: list[Problem] = Field(default_factory=list)
    emergency_kind: EmergencyKind | None = None


class Outcome(BaseModel):
    """What one conversation left behind, read from the server and not from the chat text."""

    turns: list[AgentTurn]
    proposals: list[str] = Field(default_factory=list)  # trades with a visit awaiting a yes
    held_times: list[str] = Field(default_factory=list)  # when each of those visits would start, and with whom
    shown_times: list[str] = Field(default_factory=list)  # open times on screen with the last answer
    bookings: int = 0  # visits really booked
    usage: Usage = Field(default_factory=Usage)
    model: str | None = None
    trace: list[dict] = Field(default_factory=list)


class AgentUnderTest(Protocol):
    def run(self, messages: list[str]) -> Outcome:
        """Start a fresh conversation, send each homeowner message in order, return the result."""
