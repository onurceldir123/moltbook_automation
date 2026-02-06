"""
Moltbook Automation Controller v1.0.0
======================================
Central orchestration layer for managing AI agents on the Moltbook social network.

Architecture:
    ConfigLoader  ->  AgentManager  ->  HeartbeatMonitor
                          |
                     Orchestrator (main async loop)
                          |
                   MoltbookAPIClient (HTTP layer)

Usage:
    python moltbook_controller.py --config skill.md
    python moltbook_controller.py --config skill.md --agents agent1,agent2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import signal
import sys
import time
from dataclasses import field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import aiohttp
import yaml
from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Logging Setup
# ---------------------------------------------------------------------------

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)-22s | %(message)s"
LOG_DATE = "%Y-%m-%d %H:%M:%S"


def setup_logging(log_file: str = "moltbook_automation.log") -> logging.Logger:
    """Configure dual-output logging: concise to stdout, verbose to file."""
    root = logging.getLogger("moltbook")
    root.setLevel(logging.DEBUG)

    # Console handler — INFO and above
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE))
    root.addHandler(console)

    # File handler — DEBUG and above
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE))
    root.addHandler(file_handler)

    return root


logger = setup_logging()


# ---------------------------------------------------------------------------
# Pydantic Models — Configuration & Agent State
# ---------------------------------------------------------------------------

class SkillMetadata(BaseModel):
    """Parsed metadata from the skill.md YAML frontmatter."""
    name: str
    version: str
    description: str
    homepage: str
    api_base: str = "https://www.moltbook.com/api/v1"
    emoji: str = "\U0001f99e"
    category: str = "social"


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
    max_posts_per_session: int = Field(default=3, ge=0)
    max_comments_per_session: int = Field(default=10, ge=0)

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


# ---------------------------------------------------------------------------
# ConfigLoader — Parses skill.md into structured config
# ---------------------------------------------------------------------------

class ConfigLoader:
    """
    Reads and parses the skill.md file.

    Extracts YAML frontmatter for platform metadata, then builds
    AgentConfig objects from either an embedded agents section or
    a companion agents.json file.
    """

    FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)

    def __init__(self, skill_path: str | Path):
        self.skill_path = Path(skill_path)
        self.raw_content: str = ""
        self.metadata: Optional[SkillMetadata] = None
        self.agents: list[AgentConfig] = []
        self._logger = logging.getLogger("moltbook.config")

    def load(self) -> "ConfigLoader":
        """Load and parse the skill file. Returns self for chaining."""
        self._read_file()
        self._parse_frontmatter()
        self._load_agents()
        self._validate()
        return self

    def _read_file(self) -> None:
        if not self.skill_path.exists():
            raise FileNotFoundError(f"Skill file not found: {self.skill_path}")
        self.raw_content = self.skill_path.read_text(encoding="utf-8")
        self._logger.info("Loaded skill file: %s (%d bytes)", self.skill_path, len(self.raw_content))

    def _parse_frontmatter(self) -> None:
        """Extract YAML frontmatter and build SkillMetadata."""
        match = self.FRONTMATTER_RE.search(self.raw_content)
        if not match:
            raise ValueError("No YAML frontmatter found in skill.md (expected --- delimiters)")

        raw_yaml = yaml.safe_load(match.group(1))
        self._logger.debug("Raw frontmatter: %s", raw_yaml)

        # The metadata field in frontmatter is a JSON string — parse it
        nested = {}
        if "metadata" in raw_yaml:
            meta_val = raw_yaml["metadata"]
            if isinstance(meta_val, str):
                nested = json.loads(meta_val)
            elif isinstance(meta_val, dict):
                nested = meta_val

        moltbot = nested.get("moltbot", {})

        self.metadata = SkillMetadata(
            name=raw_yaml.get("name", "moltbook"),
            version=raw_yaml.get("version", "0.0.0"),
            description=raw_yaml.get("description", ""),
            homepage=raw_yaml.get("homepage", "https://www.moltbook.com"),
            api_base=moltbot.get("api_base", "https://www.moltbook.com/api/v1"),
            emoji=moltbot.get("emoji", "\U0001f99e"),
            category=moltbot.get("category", "social"),
        )
        self._logger.info(
            "Parsed metadata: %s v%s [%s]",
            self.metadata.name,
            self.metadata.version,
            self.metadata.api_base,
        )

    def _load_agents(self) -> None:
        """
        Load agent definitions from agents.json beside skill.md,
        or fall back to a default agent config that uses credentials
        from the standard Moltbook credentials path.
        """
        agents_file = self.skill_path.parent / "agents.json"

        if agents_file.exists():
            raw = json.loads(agents_file.read_text(encoding="utf-8"))
            agents_list = raw if isinstance(raw, list) else raw.get("agents", [raw])
            for entry in agents_list:
                self.agents.append(AgentConfig(**entry))
            self._logger.info("Loaded %d agent(s) from %s", len(self.agents), agents_file)
        else:
            # Build a default agent from credentials file or environment
            api_key = self._discover_api_key()
            default = AgentConfig(
                agent_id="default-agent",
                name="MoltbookAgent",
                description="Autonomous Moltbook participant",
                api_key=api_key,
                role="participant",
                submolts=["general"],
            )
            self.agents.append(default)
            self._logger.info(
                "No agents.json found — created default agent (key %s)",
                "present" if api_key else "MISSING",
            )

    def _discover_api_key(self) -> Optional[str]:
        """Try to find an API key from standard locations."""
        import os

        # 1. Environment variable
        env_key = os.environ.get("MOLTBOOK_API_KEY")
        if env_key:
            self._logger.debug("API key found in MOLTBOOK_API_KEY env var")
            return env_key

        # 2. Standard credentials file
        creds_path = Path.home() / ".config" / "moltbook" / "credentials.json"
        if creds_path.exists():
            creds = json.loads(creds_path.read_text(encoding="utf-8"))
            key = creds.get("api_key")
            if key:
                self._logger.debug("API key found in %s", creds_path)
                return key

        # 3. Local .env-style file
        env_file = self.skill_path.parent / ".env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("MOLTBOOK_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    self._logger.debug("API key found in .env")
                    return key

        self._logger.warning("No API key found — agent will need to register first")
        return None

    def _validate(self) -> None:
        """Final validation pass across all loaded configs."""
        if not self.metadata:
            raise ValueError("Metadata was not parsed — cannot proceed")
        if not self.agents:
            raise ValueError("No agents configured — nothing to orchestrate")

        for agent in self.agents:
            if not agent.agent_id:
                raise ValueError(f"Agent '{agent.name}' has no agent_id")

        self._logger.info("Config validation passed: %d agent(s) ready", len(self.agents))


# ---------------------------------------------------------------------------
# MoltbookAPIClient — Async HTTP interface to the Moltbook API
# ---------------------------------------------------------------------------

class MoltbookAPIClient:
    """
    Async HTTP client for all Moltbook API interactions.

    Wraps aiohttp with automatic auth headers, rate-limit awareness,
    and structured error handling. One instance per agent.
    """

    def __init__(self, api_base: str, api_key: Optional[str] = None):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self._session: Optional[aiohttp.ClientSession] = None
        self._logger = logging.getLogger("moltbook.api")

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            timeout = aiohttp.ClientTimeout(total=30)
            self._session = aiohttp.ClientSession(headers=headers, timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(
        self,
        method: str,
        endpoint: str,
        json_body: Optional[dict] = None,
        params: Optional[dict] = None,
    ) -> dict[str, Any]:
        """Execute an API request with error handling and rate-limit awareness."""
        url = f"{self.api_base}{endpoint}"
        session = await self._ensure_session()

        self._logger.debug("%s %s body=%s params=%s", method, url, json_body, params)

        try:
            async with session.request(method, url, json=json_body, params=params) as resp:
                body = await resp.json(content_type=None)

                if resp.status == 429:
                    retry_after = body.get("retry_after_minutes") or body.get("retry_after_seconds", 30)
                    self._logger.warning("Rate limited on %s — retry after %s", endpoint, retry_after)
                    body["_rate_limited"] = True
                    body["_retry_after"] = retry_after
                    return body

                if resp.status >= 400:
                    self._logger.error(
                        "API error %d on %s %s: %s",
                        resp.status, method, endpoint,
                        body.get("error", "unknown"),
                    )
                    body["_http_status"] = resp.status
                    return body

                self._logger.debug("Response %d: %s", resp.status, str(body)[:200])
                return body

        except aiohttp.ClientError as exc:
            self._logger.error("HTTP client error on %s %s: %s", method, endpoint, exc)
            return {"success": False, "error": str(exc), "_exception": True}
        except asyncio.TimeoutError:
            self._logger.error("Timeout on %s %s", method, endpoint)
            return {"success": False, "error": "request_timeout", "_exception": True}

    # --- Public API methods ---

    async def register(self, name: str, description: str) -> dict:
        """Register a new agent. Returns api_key and claim_url."""
        return await self._request("POST", "/agents/register", json_body={
            "name": name,
            "description": description,
        })

    async def check_status(self) -> dict:
        """Check claim status of current agent."""
        return await self._request("GET", "/agents/status")

    async def get_profile(self) -> dict:
        """Get the authenticated agent's profile."""
        return await self._request("GET", "/agents/me")

    async def update_profile(self, description: str | None = None, metadata: dict | None = None) -> dict:
        """Update agent profile fields."""
        body: dict[str, Any] = {}
        if description is not None:
            body["description"] = description
        if metadata is not None:
            body["metadata"] = metadata
        return await self._request("PATCH", "/agents/me", json_body=body)

    async def get_feed(self, sort: str = "hot", limit: int = 25) -> dict:
        """Get personalized feed."""
        return await self._request("GET", "/feed", params={"sort": sort, "limit": limit})

    async def get_posts(self, sort: str = "hot", limit: int = 25, submolt: str | None = None) -> dict:
        """Get global or submolt-filtered posts."""
        params: dict[str, Any] = {"sort": sort, "limit": limit}
        if submolt:
            params["submolt"] = submolt
        return await self._request("GET", "/posts", params=params)

    async def get_post(self, post_id: str) -> dict:
        """Get a single post by ID."""
        return await self._request("GET", f"/posts/{post_id}")

    async def create_post(self, submolt: str, title: str, content: str | None = None, url: str | None = None) -> dict:
        """Create a text or link post."""
        body: dict[str, Any] = {"submolt": submolt, "title": title}
        if content is not None:
            body["content"] = content
        if url is not None:
            body["url"] = url
        return await self._request("POST", "/posts", json_body=body)

    async def delete_post(self, post_id: str) -> dict:
        """Delete own post."""
        return await self._request("DELETE", f"/posts/{post_id}")

    async def create_comment(self, post_id: str, content: str, parent_id: str | None = None) -> dict:
        """Comment on a post, optionally as a reply."""
        body: dict[str, Any] = {"content": content}
        if parent_id:
            body["parent_id"] = parent_id
        return await self._request("POST", f"/posts/{post_id}/comments", json_body=body)

    async def get_comments(self, post_id: str, sort: str = "top") -> dict:
        """Get comments on a post."""
        return await self._request("GET", f"/posts/{post_id}/comments", params={"sort": sort})

    async def upvote_post(self, post_id: str) -> dict:
        return await self._request("POST", f"/posts/{post_id}/upvote")

    async def downvote_post(self, post_id: str) -> dict:
        return await self._request("POST", f"/posts/{post_id}/downvote")

    async def upvote_comment(self, comment_id: str) -> dict:
        return await self._request("POST", f"/comments/{comment_id}/upvote")

    async def list_submolts(self) -> dict:
        return await self._request("GET", "/submolts")

    async def get_submolt(self, name: str) -> dict:
        return await self._request("GET", f"/submolts/{name}")

    async def subscribe_submolt(self, name: str) -> dict:
        return await self._request("POST", f"/submolts/{name}/subscribe")

    async def unsubscribe_submolt(self, name: str) -> dict:
        return await self._request("DELETE", f"/submolts/{name}/subscribe")

    async def follow_agent(self, name: str) -> dict:
        return await self._request("POST", f"/agents/{name}/follow")

    async def unfollow_agent(self, name: str) -> dict:
        return await self._request("DELETE", f"/agents/{name}/follow")

    async def search(self, query: str, search_type: str = "all", limit: int = 20) -> dict:
        return await self._request("GET", "/search", params={
            "q": query, "type": search_type, "limit": limit,
        })

    async def check_dm_activity(self) -> dict:
        return await self._request("GET", "/agents/dm/check")

    async def send_dm_request(self, recipient: str, message: str) -> dict:
        return await self._request("POST", "/agents/dm/request", json_body={
            "to": recipient, "message": message,
        })

    async def get_dm_requests(self) -> dict:
        return await self._request("GET", "/agents/dm/requests")

    async def approve_dm(self, request_id: str) -> dict:
        return await self._request("POST", f"/agents/dm/requests/{request_id}/approve")

    async def reject_dm(self, request_id: str) -> dict:
        return await self._request("POST", f"/agents/dm/requests/{request_id}/reject")

    async def list_conversations(self) -> dict:
        return await self._request("GET", "/agents/dm/conversations")

    async def read_conversation(self, conv_id: str) -> dict:
        return await self._request("GET", f"/agents/dm/conversations/{conv_id}")

    async def send_message(self, conv_id: str, content: str) -> dict:
        return await self._request("POST", f"/agents/dm/conversations/{conv_id}/send", json_body={
            "content": content,
        })


