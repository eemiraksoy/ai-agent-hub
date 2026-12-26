from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Literal

ProviderId = Literal["gemini", "claude", "codex"]
ThreadMode = Literal["chat", "agent"]
HandoffStrategy = Literal["auto", "full", "smart"]

VALID_PROVIDERS: tuple[str, ...] = ("gemini", "claude", "codex")
VALID_MODES: tuple[str, ...] = ("chat", "agent")
VALID_STRATEGIES: tuple[str, ...] = ("auto", "full", "smart")


@dataclass
class Project:
    id: str
    name: str
    path: str | None
    source: str = "local"
    custom_instructions: str | None = None
    created_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Thread:
    id: str
    title: str
    mode: ThreadMode
    project_path: str | None
    active_provider: ProviderId
    handoff_strategy: HandoffStrategy = "auto"
    rolling_summary: str | None = None
    compacted_after_seq: int = 0
    pinned: bool = False
    source_external_id: str | None = None
    project_name: str | None = None
    active_model: str | None = None
    reasoning_effort: str | None = None
    created_at: int = 0
    updated_at: int = 0
    providers_used: list[str] = field(default_factory=list)
    message_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Message:
    id: str
    thread_id: str
    seq: int
    role: Literal["user", "assistant", "system"]
    provider: str | None
    content: str
    model: str | None = None
    reasoning_effort: str | None = None
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    handoff_meta: dict[str, Any] | None = None
    is_starred: bool = False
    is_pinned: bool = False
    created_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProviderSession:
    thread_id: str
    provider: str
    native_session_id: str
    last_synced_seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HandoffResult:
    final_prompt: str
    used_resume_session_id: str | None
    handoff_applied: bool
    strategy_used: str  # "native_resume" | "fresh_start" | "full" | "smart" | "delta_full" | "delta_smart"
    from_provider: str | None
    to_provider: str
    delta_message_count: int
    estimated_handoff_tokens: int
    summary_preview: str | None = None

    def to_meta(self) -> dict[str, Any]:
        return {
            "handoff_applied": self.handoff_applied,
            "strategy_used": self.strategy_used,
            "used_resume": bool(self.used_resume_session_id),
            "from_provider": self.from_provider,
            "to_provider": self.to_provider,
            "delta_message_count": self.delta_message_count,
            "estimated_handoff_tokens": self.estimated_handoff_tokens,
            "summary_preview": self.summary_preview,
        }
