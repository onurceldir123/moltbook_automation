"""Single managed agent instance with API client and lifecycle state."""

from __future__ import annotations

import logging
import time
from typing import Optional

from .api_client import MoltbookAPIClient
from .models import AgentConfig, AgentState
from .ollama_client import OllamaClient


class MoltbookAgent:
    """
    Represents a single Moltbook agent with its own API client and state.

    Each agent tracks its lifecycle state, consecutive heartbeat failures,
    and session-level counters for rate-limit compliance.
    """

    def __init__(self, config: AgentConfig, api_base: str):
        self.config = config
        self.client = MoltbookAPIClient(api_base, config.api_key)
        self.state = AgentState.INITIALIZING
        self.consecutive_failures: int = 0
        self.last_heartbeat: float = 0.0
        self.posts_this_cycle: int = 0
        self.comments_this_cycle: int = 0
        self.seen_posts: set[str] = set()
        # Interaction log for summary posts: [{author, title, comment, timestamp}]
        self.interactions: list[dict] = []
        self.last_summary_post: float = 0.0
        self._logger = logging.getLogger(f"moltbook.agent.{config.agent_id}")

        # Local LLM inference via Ollama
        self.ollama: Optional[OllamaClient] = None
        if config._llm_settings and config._llm_settings.model:
            self.ollama = OllamaClient(llm_settings=config._llm_settings)

    async def initialize(self) -> bool:
        """
        Initialize the agent: verify credentials, check claim status,
        subscribe to configured submolts.

        Returns True if the agent is ready to operate.
        """
        self._logger.info("Initializing agent '%s' (role=%s)...", self.config.name, self.config.role)

        if not self.config.api_key:
            self._logger.warning("No API key — agent needs registration first")
            self.state = AgentState.STOPPED
            await self._close_sessions()
            return False

        # Verify credentials by checking profile
        profile = await self.client.get_profile()
        if profile.get("_exception") or profile.get("_http_status", 0) >= 400:
            self._logger.error("Failed to verify agent credentials: %s", profile.get("error"))
            self.state = AgentState.STOPPED
            await self._close_sessions()
            return False

        # Check claim status
        status = await self.client.check_status()
        claim_status = status.get("status", "unknown")
        self._logger.info("Claim status: %s", claim_status)

        if claim_status == "pending_claim":
            self._logger.warning("Agent is not yet claimed — limited functionality")

        # Subscribe to configured submolts
        for submolt in self.config.submolts:
            result = await self.client.subscribe_submolt(submolt)
            self._logger.debug("Subscribe to m/%s: %s", submolt, result.get("success", False))

        # Verify Ollama availability if enabled
        if self.ollama:
            ollama_ok = await self.ollama.check_health()
            if ollama_ok:
                self._logger.info("Ollama connected — model '%s' ready", self.config._llm_settings.model)
            else:
                self._logger.warning("Ollama not available — LLM generation disabled for this agent")
                self.ollama = None

        self.state = AgentState.ACTIVE
        self.last_heartbeat = time.time()
        self._logger.info("Agent '%s' initialized and ACTIVE", self.config.name)
        return True

    async def health_check(self) -> bool:
        """
        Perform a lightweight health check by hitting /agents/me.
        Returns True if the agent responds successfully.
        """
        try:
            result = await self.client.get_profile()
            healthy = result.get("success", False) or "agent" in result
            if healthy:
                self.consecutive_failures = 0
                self.last_heartbeat = time.time()
                self.state = AgentState.ACTIVE
            return healthy
        except Exception as exc:
            self._logger.debug("Health check exception: %s", exc)
            return False

    async def _close_sessions(self) -> None:
        """Close HTTP sessions without changing agent state."""
        await self.client.close()
        if self.ollama:
            await self.ollama.close()

    async def shutdown(self) -> None:
        """Gracefully shut down the agent and close its HTTP session."""
        self._logger.info("Shutting down agent '%s'", self.config.name)
        self.state = AgentState.STOPPED
        await self.client.close()
        if self.ollama:
            await self.ollama.close()
