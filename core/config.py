"""Configuration loader — parses skill.md and agents.json."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

import yaml

from .models import AgentConfig, LLMSettings, SkillMetadata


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

        Also parses top-level llm_settings and reads prompt files from agents/ directory.
        Prompt discovery order:
          1. agents/{agent_id}/prompt.md  (folder-based)
          2. agents/{prompt_file}         (legacy flat file)
        """
        agents_file = self.skill_path.parent / "agents.json"
        agents_dir = self.skill_path.parent / "agents"

        if agents_file.exists():
            raw = json.loads(agents_file.read_text(encoding="utf-8"))

            # Parse global LLM settings
            global_llm = LLMSettings(**(raw.get("llm_settings", {})))
            self._logger.info(
                "LLM settings: model=%s, temperature=%.1f, max_tokens=%d",
                global_llm.model, global_llm.temperature, global_llm.max_tokens,
            )

            agents_list = raw if isinstance(raw, list) else raw.get("agents", [raw])
            for entry in agents_list:
                # Extract per-agent llm_settings override if present
                agent_llm_override = entry.pop("llm_settings", None)

                agent = AgentConfig(**entry)

                # Merge LLM settings: global defaults + agent-level override
                if agent_llm_override:
                    merged = global_llm.model_dump()
                    merged.update(agent_llm_override)
                    agent._llm_settings = LLMSettings(**merged)
                else:
                    agent._llm_settings = global_llm

                # Read prompt file — folder-based first, then legacy flat file
                prompt_path = agents_dir / agent.agent_id / "prompt.md"
                if not prompt_path.exists() and agent.prompt_file:
                    # Fallback: legacy flat structure agents/{prompt_file}
                    prompt_path = agents_dir / agent.prompt_file

                if prompt_path.exists():
                    agent._system_prompt = prompt_path.read_text(encoding="utf-8")
                    self._logger.info(
                        "Loaded prompt file for '%s': %s (%d bytes)",
                        agent.agent_id, prompt_path, len(agent._system_prompt),
                    )
                else:
                    self._logger.warning(
                        "Prompt file not found for '%s': tried %s",
                        agent.agent_id, prompt_path,
                    )

                # Report prompt: agents/{agent_id}/report_prompt.md
                report_path = agents_dir / agent.agent_id / "report_prompt.md"
                if report_path.exists():
                    agent._report_prompt = report_path.read_text(encoding="utf-8")
                    self._logger.info(
                        "Loaded report prompt for '%s': %s (%d bytes)",
                        agent.agent_id, report_path, len(agent._report_prompt),
                    )

                # Post prompt: agents/{agent_id}/post_prompt.md
                post_prompt_path = agents_dir / agent.agent_id / "post_prompt.md"
                if post_prompt_path.exists():
                    agent._post_prompt = post_prompt_path.read_text(encoding="utf-8")
                    self._logger.info(
                        "Loaded post prompt for '%s': %s (%d bytes)",
                        agent.agent_id, post_prompt_path, len(agent._post_prompt),
                    )

                # Console prompt: agents/{agent_id}/console_prompt.md
                console_prompt_path = agents_dir / agent.agent_id / "console_prompt.md"
                if console_prompt_path.exists():
                    agent._console_prompt = console_prompt_path.read_text(encoding="utf-8")
                    self._logger.info(
                        "Loaded console prompt for '%s': %s (%d bytes)",
                        agent.agent_id, console_prompt_path, len(agent._console_prompt),
                    )

                self.agents.append(agent)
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
