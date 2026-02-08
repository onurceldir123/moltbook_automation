"""Agent factory and registry — spawns, tracks, and restarts agents."""

from __future__ import annotations

import logging
from typing import Optional

from .agent import MoltbookAgent
from .models import AgentConfig, AgentState


class AgentManager:
    """
    Factory and registry for MoltbookAgent instances.

    Responsibilities:
    - Spawn agents from AgentConfig objects
    - Maintain an in-memory registry keyed by agent_id
    - Prevent duplicate instantiations
    - Handle agent restart/re-initialization
    """

    def __init__(self, api_base: str):
        self.api_base = api_base
        self._registry: dict[str, MoltbookAgent] = {}
        self._logger = logging.getLogger("moltbook.manager")

    @property
    def active_agents(self) -> list[MoltbookAgent]:
        """Return all agents that are currently ACTIVE."""
        return [a for a in self._registry.values() if a.state == AgentState.ACTIVE]

    @property
    def all_agents(self) -> list[MoltbookAgent]:
        """Return all registered agents regardless of state."""
        return list(self._registry.values())

    def get(self, agent_id: str) -> Optional[MoltbookAgent]:
        return self._registry.get(agent_id)

    async def spawn(self, config: AgentConfig) -> MoltbookAgent:
        """
        Create and initialize a new agent from config.
        Raises ValueError if an agent with the same ID already exists.
        """
        if config.agent_id in self._registry:
            existing = self._registry[config.agent_id]
            if existing.state != AgentState.STOPPED:
                self._logger.warning(
                    "Agent '%s' already registered (state=%s) — skipping duplicate spawn",
                    config.agent_id, existing.state.value,
                )
                return existing

        agent = MoltbookAgent(config, self.api_base)
        self._registry[config.agent_id] = agent

        try:
            success = await agent.initialize()
            if success:
                self._logger.info("Spawned agent '%s' successfully", config.agent_id)
            else:
                self._logger.warning("Agent '%s' spawned but not fully active", config.agent_id)
        except Exception as exc:
            self._logger.error("Failed to spawn agent '%s': %s", config.agent_id, exc)
            agent.state = AgentState.STOPPED

        return agent

    async def restart(self, agent_id: str) -> bool:
        """
        Restart a failed agent: shut it down, then re-initialize.
        Returns True if the agent came back online.
        """
        agent = self._registry.get(agent_id)
        if not agent:
            self._logger.error("Cannot restart unknown agent '%s'", agent_id)
            return False

        self._logger.info("Restarting agent '%s'...", agent_id)
        agent.state = AgentState.RESTARTING

        # Tear down
        await agent.shutdown()

        # Rebuild
        new_agent = MoltbookAgent(agent.config, self.api_base)
        self._registry[agent_id] = new_agent

        try:
            success = await new_agent.initialize()
            if success:
                self._logger.info("Agent '%s' restarted successfully", agent_id)
            return success
        except Exception as exc:
            self._logger.error("Restart failed for '%s': %s", agent_id, exc)
            new_agent.state = AgentState.STOPPED
            return False

    async def shutdown_all(self) -> None:
        """Gracefully shut down every registered agent."""
        self._logger.info("Shutting down all agents...")
        for agent in self._registry.values():
            try:
                await agent.shutdown()
            except Exception as exc:
                self._logger.error("Error shutting down '%s': %s", agent.config.agent_id, exc)
        self._registry.clear()
