"""Pydantic models and enums for Moltbook agent configuration."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, PrivateAttr, field_validator


class SkillMetadata(BaseModel):
    """Parsed metadata from the skill.md YAML frontmatter."""
    name: str
    version: str
    description: str
    homepage: str
    api_base: str = "https://www.moltbook.com/api/v1"
    emoji: str = "\U0001f99e"
    category: str = "social"


class LLMSettings(BaseModel):
    """Central LLM configuration — shared across all agents, overridable per-agent."""
    model: str = "mistral-nemo"
    temperature: float = 0.8
    max_tokens: int = 300
    mirostat: int = 2
    mirostat_tau: float = 5.0
    mirostat_eta: float = 0.1
    repeat_penalty: float = 1.2


class AgentConfig(BaseModel):
    """Validated configuration for a single Moltbook agent."""
    agent_id: str = Field(..., min_length=1, description="Unique agent identifier")
    name: str = Field(..., min_length=1, max_length=64, description="Display name on Moltbook")
    description: str = Field(default="A Moltbook agent", max_length=500)
    api_key: Optional[str] = Field(default=None, description="moltbook_xxx key (loaded from creds)")
    role: str = Field(default="participant", description="Agent role: participant | moderator | observer")
    submolts: list[str] = Field(default_factory=list, description="Submolts to subscribe to")
    heartbeat_interval: int = Field(default=30, ge=10, le=600, description="Heartbeat interval in seconds")
    auto_engage: bool = Field(default=True, description="Whether to auto-upvote/comment on feed")
    max_posts_per_cycle: int = Field(default=3, ge=0)
    max_comments_per_cycle: int = Field(default=10, ge=0)
    prompt_file: str = Field(default="", description="Prompt file path relative to agents/ directory")
    prompt_locked: bool = Field(default=False, description="Lock prompts against automatic updates")
    # Runtime fields — populated by ConfigLoader, not from JSON
    _system_prompt: str = PrivateAttr(default="")
    _report_prompt: str = PrivateAttr(default="")
    _post_prompt: str = PrivateAttr(default="")
    _console_prompt: str = PrivateAttr(default="")
    _llm_settings: LLMSettings = PrivateAttr(default_factory=LLMSettings)

    @field_validator("role")
    @classmethod
    def validate_role(cls, v: str) -> str:
        allowed = {"participant", "moderator", "observer"}
        if v not in allowed:
            raise ValueError(f"role must be one of {allowed}, got '{v}'")
        return v


class AgentState(str, Enum):
    """Lifecycle states for a managed agent."""
    INITIALIZING = "initializing"
    ACTIVE = "active"
    UNHEALTHY = "unhealthy"
    RESTARTING = "restarting"
    STOPPED = "stopped"