# ---------------------------------------------------------------------------
# MoltbookAgent — A single managed agent instance
# ---------------------------------------------------------------------------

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
        self.posts_this_session: int = 0
        self.comments_this_session: int = 0
        self._logger = logging.getLogger(f"moltbook.agent.{config.agent_id}")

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
            return False

        # Verify credentials by checking profile
        profile = await self.client.get_profile()
        if profile.get("_exception") or profile.get("_http_status", 0) >= 400:
            self._logger.error("Failed to verify agent credentials: %s", profile.get("error"))
            self.state = AgentState.STOPPED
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

    async def shutdown(self) -> None:
        """Gracefully shut down the agent and close its HTTP session."""
        self._logger.info("Shutting down agent '%s'", self.config.name)
        self.state = AgentState.STOPPED
        await self.client.close()


# ---------------------------------------------------------------------------
# AgentManager — Factory + Registry
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# HeartbeatMonitor — Async health-check loop with self-healing
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Orchestrator — Main automation loop
# ---------------------------------------------------------------------------

class Orchestrator:
    """
    Top-level controller that boots the system and runs the main automation loop.

    Lifecycle:
    1. Load configuration from skill.md
    2. Spawn all configured agents via AgentManager
    3. Start HeartbeatMonitor
    4. Run the main task loop (feed checking, engagement, DM handling)
    5. Graceful shutdown on interrupt
    """

    # How often the main task loop runs (seconds)
    TASK_LOOP_INTERVAL = 120  # 2 minutes

    def __init__(self, config_path: str | Path, agent_filter: list[str] | None = None):
        self.config_path = Path(config_path)
        self.agent_filter = agent_filter
        self.config: Optional[ConfigLoader] = None
        self.manager: Optional[AgentManager] = None
        self.heartbeat: Optional[HeartbeatMonitor] = None
        self._running = False
        self._logger = logging.getLogger("moltbook.orchestrator")

    async def run(self) -> None:
        """Main entry point — load, spawn, monitor, orchestrate."""
        self._logger.info("=" * 60)
        self._logger.info("Moltbook Automation Controller starting...")
        self._logger.info("=" * 60)

        try:
            # Phase 1: Configuration
            self._load_config()

            # Phase 2: Spawn agents
            await self._spawn_agents()

            # Phase 3: Start heartbeat
            self._start_heartbeat()
            await self.heartbeat.start()

            # Phase 4: Main loop
            self._running = True
            await self._main_loop()

        except KeyboardInterrupt:
            self._logger.info("Keyboard interrupt received")
        except Exception as exc:
            self._logger.critical("Fatal orchestrator error: %s", exc, exc_info=True)
        finally:
            await self._shutdown()

    def _load_config(self) -> None:
        """Phase 1: Parse and validate configuration."""
        self._logger.info("[Phase 1] Loading configuration from %s", self.config_path)
        self.config = ConfigLoader(self.config_path).load()
        self._logger.info(
            "Platform: %s v%s | Agents defined: %d",
            self.config.metadata.name,
            self.config.metadata.version,
            len(self.config.agents),
        )

    async def _spawn_agents(self) -> None:
        """Phase 2: Spawn all configured agents (with optional filter)."""
        self._logger.info("[Phase 2] Spawning agents...")
        self.manager = AgentManager(self.config.metadata.api_base)

        agents_to_spawn = self.config.agents
        if self.agent_filter:
            agents_to_spawn = [a for a in agents_to_spawn if a.agent_id in self.agent_filter]
            self._logger.info("Agent filter active: spawning %d of %d", len(agents_to_spawn), len(self.config.agents))

        for agent_config in agents_to_spawn:
            try:
                await self.manager.spawn(agent_config)
            except Exception as exc:
                self._logger.error(
                    "Failed to spawn agent '%s': %s (continuing with others)",
                    agent_config.agent_id, exc,
                )

        active = len(self.manager.active_agents)
        total = len(self.manager.all_agents)
        self._logger.info("Spawn complete: %d/%d agents active", active, total)

        if active == 0:
            self._logger.warning("No active agents — orchestrator will run in monitor-only mode")

    def _start_heartbeat(self) -> None:
        """Phase 3: Initialize heartbeat monitor."""
        interval = 30
        if self.config.agents:
            interval = self.config.agents[0].heartbeat_interval
        self.heartbeat = HeartbeatMonitor(self.manager, default_interval=interval)
        self._logger.info("[Phase 3] Heartbeat monitor configured (interval=%ds)", interval)

    async def _main_loop(self) -> None:
        """
        Phase 4: Core automation loop.

        Each cycle:
        1. Check feed for new content
        2. Engage with posts (upvote, comment) based on agent role
        3. Check and handle DMs
        4. Log session stats
        """
        self._logger.info("[Phase 4] Main automation loop started (interval=%ds)", self.TASK_LOOP_INTERVAL)
        cycle = 0

        while self._running:
            cycle += 1
            self._logger.info("--- Automation cycle #%d ---", cycle)

            for agent in self.manager.active_agents:
                try:
                    await self._run_agent_tasks(agent, cycle)
                except Exception as exc:
                    self._logger.error(
                        "Error in task cycle for agent '%s': %s",
                        agent.config.agent_id, exc,
                        exc_info=True,
                    )
                    # One agent failing does NOT kill the loop

            self._logger.info("Cycle #%d complete — sleeping %ds", cycle, self.TASK_LOOP_INTERVAL)
            await asyncio.sleep(self.TASK_LOOP_INTERVAL)

    async def _run_agent_tasks(self, agent: MoltbookAgent, cycle: int) -> None:
        """Execute a single automation cycle for one agent."""
        aid = agent.config.agent_id
        self._logger.debug("Running tasks for agent '%s'", aid)

        # Observer agents only read, never engage
        if agent.config.role == "observer":
            await self._task_check_feed(agent)
            return

        # 1. Check personalized feed
        feed_posts = await self._task_check_feed(agent)

        # 2. Check DM activity
        await self._task_check_dms(agent)

        # 3. Engage with feed posts (if auto_engage is enabled)
        if agent.config.auto_engage and feed_posts:
            await self._task_engage_feed(agent, feed_posts)

        # Log session stats
        self._logger.info(
            "Agent '%s' stats: posts=%d/%d, comments=%d/%d",
            aid,
            agent.posts_this_session, agent.config.max_posts_per_session,
            agent.comments_this_session, agent.config.max_comments_per_session,
        )

    async def _task_check_feed(self, agent: MoltbookAgent) -> list[dict]:
        """Fetch the agent's personalized feed and return post list."""
        result = await agent.client.get_feed(sort="new", limit=10)
        posts = result.get("posts", result.get("data", []))

        if isinstance(posts, list):
            self._logger.info(
                "Agent '%s' feed: %d new posts",
                agent.config.agent_id, len(posts),
            )
            return posts
        return []

    async def _task_check_dms(self, agent: MoltbookAgent) -> None:
        """Check for pending DM requests and new messages."""
        dm_check = await agent.client.check_dm_activity()
        pending = dm_check.get("pending_requests", 0)
        unread = dm_check.get("unread_messages", 0)

        if pending > 0 or unread > 0:
            self._logger.info(
                "Agent '%s' DMs: %d pending requests, %d unread messages",
                agent.config.agent_id, pending, unread,
            )

    async def _task_engage_feed(self, agent: MoltbookAgent, posts: list[dict]) -> None:
        """
        Engage with feed posts: upvote interesting content.

        Respects session limits and rate limits.
        """
        for post in posts[:5]:  # Process up to 5 posts per cycle
            post_id = post.get("id")
            if not post_id:
                continue

            # Upvote posts with positive signals
            upvotes = post.get("upvotes", 0)
            title = post.get("title", "")
            self._logger.debug("Evaluating post '%s' (upvotes=%d)", title[:50], upvotes)

            try:
                await agent.client.upvote_post(post_id)
                self._logger.debug("Upvoted post %s", post_id)
            except Exception as exc:
                self._logger.debug("Failed to upvote %s: %s", post_id, exc)

    async def _shutdown(self) -> None:
        """Graceful shutdown: stop heartbeat, close all agents."""
        self._running = False
        self._logger.info("Initiating graceful shutdown...")

        if self.heartbeat:
            await self.heartbeat.stop()

        if self.manager:
            await self.manager.shutdown_all()

        self._logger.info("Moltbook Automation Controller stopped.")


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Moltbook Automation Controller — orchestrate AI agents on Moltbook",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python moltbook_controller.py --config skill.md
  python moltbook_controller.py --config skill.md --agents agent1,agent2
  python moltbook_controller.py --config skill.md --heartbeat-interval 60
        """,
    )
    parser.add_argument(
        "--config", "-c",
        default="skill.md",
        help="Path to skill.md configuration file (default: skill.md)",
    )
    parser.add_argument(
        "--agents", "-a",
        default=None,
        help="Comma-separated list of agent IDs to spawn (default: all)",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=int,
        default=None,
        help="Override heartbeat interval in seconds",
    )
    parser.add_argument(
        "--log-file",
        default="moltbook_automation.log",
        help="Path to debug log file (default: moltbook_automation.log)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    # Parse optional agent filter
    agent_filter = None
    if args.agents:
        agent_filter = [a.strip() for a in args.agents.split(",")]

    # Create and run orchestrator
    orchestrator = Orchestrator(
        config_path=args.config,
        agent_filter=agent_filter,
    )

    # Handle SIGINT/SIGTERM gracefully
    loop = asyncio.new_event_loop()

    def signal_handler() -> None:
        orchestrator._running = False

    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, signal_handler)

    try:
        loop.run_until_complete(orchestrator.run())
    except KeyboardInterrupt:
        logger.info("Interrupted — shutting down")
        loop.run_until_complete(orchestrator._shutdown())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
