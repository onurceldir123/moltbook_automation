"""Async health-check loop with self-healing restart capability."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from .agent import MoltbookAgent
from .manager import AgentManager
from .models import AgentState


class HeartbeatMonitor:
    """
    Asynchronous health-check monitor for all registered agents.

    Runs on a configurable interval, pings each agent, and triggers
    a restart via AgentManager if an agent fails 3 consecutive checks.
    """

    MAX_CONSECUTIVE_FAILURES = 3

    def __init__(self, manager: AgentManager, default_interval: int = 30):
        self.manager = manager
        self.default_interval = default_interval
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._logger = logging.getLogger("moltbook.heartbeat")

    async def start(self) -> None:
        """Start the heartbeat monitoring loop."""
        if self._running:
            self._logger.warning("Heartbeat monitor already running")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        self._logger.info("Heartbeat monitor started (interval=%ds)", self.default_interval)

    async def stop(self) -> None:
        """Stop the heartbeat monitoring loop."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._logger.info("Heartbeat monitor stopped")

    async def _loop(self) -> None:
        """Main heartbeat loop — runs until stopped."""
        while self._running:
            try:
                await self._check_all_agents()
            except Exception as exc:
                self._logger.error("Heartbeat cycle error: %s", exc)

            await asyncio.sleep(self.default_interval)

    async def _check_all_agents(self) -> None:
        """Run health checks on all non-stopped agents concurrently."""
        agents = [
            a for a in self.manager.all_agents
            if a.state not in (AgentState.STOPPED, AgentState.RESTARTING)
        ]

        if not agents:
            self._logger.debug("No agents to check")
            return

        # Run all health checks concurrently
        results = await asyncio.gather(
            *(self._check_agent(agent) for agent in agents),
            return_exceptions=True,
        )

        healthy = sum(1 for r in results if r is True)
        total = len(results)
        self._logger.info(
            "Heartbeat: %d/%d agents healthy",
            healthy, total,
        )

    async def _check_agent(self, agent: MoltbookAgent) -> bool:
        """Check a single agent's health and handle failures."""
        agent_id = agent.config.agent_id

        try:
            healthy = await agent.health_check()
        except Exception as exc:
            self._logger.debug("Exception during health check for '%s': %s", agent_id, exc)
            healthy = False

        if healthy:
            self._logger.debug("Agent '%s' — HEALTHY", agent_id)
            return True

        # Track failure
        agent.consecutive_failures += 1
        agent.state = AgentState.UNHEALTHY
        self._logger.warning(
            "Agent '%s' — UNHEALTHY (failure %d/%d)",
            agent_id, agent.consecutive_failures, self.MAX_CONSECUTIVE_FAILURES,
        )

        # Self-healing: restart after MAX_CONSECUTIVE_FAILURES
        if agent.consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
            self._logger.warning(
                "Agent '%s' hit %d failures — triggering self-healing restart",
                agent_id, self.MAX_CONSECUTIVE_FAILURES,
            )
            success = await self.manager.restart(agent_id)
            if not success:
                self._logger.error("Self-healing FAILED for '%s' — agent remains stopped", agent_id)
            return success

        return False
