"""Request and response models of the HTTP API. Invalid input is a 422 with the field that is wrong, never a 500."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import config as C


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=C.MAX_MESSAGE_CHARS, description="the customer's message")
    session_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$",
                                   description="continue this conversation; omit to start a new one")

    @field_validator("message")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("the message is empty")
        return v


class ToolCall(BaseModel):
    name: str
    ok: bool
    error: str | None = None


class PendingActionOut(BaseModel):
    action_id: str
    tool: str
    question: str = Field(description="what will be done; show it to the customer with a confirm button")
    expires_at: str


class ChatResponse(BaseModel):
    session_id: str
    trace_id: str
    answer: str
    stop: str = Field(description="why the agent stopped: final, max_steps, budget, timeout, model_error ...")
    tool_calls: list[ToolCall]
    pending_actions: list[PendingActionOut] = Field(
        default_factory=list, description="actions prepared in this turn that wait for the customer's confirmation")
    cost_usd: float
    input_tokens: int
    output_tokens: int
    seconds: float
    cached: bool = Field(default=False, description="the answer came from the cache: no model call, no cost")


class ActionResult(BaseModel):
    action_id: str
    status: Literal["done", "declined", "failed"]
    result: dict[str, Any] | None = None
    error: str | None = None
    message: str | None = None


class ErrorOut(BaseModel):
    error: str
    message: str
    trace_id: str | None = Field(default=None, description="the request's id, also in the X-Trace-Id header")


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=300, description="why the customer wants a person")


class JobOut(BaseModel):
    job_id: str
    status: Literal["queued", "in_progress", "complete", "failed", "not_found"]
    status_url: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
