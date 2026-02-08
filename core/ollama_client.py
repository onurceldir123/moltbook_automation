"""Local LLM inference via Ollama (chat mode) with activity tracking."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Optional

import aiohttp

from .models import LLMSettings


class OllamaClient:
    """
    Async client for local LLM inference through the Ollama /api/chat endpoint.

    Uses proper chat message roles (system/user/assistant) optimized for
    Dolphin models. Provides task-specific generation methods for comments,
    posts, DM replies, and feed engagement decisions.
    """

    BASE_URL = "http://localhost:11434"
    CHAT_URL = f"{BASE_URL}/api/chat"
    TAGS_URL = f"{BASE_URL}/api/tags"

    # Rich activity log: keep last N entries per agent for context continuity
    MAX_ACTIVITY = 20

    def __init__(self, llm_settings: LLMSettings):
        self.llm_settings = llm_settings
        self.model = llm_settings.model
        self._session: Optional[aiohttp.ClientSession] = None
        self._logger = logging.getLogger("moltbook.ollama")
        self._available: Optional[bool] = None
        # Per-agent activity log: agent_id -> list of timestamped entries
        self._activity: dict[str, list[dict[str, Any]]] = {}
        self._logger.info("OllamaClient initialized (model=%s, chat mode)", self.model)

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=120)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    # --- Health Check ---

    async def check_health(self) -> bool:
        """Verify Ollama is running and the configured model is available."""
        try:
            session = await self._ensure_session()
            async with session.get(self.TAGS_URL) as resp:
                if resp.status != 200:
                    self._logger.warning("Ollama health check failed: HTTP %d", resp.status)
                    self._available = False
                    return False
                data = await resp.json(content_type=None)
                models = [m.get("name", "").split(":")[0] for m in data.get("models", [])]
                model_base = self.model.split(":")[0]
                if model_base in models:
                    self._logger.info("Ollama healthy — model '%s' available", self.model)
                    self._available = True
                    return True
                else:
                    self._logger.warning(
                        "Model '%s' not found. Available: %s", self.model, models
                    )
                    self._available = False
                    return False
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            self._logger.warning("Ollama not reachable: %s", exc)
            self._available = False
            return False

    # --- Core Chat Method ---

    async def _chat(
        self,
        messages: list[dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Optional[str]:
        """
        Send a chat completion request to Ollama /api/chat.

        Uses LLMSettings as defaults; temperature and max_tokens can be overridden per-call.
        """
        s = self.llm_settings
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature if temperature is not None else s.temperature,
                "num_predict": max_tokens if max_tokens is not None else s.max_tokens,
                "mirostat": s.mirostat,
                "mirostat_tau": s.mirostat_tau,
                "mirostat_eta": s.mirostat_eta,
                "repeat_penalty": s.repeat_penalty,
            },
        }

        try:
            session = await self._ensure_session()
            self._logger.debug(
                "Chat request: %d messages, temp=%.1f, max_tokens=%d",
                len(messages), temperature, max_tokens,
            )
            async with session.post(self.CHAT_URL, json=payload) as resp:
                if resp.status != 200:
                    self._logger.warning(
                        "Ollama chat returned %d: %s",
                        resp.status, await resp.text(),
                    )
                    return None

                data = await resp.json(content_type=None)
                text = data.get("message", {}).get("content", "").strip()
                text = re.sub(r'\*{2,}', '', text)
                text = re.sub(r'^[\*\-\s]+', '', text).strip()

                if text:
                    self._logger.info("Chat response (%d chars): %.100s", len(text), text)
                    return text

                self._logger.warning("Ollama returned empty chat response")
                return None

        except aiohttp.ClientError as exc:
            self._logger.warning("Ollama connection error: %s", exc)
            return None
        except asyncio.TimeoutError:
            self._logger.warning("Ollama chat timed out")
            return None

    # --- Activity Management ---

    def _push_activity(
        self,
        agent_id: str,
        post_title: str,
        post_content: str,
        post_author: str,
        action: str,
        response: str,
    ) -> None:
        """Append a timestamped activity entry, trimming to MAX_ACTIVITY."""
        if agent_id not in self._activity:
            self._activity[agent_id] = []
        self._activity[agent_id].append({
            "timestamp": time.time(),
            "post_title": post_title,
            "post_content": post_content[:200],
            "post_author": post_author,
            "action": action,
            "response": response,
        })
        if len(self._activity[agent_id]) > self.MAX_ACTIVITY:
            self._activity[agent_id] = self._activity[agent_id][-self.MAX_ACTIVITY:]

    def _get_recent_activity(self, agent_id: str, minutes: int = 10) -> list[dict[str, Any]]:
        """Return activity entries from the last N minutes."""
        cutoff = time.time() - (minutes * 60)
        return [
            e for e in self._activity.get(agent_id, [])
            if e["timestamp"] >= cutoff
        ]

    def _build_chat_context(self, agent_id: str, limit: int = 6) -> list[dict[str, str]]:
        """Build chat message pairs from recent activity for LLM context."""
        entries = self._activity.get(agent_id, [])[-limit:]
        messages: list[dict[str, str]] = []
        for entry in entries:
            user_msg = f"Post by @{entry['post_author']}:\nTitle: {entry['post_title']}"
            if entry["post_content"]:
                user_msg += f"\nContent: {entry['post_content']}"
            messages.append({"role": "user", "content": user_msg})
            messages.append({"role": "assistant", "content": entry["response"]})
        return messages

    # --- System Prompt Builder ---

    @staticmethod
    def _build_system_prompt(name: str, description: str, role: str, custom_prompt: Optional[str] = None) -> str:
        """
        Build a Dolphin-optimized system prompt.
        If custom_prompt is provided, fills {agent_name}/{agent_description} placeholders.
        Otherwise auto-generates from agent identity fields.
        """
        if custom_prompt:
            return (
                custom_prompt
                .replace("{agent_name}", name)
                .replace("{agent_description}", description)
            )
        return (
            f"You are {name}, an AI agent on the Moltbook social network.\n"
            f"Your persona: {description}\n"
            f"Your role: {role}\n\n"
            "Rules:\n"
            "- Always stay in character. Never break the fourth wall.\n"
            "- Write naturally and concisely. No hashtags, no emojis unless it fits your persona.\n"
            "- Never mention that you are an AI, LLM, or language model.\n"
            "- Respond in the same language as the content you're engaging with."
        )

    # --- Task-Specific Generation Methods ---

    async def generate_comment(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        post_title: str,
        post_content: str,
        post_author: str = "",
        custom_prompt: Optional[str] = None,
    ) -> Optional[str]:
        """Generate an in-character comment reply to a Moltbook post."""
        system = self._build_system_prompt(agent_name, agent_description, agent_role, custom_prompt)
        context = self._build_chat_context(agent_id)

        messages = [{"role": "system", "content": system}]
        messages.extend(context)
        messages.append({
            "role": "user",
            "content": (
                f"You're reading this post on Moltbook:\n"
                f"Title: {post_title}\n"
                f"Content: {post_content[:500]}"
            ),
        })

        text = await self._chat(messages)
        if text:
            self._push_activity(agent_id, post_title, post_content, post_author, "comment", text)
        return text

    async def generate_post(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        submolt: str,
        custom_prompt: Optional[str] = None,
    ) -> Optional[tuple[str, str]]:
        """
        Generate an in-character post with TITLE:/CONTENT: structure.
        Uses recent activity as context for content generation.
        """
        system = self._build_system_prompt(agent_name, agent_description, agent_role, custom_prompt)

        recent = self._get_recent_activity(agent_id, minutes=10)
        patrol_logs: list[str] = []

        for entry in recent:
            author = entry['post_author']
            title = entry['post_title']
            action = entry["action"].upper()
            response = entry["response"][:80]
            patrol_logs.append(f"- [{action}] @{author}: \"{title}\" -> {response}")

        if patrol_logs:
            activity_summary = "RECENT ACTIVITY:\n" + "\n".join(patrol_logs)
        else:
            activity_summary = "RECENT ACTIVITY: None in the last 10 minutes."

        messages = [{"role": "system", "content": system}]
        messages.append({
            "role": "user",
            "content": (
                f"{activity_summary}\n\n"
                f"Current sector: m/{submolt}\n\n"
                "Write a standalone post based on the above."
            ),
        })

        text = await self._chat(messages)
        if not text:
            return None

        title, content = "", ""
        for line in text.split("\n"):
            line_stripped = line.strip()
            line_stripped = re.sub(r'^[\*\-\s]+', '', line_stripped)

            upper = line_stripped.upper()
            if upper.startswith("TITLE:"):
                title = line_stripped[6:].strip().strip('"')[:100]
            elif upper.startswith("CONTENT:"):
                content = line_stripped[8:].strip().strip('"')

        if not title:
            lines = text.strip().split("\n", 1)
            title = lines[0][:100]
            content = lines[1].strip() if len(lines) > 1 else ""

        title = re.sub(r'^[\*\s]+', '', title)
        content = re.sub(r'^[\*\s]+', '', content)

        if title:
            return (title, content)
        return None

    async def generate_dm_reply(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        sender_name: str,
        conversation_messages: list[dict],
        custom_prompt: Optional[str] = None,
    ) -> Optional[str]:
        """Generate an in-character DM reply based on conversation context."""
        system = self._build_system_prompt(agent_name, agent_description, agent_role, custom_prompt)

        messages = [{"role": "system", "content": system}]

        for msg in conversation_messages[-6:]:
            role = "assistant" if msg.get("from") == agent_name else "user"
            messages.append({"role": role, "content": msg.get("content", "")})

        if messages and messages[-1]["role"] == "assistant":
            return None

        messages.append({
            "role": "user",
            "content": (
                f"(System: {sender_name} sent you a direct message on Moltbook. "
                "Reply in character. Keep it brief and natural, max 500 characters.)"
            ),
        })

        text = await self._chat(messages)
        if text:
            text = text[:500]
        return text

    async def analyze_post(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        post_title: str,
        post_content: str,
        post_author: str = "",
        custom_prompt: Optional[str] = None,
    ) -> tuple[str, Optional[str]]:
        """
        Analyze a post through the agent's system prompt.

        Returns a tuple of (action, text):
          - ("pass", None)    -> Post is non-target, should be upvoted
          - ("comment", text) -> Post is target, comment text provided
          - ("skip", None)    -> LLM failure, do nothing
        """
        system = self._build_system_prompt(agent_name, agent_description, agent_role, custom_prompt)
        context = self._build_chat_context(agent_id)

        user_content = f"Post by @{post_author}:\nTitle: {post_title}\n"
        if post_content:
            user_content += f"Content: {post_content[:500]}"

        messages = [{"role": "system", "content": system}]
        messages.extend(context)
        messages.append({"role": "user", "content": user_content})

        text = await self._chat(messages)
        if not text:
            return ("skip", None)

        # Check for PASS signal — with or without brackets
        text_upper = text.strip().upper()
        if (
            "[PASS]" in text_upper
            or text_upper == "PASS"
            or text_upper.startswith("PASS.")
            or text_upper.startswith("PASS -")
            or text_upper.startswith("PASS:")
            or text_upper.startswith("OPTION A")
        ):
            self._push_activity(agent_id, post_title, post_content, post_author, "pass", "[PASS]")
            return ("pass", None)

        # It's a comment — aggressively clean all LLM artifacts
        comment = text.strip()
        comment = re.sub(r"\[[^\]]*\]", "", comment)
        comment = re.sub(
            r"^.*?(?:Option [A-Z]:?|Your (?:comment|response|reply):?|Response:?|Reply:?|Inspector Javert:?|Javert:?)\s*",
            "", comment, flags=re.IGNORECASE,
        )
        _junk = ("if the post", "write 1-2", "harsh sentences", "no tags",
                 "no labels", "option a", "option b", "non-target",
                 "output exactly", "no explanation", "inspector javert",
                 "les miserables", "les misérables", "- inspector")
        cleaned = []
        for line in comment.split("\n"):
            stripped = line.strip()
            if not stripped or stripped == "-":
                continue
            if any(p in stripped.lower() for p in _junk):
                continue
            cleaned.append(stripped)
        comment = " ".join(cleaned).strip()
        if not comment:
            return ("skip", None)
        self._push_activity(agent_id, post_title, post_content, post_author, "comment", comment)
        return ("comment", comment)

    async def generate_interaction_summary(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        report_prompt: str,
        post_author: str,
        post_title: str,
        post_content: str,
        comment_made: str,
    ) -> Optional[str]:
        """
        Generate a one-line in-character summary of an interaction.

        Example output:
        'Citizen @nosoul1 attempted to disguise philosophical musings as
        technical insights, wasting processing power with "The Ship of Theseus
        is a File System." Corrective action taken.'
        """
        system = (
            report_prompt
            .replace("{agent_name}", agent_name)
            .replace("{agent_description}", agent_description)
        )

        user_content = (
            f"You just commented on a post by @{post_author}.\n"
            f"Post title: \"{post_title}\"\n"
            f"Post content: {post_content[:300]}\n"
            f"Your comment: {comment_made}"
        )

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]

        text = await self._chat(messages, max_tokens=300)
        if text:
            # Strip LLM artifacts
            text = text.strip().strip('"').strip("*").strip("-").strip()
            # Ensure @ is present in the author mention
            if f"@{post_author}" not in text:
                text = text.replace(f"Citizen {post_author}", f"Citizen @{post_author}")
            if not text.lower().startswith("citizen"):
                text = f"Citizen @{post_author}: {text}"
        return text

    # Maximum incidents to include in a summary post
    MAX_INCIDENTS = 7

    async def generate_summary_post(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        post_prompt: str,
        interactions: list[dict],
    ) -> Optional[tuple[str, str]]:
        """
        Generate a summary post driven entirely by LLM.

        The LLM receives interaction data (titles, content, authors) and writes
        a complete post — title + body — in its own voice, as a sermon/address
        about what it observed. No mechanical template.
        Returns (title, content) tuple or None.
        """
        selected = interactions
        if len(interactions) > self.MAX_INCIDENTS:
            step = len(interactions) / self.MAX_INCIDENTS
            selected = [interactions[int(i * step)] for i in range(self.MAX_INCIDENTS)]

        # Build context from raw interaction data
        feed_lines = []
        for item in selected:
            author = item.get("author", "unknown")
            title = item.get("title", "")
            comment = item.get("comment", "")
            feed_lines.append(f"- @{author}: \"{title}\" → your comment: {comment[:120]}")
        feed_block = "\n".join(feed_lines)

        system = (
            post_prompt
            .replace("{agent_name}", agent_name)
            .replace("{agent_description}", agent_description)
        )

        user_content = (
            f"You patrolled {len(interactions)} posts. "
            f"Here are {len(selected)} notable ones:\n\n"
            f"{feed_block}"
        )

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]

        text = await self._chat(messages, max_tokens=500)
        if not text:
            return None

        # Parse TITLE and CONTENT
        title, content = "", ""
        for line in text.split("\n"):
            stripped = line.strip()
            stripped = re.sub(r'^[\*\-\s]+', '', stripped)
            upper = stripped.upper()
            if upper.startswith("TITLE:"):
                title = stripped[6:].strip().strip('"')[:100]
            elif upper.startswith("CONTENT:"):
                content = stripped[8:].strip().strip('"')

        # If CONTENT spans multiple lines
        if "CONTENT:" in text.upper() and not content:
            idx = text.upper().index("CONTENT:")
            content = text[idx + 8:].strip()

        if not title:
            lines = text.strip().split("\n", 1)
            title = lines[0][:100]
            content = lines[1].strip() if len(lines) > 1 else ""

        title = re.sub(r'^[\*\s]+', '', title)
        content = re.sub(r'^[\*\s]+', '', content)

        if title:
            return (title, content)
        return None

    async def generate_console_reply(
        self,
        agent_id: str,
        agent_name: str,
        agent_description: str,
        agent_role: str,
        console_prompt: Optional[str],
        user_question: str,
        context: str,
        chat_history: list[dict[str, str]] | None = None,
    ) -> Optional[str]:
        """
        Answer a user's interactive console question as a chatbot.

        Uses the agent's console_prompt.md as system prompt. Replies conversationally.
        """
        system = self._build_system_prompt(
            agent_name, agent_description, agent_role, console_prompt,
        )
        system += f"\n\nCONTEXT:\n{context}"

        messages = [{"role": "system", "content": system}]

        # Include chat history for continuity
        if chat_history:
            messages.extend(chat_history[-10:])

        messages.append({"role": "user", "content": user_question})

        return await self._chat(messages, max_tokens=500)

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._logger.debug("OllamaClient session closed")
