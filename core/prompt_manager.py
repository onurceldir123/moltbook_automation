"""Runtime prompt management — reload, backup, restore, and LLM-driven rewriting."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .agent import MoltbookAgent
    from .ollama_client import OllamaClient

PROMPT_TYPES = {
    "system": "prompt.md",
    "report": "report_prompt.md",
    "post": "post_prompt.md",
    "console": "console_prompt.md",
}

# Maps prompt type -> AgentConfig PrivateAttr name
_ATTR_MAP = {
    "system": "_system_prompt",
    "report": "_report_prompt",
    "post": "_post_prompt",
    "console": "_console_prompt",
}

AGENTS_DIR = Path("agents")
META_PROMPT_PATH = AGENTS_DIR / "meta" / "prompt.md"
MAX_BACKUPS = 5


class PromptManager:
    """Manages prompt I/O, backups, and meta-agent LLM rewriting."""

    def __init__(self) -> None:
        self._logger = logging.getLogger("moltbook.prompt_manager")

    # ------------------------------------------------------------------
    # Read / Reload
    # ------------------------------------------------------------------

    def reload(self, agent: MoltbookAgent) -> None:
        """Re-read all 4 prompt files from disk and update the agent config."""
        agent_id = agent.config.agent_id
        agent_dir = AGENTS_DIR / agent_id

        for ptype, filename in PROMPT_TYPES.items():
            filepath = agent_dir / filename
            attr = _ATTR_MAP[ptype]
            if filepath.exists():
                content = filepath.read_text(encoding="utf-8")
                setattr(agent.config, attr, content)
                self._logger.info(
                    "Reloaded %s prompt for '%s' (%d bytes)",
                    ptype, agent_id, len(content),
                )
            else:
                self._logger.debug(
                    "Prompt file not found for '%s' (%s) — keeping current value",
                    agent_id, filepath,
                )

    def get_prompt(self, agent: MoltbookAgent, prompt_type: str) -> str:
        """Return the current in-memory prompt text for the given type."""
        attr = _ATTR_MAP.get(prompt_type)
        if not attr:
            raise ValueError(f"Unknown prompt type '{prompt_type}'. Valid: {list(PROMPT_TYPES)}")
        return getattr(agent.config, attr, "")

    # ------------------------------------------------------------------
    # Save / Backup / Restore
    # ------------------------------------------------------------------

    def save_prompt(self, agent_id: str, prompt_type: str, content: str) -> Path:
        """Backup the current file, then write new content to disk."""
        filename = PROMPT_TYPES.get(prompt_type)
        if not filename:
            raise ValueError(f"Unknown prompt type '{prompt_type}'. Valid: {list(PROMPT_TYPES)}")

        self._backup(agent_id, prompt_type)

        filepath = AGENTS_DIR / agent_id / filename
        filepath.parent.mkdir(parents=True, exist_ok=True)
        filepath.write_text(content, encoding="utf-8")
        self._logger.info("Saved %s prompt for '%s' (%d bytes)", prompt_type, agent_id, len(content))
        return filepath

    def _backup(self, agent_id: str, prompt_type: str) -> None:
        """Copy the current prompt file to .backups/ with a timestamp suffix."""
        filename = PROMPT_TYPES[prompt_type]
        source = AGENTS_DIR / agent_id / filename
        if not source.exists():
            return

        backup_dir = AGENTS_DIR / agent_id / ".backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"{filename}.{timestamp}.bak"
        shutil.copy2(source, backup_path)
        self._logger.debug("Backup created: %s", backup_path)

        # Prune old backups — keep only the newest MAX_BACKUPS
        existing = sorted(
            backup_dir.glob(f"{filename}.*.bak"),
            key=lambda p: p.stat().st_mtime,
        )
        for old in existing[:-MAX_BACKUPS]:
            old.unlink()
            self._logger.debug("Pruned old backup: %s", old)

    def restore(self, agent_id: str, prompt_type: str) -> bool:
        """Restore the most recent backup for the given prompt type."""
        filename = PROMPT_TYPES.get(prompt_type)
        if not filename:
            return False

        backup_dir = AGENTS_DIR / agent_id / ".backups"
        backups = sorted(
            backup_dir.glob(f"{filename}.*.bak"),
            key=lambda p: p.stat().st_mtime,
        ) if backup_dir.exists() else []

        if not backups:
            self._logger.warning("No backups found for '%s' %s prompt", agent_id, prompt_type)
            return False

        latest = backups[-1]
        target = AGENTS_DIR / agent_id / filename
        shutil.copy2(latest, target)
        self._logger.info("Restored %s prompt for '%s' from %s", prompt_type, agent_id, latest.name)
        return True

    # ------------------------------------------------------------------
    # LLM-driven prompt rewriting (Meta Agent)
    # ------------------------------------------------------------------

    async def update_via_llm(
        self,
        agent: MoltbookAgent,
        prompt_type: str,
        instruction: str,
        ollama: OllamaClient,
        context: str = "",
    ) -> Optional[str]:
        """
        Use the meta agent to rewrite a prompt based on a user instruction.

        1. Load meta agent system prompt from agents/meta/prompt.md
        2. Send current prompt + instruction (+ optional context) to LLM
        3. Save the result and reload into the agent
        """
        if not META_PROMPT_PATH.exists():
            self._logger.error("Meta prompt not found at %s", META_PROMPT_PATH)
            return None

        meta_system = META_PROMPT_PATH.read_text(encoding="utf-8")
        current_prompt = self.get_prompt(agent, prompt_type)

        if not current_prompt:
            self._logger.warning(
                "Agent '%s' has no %s prompt to rewrite", agent.config.agent_id, prompt_type,
            )
            return None

        user_parts = [f"CURRENT PROMPT:\n{current_prompt}"]
        if context:
            user_parts.append(f"REFERENCE CONTEXT:\n{context}")
        user_parts.append(f"INSTRUCTION:\n{instruction}")
        user_parts.append("Write the updated prompt below:")

        messages = [
            {"role": "system", "content": meta_system},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

        new_prompt = await ollama._chat(messages, max_tokens=1000)
        if not new_prompt:
            self._logger.warning("Meta agent returned empty response")
            return None

        # Save and reload
        agent_id = agent.config.agent_id
        self.save_prompt(agent_id, prompt_type, new_prompt)
        self.reload(agent)

        self._logger.info(
            "Meta agent updated %s prompt for '%s' (%d bytes)",
            prompt_type, agent_id, len(new_prompt),
        )
        return new_prompt

    # ------------------------------------------------------------------
    # Performance monitoring
    # ------------------------------------------------------------------

    def check_performance(self, agent: MoltbookAgent) -> dict:
        """Calculate engagement metrics from agent counters."""
        total_seen = len(agent.seen_posts)
        comments = agent.comments_this_cycle

        if total_seen > 0:
            pass_rate = (total_seen - comments) / total_seen
            comment_rate = comments / total_seen
        else:
            pass_rate = 0.0
            comment_rate = 0.0

        return {
            "pass_rate": pass_rate,
            "comment_rate": comment_rate,
            "total_seen": total_seen,
            "comments": comments,
        }

    def should_auto_update(self, agent: MoltbookAgent) -> tuple[bool, str]:
        """
        Evaluate whether the agent's prompt needs automatic adjustment.

        Returns (should_update, reason).
        Locked agents are always skipped.
        """
        if agent.config.prompt_locked:
            return (False, "")

        perf = self.check_performance(agent)

        if perf["total_seen"] < 10:
            return (False, "")

        if perf["pass_rate"] > 0.90:
            return (True, "Çok pasif — yorum oranı düşük")

        if perf["comment_rate"] > 0.80:
            return (True, "Çok agresif — seçicilik az")

        return (False, "")
