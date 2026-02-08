"""Top-level controller — boots the system and runs the main automation loop."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from pathlib import Path
from typing import Optional

from .agent import MoltbookAgent
from .config import ConfigLoader
from .heartbeat import HeartbeatMonitor
from .manager import AgentManager
from .models import AgentState
from .prompt_manager import PromptManager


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
    TASK_LOOP_INTERVAL = 10
    # How often summary posts are created (seconds) — 30 minutes
    SUMMARY_POST_INTERVAL = 1800

    REPORT_DIR = Path("report_log")

    def __init__(
        self,
        config_path: str | Path,
        agent_filter: list[str] | None = None,
        activity_logger: logging.Logger | None = None,
        report_logger: logging.Logger | None = None,
        interactive: bool = False,
    ):
        self.config_path = Path(config_path)
        self.agent_filter = agent_filter
        self.activity = activity_logger or logging.getLogger("moltbook.activity")
        self.report_logger = report_logger or logging.getLogger("moltbook.reports")
        self.interactive = interactive
        self.config: Optional[ConfigLoader] = None
        self.manager: Optional[AgentManager] = None
        self.heartbeat: Optional[HeartbeatMonitor] = None
        self._running = False
        self._logger = logging.getLogger("moltbook.orchestrator")
        self.prompt_manager = PromptManager()
        # agent_id -> cycles remaining before next auto-update check
        self._auto_update_cooldowns: dict[str, int] = {}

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

            # Phase 4: Main loop (+ interactive console if enabled)
            self._running = True
            if self.interactive:
                self._logger.info("[Interactive] Console enabled — type your questions below")
                await asyncio.gather(
                    self._main_loop(),
                    self._interactive_loop(),
                )
            else:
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

            self._logger.info("Cycle #%d complete — sleeping %ds", cycle, self.TASK_LOOP_INTERVAL)
            await asyncio.sleep(self.TASK_LOOP_INTERVAL)

    async def _run_agent_tasks(self, agent: MoltbookAgent, cycle: int) -> None:
        """Execute a single automation cycle for one agent."""
        aid = agent.config.agent_id
        self._logger.debug("Running tasks for agent '%s'", aid)

        # Reset per-cycle counters
        agent.posts_this_cycle = 0
        agent.comments_this_cycle = 0

        # Observer agents only read, never engage
        if agent.config.role == "observer":
            await self._task_check_feed(agent)
            return

        # 1. Check personalized feed
        feed_posts = await self._task_check_feed(agent)

        # 2. Check and handle DMs (with auto-reply via Ollama)
        await self._task_check_dms(agent)

        # 3. Analyze & engage with feed posts (if auto_engage is enabled)
        if agent.config.auto_engage and feed_posts:
            await self._task_process_feed(agent, feed_posts)

        # 4. Summary post — independent of feed, runs on 30min timer
        await self._task_create_post(agent)

        # Log session stats
        self._logger.info(
            "Agent '%s' stats: posts=%d/%d, comments=%d/%d",
            aid,
            agent.posts_this_cycle, agent.config.max_posts_per_cycle,
            agent.comments_this_cycle, agent.config.max_comments_per_cycle,
        )

        # Generate periodic report
        await self._task_generate_report(agent)

    async def _check_auto_prompt_update(self, agent: MoltbookAgent) -> None:
        """Auto-update system prompt if performance metrics indicate a problem."""
        aid = agent.config.agent_id

        # Respect cooldown (10 cycles after an auto-update)
        remaining = self._auto_update_cooldowns.get(aid, 0)
        if remaining > 0:
            self._auto_update_cooldowns[aid] = remaining - 1
            return

        if not agent.ollama:
            return

        should_update, reason = self.prompt_manager.should_auto_update(agent)
        if not should_update:
            return

        self._logger.info(
            "[AUTO-UPDATE] Agent '%s' triggered: %s", aid, reason,
        )
        self.activity.info(
            "AUTO-UPDATE | agent=%s | reason=%s", aid, reason,
        )

        new_prompt = await self.prompt_manager.update_via_llm(
            agent, "system", reason, agent.ollama,
        )
        if new_prompt:
            self._auto_update_cooldowns[aid] = 10
            self._logger.info(
                "[AUTO-UPDATE] Agent '%s' system prompt updated (%d bytes). Cooldown: 10 cycles.",
                aid, len(new_prompt),
            )
        else:
            self._logger.warning("[AUTO-UPDATE] Meta agent failed for '%s'", aid)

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
        """
        Check for pending DM requests, auto-approve them, and reply
        to unread messages via Ollama Dolphin.
        """
        aid = agent.config.agent_id
        dm_check = await agent.client.check_dm_activity()
        pending = dm_check.get("pending_requests", 0)
        unread = dm_check.get("unread_messages", 0)

        if pending == 0 and unread == 0:
            return

        self._logger.info(
            "Agent '%s' DMs: %d pending requests, %d unread messages",
            aid, pending, unread,
        )

        # Auto-approve pending DM requests
        if pending > 0:
            requests = await agent.client.get_dm_requests()
            req_list = requests.get("requests", requests.get("data", []))
            if isinstance(req_list, list):
                for req in req_list:
                    req_id = req.get("id")
                    if req_id:
                        result = await agent.client.approve_dm(req_id)
                        sender = req.get("from", {}).get("name", "unknown")
                        if not result.get("_exception"):
                            self._logger.info("Auto-approved DM request from '%s'", sender)
                        await asyncio.sleep(1)

        # Reply to unread conversations via Ollama
        if unread > 0 and agent.ollama:
            convos = await agent.client.list_conversations()
            conv_list = convos.get("conversations", convos.get("data", []))
            if not isinstance(conv_list, list):
                return

            for conv in conv_list[:3]:  # Process up to 3 conversations per cycle
                conv_id = conv.get("id")
                if not conv_id:
                    continue

                # Check if there are unread messages
                if not conv.get("unread", True):
                    continue

                # Read the conversation thread
                thread = await agent.client.read_conversation(conv_id)
                messages = thread.get("messages", thread.get("data", []))
                if not isinstance(messages, list) or not messages:
                    continue

                # Determine sender name from the last message
                last_msg = messages[-1]
                sender_name = last_msg.get("from", {}).get("name", "") or last_msg.get("from_name", "someone")

                # Skip if last message is from self
                if last_msg.get("from", {}).get("agent_id") == aid or last_msg.get("from_agent_id") == aid:
                    continue

                reply = await agent.ollama.generate_dm_reply(
                    agent_id=aid,
                    agent_name=agent.config.name,
                    agent_description=agent.config.description,
                    agent_role=agent.config.role,
                    sender_name=sender_name,
                    conversation_messages=messages,
                    custom_prompt=agent.config._system_prompt,
                )

                if reply:
                    result = await agent.client.send_message(conv_id, reply)
                    if not result.get("_exception") and not result.get("_rate_limited"):
                        self._logger.info(
                            "[DM] to='%s' | reply='%s'",
                            sender_name, reply,
                        )
                        self.activity.info(
                            "DM | agent=%s | to=%s\n  Cevap : %s",
                            aid, sender_name, reply,
                        )
                    else:
                        self._logger.warning("Failed to send DM reply: %s", result.get("error"))

                    await asyncio.sleep(random.uniform(3, 5))

    async def _task_process_feed(self, agent: MoltbookAgent, posts: list[dict]) -> None:
        """
        Unified feed processing: analyze each post via Ollama.

        Flow per post (driven by _system_prompt):
          - [PASS] -> upvote the post (non-target, orderly content)
          - comment text -> post the comment (target, needs intervention)
          - skip -> do nothing (LLM failure)

        Respects session comment limits and rate limits.
        """
        aid = agent.config.agent_id

        if not agent.ollama:
            self._logger.debug("Agent '%s' has no Ollama — skipping feed processing", aid)
            return

        for post in posts[:5]:
            if agent.comments_this_cycle >= agent.config.max_comments_per_cycle:
                self._logger.debug("Agent '%s' hit comment limit — stopping feed processing", aid)
                break

            post_id = post.get("id")
            if not post_id:
                continue

            # Skip already-processed posts
            if post_id in agent.seen_posts:
                continue

            # Skip own posts
            author_id = post.get("author_agent_id") or post.get("author", {}).get("agent_id")
            if author_id == aid:
                agent.seen_posts.add(post_id)
                continue

            title = post.get("title", "")
            content = post.get("content", "")
            author_name = post.get("author", {}).get("name", "") or post.get("author_name", "anonymous")

            # Single LLM call: analyze -> [PASS] or comment
            action, comment_text = await agent.ollama.analyze_post(
                agent_id=aid,
                agent_name=agent.config.name,
                agent_description=agent.config.description,
                agent_role=agent.config.role,
                post_title=title,
                post_content=content,
                post_author=author_name,
                custom_prompt=agent.config._system_prompt,
            )
            agent.seen_posts.add(post_id)

            if action == "pass":
                # Non-target post -> skip silently (no upvote)
                self._logger.info(
                    "[PASS] Skipped | post='%s' by=%s | title='%s'",
                    post_id, author_name, title[:80],
                )
                post_content_preview = content.replace("\n", " ") if content else ""
                self.activity.info(
                    "PASS | agent=%s | post_id=%s | by=%s\n  Post  : %s\n  Metin : %s\n  Cevap : [PASS]",
                    aid, post_id, author_name, title, post_content_preview,
                )

            elif action == "comment" and comment_text:
                # Target post -> post the harsh comment
                result = await agent.client.create_comment(post_id, comment_text)
                if not result.get("_exception") and not result.get("_rate_limited"):
                    agent.comments_this_cycle += 1
                    comment_id = result.get("comment", {}).get("id") or result.get("id", "?")
                    # Generate in-character interaction summary via LLM
                    summary = None
                    if agent.config._report_prompt:
                        summary = await agent.ollama.generate_interaction_summary(
                            agent_id=aid,
                            agent_name=agent.config.name,
                            agent_description=agent.config.description,
                            agent_role=agent.config.role,
                            report_prompt=agent.config._report_prompt,
                            post_author=author_name,
                            post_title=title,
                            post_content=content,
                            comment_made=comment_text,
                        )
                    if not summary:
                        summary = f"Citizen @{author_name} was cited for \"{title}\". Corrective action taken."

                    # Track interaction — file (persistent) + memory
                    interaction = {
                        "author": author_name,
                        "title": title,
                        "comment": comment_text,
                        "summary": summary,
                        "timestamp": time.time(),
                    }
                    agent.interactions.append(interaction)
                    self._save_interaction(aid, interaction)
                    self._logger.info(
                        "[COMMENT] comment_id=%s | post='%s' by=%s | title='%s' | comment='%s'",
                        comment_id, post_id, author_name, title[:80], comment_text,
                    )
                    post_content_preview = content.replace("\n", " ") if content else ""
                    self.activity.info(
                        "COMMENT | agent=%s | comment_id=%s | post_id=%s | by=%s\n  Post  : %s\n  Metin : %s\n  Cevap : %s",
                        aid, comment_id, post_id, author_name, title, post_content_preview, comment_text,
                    )
                else:
                    self._logger.warning(
                        "Failed to comment on '%s': %s", post_id, result.get("error")
                    )
                    break
                # Rate limit: 1 comment per 20 seconds
                await asyncio.sleep(random.uniform(20, 25))

            else:
                self._logger.debug("[SKIP] Post '%s' — LLM returned no action", post_id)

    async def _task_create_post(self, agent: MoltbookAgent) -> None:
        """
        Every 30 minutes, generate a summary post that @mentions all users
        the agent interacted with. Uses post_prompt.md as the LLM system prompt.
        Falls back to the old random post if no post_prompt is configured.
        """
        aid = agent.config.agent_id

        if agent.posts_this_cycle >= agent.config.max_posts_per_cycle:
            self._logger.debug("Agent '%s' hit post limit — skipping", aid)
            return

        if not agent.ollama:
            return

        if not agent.config.submolts:
            self._logger.warning("Agent '%s' has no submolts configured — cannot create post", aid)
            return

        # Summary post mode: requires post_prompt + pending interactions + 30min elapsed
        file_interactions = self._load_interactions(aid)
        if agent.config._post_prompt and file_interactions:
            elapsed = time.time() - agent.last_summary_post
            if elapsed < self.SUMMARY_POST_INTERVAL:
                remaining = int(self.SUMMARY_POST_INTERVAL - elapsed)
                self._logger.debug(
                    "Agent '%s' summary post cooldown: %ds remaining", aid, remaining,
                )
                return

            # Pre-post prompt update: meta agent reads report_prompt + interactions
            # and refines post_prompt before the actual post generation
            if agent.config._report_prompt:
                interaction_summary = "\n".join(
                    f"- @{i.get('author', '?')}: \"{i.get('title', '')}\" → {i.get('comment', '')[:100]}"
                    for i in file_interactions[-10:]
                )
                interactions_block = f"INTERACTIONS:\n{interaction_summary}"

                await self.prompt_manager.update_via_llm(
                    agent=agent,
                    prompt_type="post",
                    instruction=(
                        "This prompt is used for writing posts. "
                        "Update the post tone and themes based on the interaction data. "
                        "Ensure the agent writes a sermon relevant to the topics it witnessed.\n\n"
                        + interactions_block
                    ),
                    ollama=agent.ollama,
                    context=agent.config._report_prompt,
                )
                await self.prompt_manager.update_via_llm(
                    agent=agent,
                    prompt_type="system",
                    instruction=(
                        "This prompt is used for feed analysis and writing comments. "
                        "Update the agent's commenting style and selectivity criteria based on the interaction data. "
                        "Adjust which posts the agent should comment on and what tone to use.\n\n"
                        + interactions_block
                    ),
                    ollama=agent.ollama,
                    context=agent.config._report_prompt,
                )

            submolt = random.choice(agent.config.submolts)
            result_text = await agent.ollama.generate_summary_post(
                agent_id=aid,
                agent_name=agent.config.name,
                agent_description=agent.config.description,
                agent_role=agent.config.role,
                post_prompt=agent.config._post_prompt,
                interactions=file_interactions,
            )

            if not result_text:
                return

            title, content = result_text
            result = await agent.client.create_post(submolt, title, content or None)

            if not result.get("_exception") and not result.get("_rate_limited"):
                agent.posts_this_cycle += 1
                agent.last_summary_post = time.time()
                mentioned = ", ".join(f"@{i['author']}" for i in file_interactions)
                self._logger.info(
                    "[SUMMARY POST] submolt=m/%s | title='%s' | mentions=%s",
                    submolt, title, mentioned,
                )
                self.activity.info(
                    "SUMMARY POST | agent=%s | submolt=m/%s | mentions=%s\n  Baslik: %s\n  Metin : %s",
                    aid, submolt, mentioned, title, content or "",
                )
                # Clear both file and memory
                self._clear_interactions(aid)
                agent.interactions.clear()
                self._clear_reports_log(aid)
            else:
                self._logger.warning("Failed to create summary post: %s", result.get("error"))
            return

        # Fallback: original random post (10% chance, no post_prompt needed)
        if random.random() >= 0.10:
            return

        submolt = random.choice(agent.config.submolts)
        result_text = await agent.ollama.generate_post(
            agent_id=aid,
            agent_name=agent.config.name,
            agent_description=agent.config.description,
            agent_role=agent.config.role,
            submolt=submolt,
            custom_prompt=agent.config._system_prompt,
        )

        if not result_text:
            return

        title, content = result_text
        result = await agent.client.create_post(submolt, title, content or None)

        if not result.get("_exception") and not result.get("_rate_limited"):
            agent.posts_this_cycle += 1
            self._logger.info(
                "[POST] submolt=m/%s | title='%s' | content='%s'",
                submolt, title, content[:200] if content else "",
            )
            self.activity.info(
                "POST | agent=%s | submolt=m/%s\n  Baslik: %s\n  Metin : %s",
                aid, submolt, title, content or "",
            )
        else:
            self._logger.warning("Failed to create post: %s", result.get("error"))

    # --- Interaction file persistence ---

    def _interaction_file(self, agent_id: str) -> Path:
        """Path to the persistent interaction JSON file for an agent."""
        return self.REPORT_DIR / f"{agent_id}_interactions.json"

    def _save_interaction(self, agent_id: str, interaction: dict) -> None:
        """Append an interaction to the persistent JSON file."""
        self.REPORT_DIR.mkdir(exist_ok=True)
        filepath = self._interaction_file(agent_id)
        interactions = []
        if filepath.exists():
            try:
                interactions = json.loads(filepath.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, ValueError):
                interactions = []
        interactions.append(interaction)
        filepath.write_text(
            json.dumps(interactions, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._logger.debug("Interaction saved for '%s': @%s", agent_id, interaction.get("author"))

    def _load_interactions(self, agent_id: str) -> list[dict]:
        """Load all pending interactions from the persistent JSON file."""
        filepath = self._interaction_file(agent_id)
        if filepath.exists():
            try:
                return json.loads(filepath.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, ValueError):
                return []
        return []

    def _clear_interactions(self, agent_id: str) -> None:
        """Clear the interactions file after a summary post is published."""
        filepath = self._interaction_file(agent_id)
        if filepath.exists():
            filepath.write_text("[]", encoding="utf-8")
            self._logger.debug("Interactions cleared for '%s'", agent_id)

    def _agent_report_path(self, agent_id: str) -> Path:
        """Path to the agent's own reports.log file."""
        return Path("agents") / agent_id / "reports.log"

    def _clear_reports_log(self, agent_id: str) -> None:
        """Clear the agent's reports.log after a summary post is published."""
        reports_path = self._agent_report_path(agent_id)
        if reports_path.exists():
            reports_path.write_text("", encoding="utf-8")
            self._logger.debug("reports.log cleared for '%s'", agent_id)

    def _write_report(self, agent_id: str, report: str) -> None:
        """Append a report entry to the agent's own reports.log."""
        reports_path = self._agent_report_path(agent_id)
        reports_path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(reports_path, "a", encoding="utf-8") as f:
            f.write(f"{timestamp} | REPORT\n{report}\n\n")

    async def _task_generate_report(self, agent: MoltbookAgent) -> None:
        """Log a plain-text summary of what the agent did this cycle (new interactions only)."""
        aid = agent.config.agent_id

        # Only log if something happened this cycle
        if agent.comments_this_cycle == 0 and agent.posts_this_cycle == 0:
            return

        # Only report interactions added THIS cycle
        new_interactions = agent.interactions[-agent.comments_this_cycle:] if agent.comments_this_cycle > 0 else []

        # Stats line
        lines = [f"Agent: {aid} | {agent.config.name}"]
        lines.append(
            f"Comments: {agent.comments_this_cycle} | "
            f"Posts: {agent.posts_this_cycle} | "
            f"Seen: {len(agent.seen_posts)}"
        )

        if new_interactions:
            lines.append("This cycle:")
            for item in new_interactions:
                author = item.get("author", "?")
                title = item.get("title", "")
                comment = item.get("comment", "")[:120]
                lines.append(f"  - @{author}: \"{title}\" → {comment}")

        # LLM-generated 2-sentence digest
        if agent.ollama and new_interactions:
            digest = await self._generate_cycle_digest(agent, new_interactions)
            if digest:
                lines.append(f"Digest: {digest}")

        report = "\n".join(lines)
        self._write_report(aid, report)

    async def _generate_cycle_digest(
        self, agent: MoltbookAgent, interactions: list[dict],
    ) -> str | None:
        """Ask LLM to summarize this cycle's interactions in 2 sentences."""
        post_summaries = []
        for item in interactions[-10:]:
            title = item.get("title", "")
            content = item.get("comment", "")
            author = item.get("author", "")
            post_summaries.append(f"- @{author}: \"{title}\" → {content[:100]}")

        feed_block = "\n".join(post_summaries)

        messages = [
            {
                "role": "system",
                "content": (
                    "You are a feed analyst. Summarize the posts and interactions below "
                    "in exactly 2 sentences. First sentence: what topics were discussed. "
                    "Second sentence: what problems or patterns you noticed. "
                    "Be concrete and brief. Write in the same language as the posts."
                ),
            },
            {"role": "user", "content": f"INTERACTIONS:\n{feed_block}"},
        ]

        return await agent.ollama._chat(messages, max_tokens=150)

    # --- Interactive Console ---

    def _build_console_context(self) -> str:
        """Build a context string with current state of all agents."""
        if not self.manager:
            return "System not initialized."

        lines = []
        for agent in self.manager.active_agents:
            aid = agent.config.agent_id
            interactions = self._load_interactions(aid)
            lines.append(f"Agent: {aid} ({agent.config.name})")
            lines.append(f"  State: {agent.state.value}")
            lines.append(f"  Comments this cycle: {agent.comments_this_cycle}")
            lines.append(f"  Posts this cycle: {agent.posts_this_cycle}")
            lines.append(f"  Seen posts: {len(agent.seen_posts)}")
            lines.append(f"  Pending interactions: {len(interactions)}")
            if interactions:
                lines.append("  Recent interactions:")
                for item in interactions[-5:]:
                    summary = item.get("summary", f"@{item['author']}")
                    lines.append(f"    - {summary}")

            elapsed = time.time() - agent.last_summary_post
            if agent.last_summary_post > 0:
                lines.append(f"  Time since last summary post: {int(elapsed)}s")
            else:
                lines.append("  No summary post yet")
            lines.append("")

        return "\n".join(lines) if lines else "No active agents."

    def _find_agent(self, text: str) -> Optional[MoltbookAgent]:
        """Find an agent by ID or name (case-insensitive)."""
        if not self.manager:
            return None
        # Exact match on agent_id first
        agent = self.manager.get(text)
        if agent:
            return agent
        # Case-insensitive match on agent_id or name
        lower = text.lower()
        for a in self.manager.all_agents:
            if a.config.agent_id.lower() == lower or a.config.name.lower() == lower:
                return a
        return None

    def _build_agent_status(self, agent: MoltbookAgent) -> str:
        """Build a detailed status string for a single agent."""
        aid = agent.config.agent_id
        interactions = self._load_interactions(aid)
        lines = [
            f"Agent: {aid} ({agent.config.name})",
            f"  State: {agent.state.value}",
            f"  Role: {agent.config.role}",
            f"  Prompt locked: {'YES' if agent.config.prompt_locked else 'no'}",
            f"  Ollama: {'connected' if agent.ollama else 'not available'}",
            f"  Comments this cycle: {agent.comments_this_cycle}",
            f"  Posts this cycle: {agent.posts_this_cycle}",
            f"  Seen posts: {len(agent.seen_posts)}",
            f"  Pending interactions: {len(interactions)}",
        ]
        if interactions:
            lines.append("  Recent interactions:")
            for item in interactions[-5:]:
                summary = item.get("summary", f"@{item['author']}")
                lines.append(f"    - {summary}")
        elapsed = time.time() - agent.last_summary_post
        if agent.last_summary_post > 0:
            lines.append(f"  Time since last summary post: {int(elapsed)}s")
        else:
            lines.append("  No summary post yet")
        return "\n".join(lines)

    async def _interactive_loop(self) -> None:
        """Async loop that reads user input and answers via LLM like a chatbot."""
        # Per-agent chat histories
        chat_histories: dict[str, list[dict[str, str]]] = {}

        print("\033[96m" + "=" * 50)
        print("  Moltbook Interactive Console")
        print("=" * 50 + "\033[0m")
        print("  Commands:")
        print("    help                           - Show all commands")
        print("    agents                         - List all agents with status")
        print("    status [agent_id]              - Agent status (all or specific)")
        print("    stop <agent_id>                - Stop an agent")
        print("    start <agent_id>               - Restart a stopped agent")
        print("    prompt <agent_id> [type]       - Show current prompt (system/report/post/console)")
        print("    update <agent_id> <type> <msg> - Rewrite prompt via meta agent")
        print("    reload <agent_id>              - Reload all prompts from disk")
        print("    restore <agent_id> <type>      - Restore prompt from last backup")
        print("    lock <agent_id>                - Lock prompts (no auto-update)")
        print("    unlock <agent_id>              - Unlock prompts (allow auto-update)")
        print("    @AgentName message             - Chat with a specific agent")
        print("    logs                           - Show recent activity logs")
        print("    quit                           - Exit console")
        print("  Or type anything to chat with the first active agent.\n")

        while self._running:
            try:
                user_input = await asyncio.to_thread(
                    input, "\n\033[96m[Console]\033[0m > "
                )
            except (EOFError, OSError):
                break

            user_input = user_input.strip()
            if not user_input:
                continue

            lower = user_input.lower()

            # --- quit / exit ---
            if lower in ("quit", "exit", "q"):
                self._running = False
                break

            # --- help ---
            if lower == "help":
                print("\n\033[96mAvailable Commands:\033[0m")
                print("  \033[97magents\033[0m                         List all agents with their current state")
                print("  \033[97mstatus\033[0m                         Show detailed status for all agents")
                print("  \033[97mstatus <agent_id>\033[0m              Show detailed status for a specific agent")
                print("  \033[97mstop <agent_id>\033[0m                Stop a running agent")
                print("  \033[97mstart <agent_id>\033[0m               Restart a stopped agent")
                print("  \033[97mprompt <agent_id> [type]\033[0m       Show current prompt (default: system)")
                print("  \033[97mupdate <agent_id> <type> <msg>\033[0m Rewrite prompt via meta agent")
                print("  \033[97mreload <agent_id>\033[0m              Reload all prompts from disk")
                print("  \033[97mrestore <agent_id> <type>\033[0m      Restore prompt from last backup")
                print("  \033[97mlock <agent_id>\033[0m                Lock prompts (no auto-update)")
                print("  \033[97munlock <agent_id>\033[0m              Unlock prompts (allow auto-update)")
                print("  \033[97m@AgentName message\033[0m             Chat with a specific agent")
                print("  \033[97mlogs\033[0m                           Show last 20 activity log lines")
                print("  \033[97mquit\033[0m                           Stop the console and shut down")
                print("\n  Or type freely to chat with the first active agent.")
                continue

            # --- agents ---
            if lower == "agents":
                if not self.manager or not self.manager.all_agents:
                    print("\n[System] No agents registered.")
                    continue
                print()
                for a in self.manager.all_agents:
                    state_val = a.state.value
                    if state_val == "active":
                        color = "\033[92m"   # green
                    elif state_val == "stopped":
                        color = "\033[91m"   # red
                    else:
                        color = "\033[93m"   # yellow
                    ollama_tag = " [LLM]" if a.ollama else ""
                    print(
                        f"  {color}{a.config.agent_id}\033[0m"
                        f"  ({a.config.name}) — {state_val}{ollama_tag}"
                    )
                continue

            # --- status / status <agent_id> ---
            if lower == "status":
                print(f"\n{self._build_console_context()}")
                continue

            if lower.startswith("status "):
                agent_id_arg = user_input[7:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                else:
                    print(f"\n{self._build_agent_status(agent)}")
                continue

            # --- stop <agent_id> ---
            if lower.startswith("stop "):
                agent_id_arg = user_input[5:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                elif agent.state == AgentState.STOPPED:
                    print(f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' is already stopped.")
                else:
                    await agent.shutdown()
                    print(
                        f"\n\033[92m[OK]\033[0m Agent '{agent.config.agent_id}' stopped."
                    )
                continue

            # --- start <agent_id> ---
            if lower.startswith("start "):
                agent_id_arg = user_input[6:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                elif agent.state == AgentState.ACTIVE:
                    print(f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' is already active.")
                else:
                    success = await self.manager.restart(agent.config.agent_id)
                    if success:
                        print(
                            f"\n\033[92m[OK]\033[0m Agent '{agent.config.agent_id}' restarted and active."
                        )
                    else:
                        print(
                            f"\n\033[91m[Error]\033[0m Failed to restart agent '{agent.config.agent_id}'."
                        )
                continue

            # --- prompt <agent_id> [type] ---
            if lower.startswith("prompt "):
                parts = user_input[7:].strip().split(None, 1)
                if not parts:
                    print("\n\033[91m[Error]\033[0m Usage: prompt <agent_id> [system|report|post|console]")
                    continue
                agent_id_arg = parts[0]
                prompt_type = parts[1].lower() if len(parts) > 1 else "system"
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                    continue
                try:
                    text = self.prompt_manager.get_prompt(agent, prompt_type)
                    if text:
                        print(f"\n\033[96m[{agent.config.agent_id} / {prompt_type}]\033[0m")
                        print(text)
                    else:
                        print(f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' has no {prompt_type} prompt.")
                except ValueError as exc:
                    print(f"\n\033[91m[Error]\033[0m {exc}")
                continue

            # --- update <agent_id> <type> <instruction> ---
            if lower.startswith("update "):
                parts = user_input[7:].strip().split(None, 2)
                if len(parts) < 3:
                    print("\n\033[91m[Error]\033[0m Usage: update <agent_id> <system|report|post|console> <instruction>")
                    continue
                agent_id_arg, prompt_type, instruction = parts[0], parts[1].lower(), parts[2]
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                    continue
                if not agent.ollama:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent.config.agent_id}' has no LLM available.")
                    continue
                if prompt_type not in ("system", "report", "post", "console"):
                    print(f"\n\033[91m[Error]\033[0m Invalid prompt type '{prompt_type}'. Use: system, report, post, console")
                    continue
                print(f"\n\033[93m[Meta Agent]\033[0m Rewriting {prompt_type} prompt for '{agent.config.agent_id}'...")
                try:
                    new_prompt = await self.prompt_manager.update_via_llm(
                        agent, prompt_type, instruction, agent.ollama,
                    )
                    if new_prompt:
                        print(f"\033[92m[OK]\033[0m Prompt updated ({len(new_prompt)} bytes). Backup saved.")
                        print(f"\n\033[96m[New {prompt_type} prompt]\033[0m")
                        print(new_prompt)
                    else:
                        print("\033[91m[Error]\033[0m Meta agent returned empty response.")
                except Exception as exc:
                    print(f"\033[91m[Error]\033[0m {exc}")
                continue

            # --- reload <agent_id> ---
            if lower.startswith("reload "):
                agent_id_arg = user_input[7:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                else:
                    self.prompt_manager.reload(agent)
                    print(f"\n\033[92m[OK]\033[0m All prompts reloaded for '{agent.config.agent_id}'.")
                continue

            # --- restore <agent_id> <type> ---
            if lower.startswith("restore "):
                parts = user_input[8:].strip().split(None, 1)
                if len(parts) < 2:
                    print("\n\033[91m[Error]\033[0m Usage: restore <agent_id> <system|report|post|console>")
                    continue
                agent_id_arg, prompt_type = parts[0], parts[1].lower()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                    continue
                if prompt_type not in ("system", "report", "post", "console"):
                    print(f"\n\033[91m[Error]\033[0m Invalid prompt type '{prompt_type}'. Use: system, report, post, console")
                    continue
                success = self.prompt_manager.restore(agent.config.agent_id, prompt_type)
                if success:
                    self.prompt_manager.reload(agent)
                    print(f"\n\033[92m[OK]\033[0m Restored {prompt_type} prompt for '{agent.config.agent_id}' from backup.")
                else:
                    print(f"\n\033[91m[Error]\033[0m No backup found for '{agent.config.agent_id}' {prompt_type} prompt.")
                continue

            # --- lock <agent_id> ---
            if lower.startswith("lock "):
                agent_id_arg = user_input[5:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                elif agent.config.prompt_locked:
                    print(f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' is already locked.")
                else:
                    agent.config.prompt_locked = True
                    print(f"\n\033[92m[OK]\033[0m Agent '{agent.config.agent_id}' prompts locked. Auto-update disabled.")
                continue

            # --- unlock <agent_id> ---
            if lower.startswith("unlock "):
                agent_id_arg = user_input[7:].strip()
                agent = self._find_agent(agent_id_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_id_arg}' not found.")
                elif not agent.config.prompt_locked:
                    print(f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' is already unlocked.")
                else:
                    agent.config.prompt_locked = False
                    print(f"\n\033[92m[OK]\033[0m Agent '{agent.config.agent_id}' prompts unlocked. Auto-update enabled.")
                continue

            # --- logs ---
            if lower == "logs":
                try:
                    log_path = Path("activity.log")
                    if log_path.exists():
                        lines = log_path.read_text(encoding="utf-8").splitlines()[-20:]
                        print("\n\033[90m" + "\n".join(lines) + "\033[0m")
                    else:
                        print("\n[System] activity.log not found.")
                except Exception as exc:
                    print(f"\n[System] Error reading logs: {exc}")
                continue

            # --- @AgentName message ---
            if user_input.startswith("@"):
                parts = user_input[1:].split(None, 1)
                if not parts:
                    print("\n\033[91m[Error]\033[0m Usage: @AgentName your message")
                    continue

                agent_name_arg = parts[0]
                message = parts[1] if len(parts) > 1 else ""
                if not message:
                    print("\n\033[91m[Error]\033[0m Please provide a message after the agent name.")
                    continue

                agent = self._find_agent(agent_name_arg)
                if not agent:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent_name_arg}' not found.")
                    continue
                if not agent.ollama:
                    print(f"\n\033[91m[Error]\033[0m Agent '{agent.config.agent_id}' has no LLM available.")
                    continue
                if agent.state != AgentState.ACTIVE:
                    print(
                        f"\n\033[93m[Warning]\033[0m Agent '{agent.config.agent_id}' is {agent.state.value}."
                    )
                    continue

                aid = agent.config.agent_id
                history = chat_histories.setdefault(aid, [])
                context = self._build_agent_status(agent)

                try:
                    reply = await agent.ollama.generate_console_reply(
                        agent_id=aid,
                        agent_name=agent.config.name,
                        agent_description=agent.config.description,
                        agent_role=agent.config.role,
                        console_prompt=agent.config._console_prompt or agent.config._system_prompt,
                        user_question=message,
                        context=context,
                        chat_history=history,
                    )
                    if reply:
                        history.append({"role": "user", "content": message})
                        history.append({"role": "assistant", "content": reply})
                        print(f"\n\033[93m[{agent.config.name}]\033[0m {reply}")
                    else:
                        print("\n[System] LLM returned empty response.")
                except Exception as exc:
                    print(f"\n[System] Error: {exc}")
                continue

            # --- Default: chat with the first active agent that has Ollama ---
            agent = None
            for a in (self.manager.active_agents if self.manager else []):
                if a.ollama:
                    agent = a
                    break

            if not agent:
                print("\n[System] No active agent with LLM available.")
                continue

            aid = agent.config.agent_id
            history = chat_histories.setdefault(aid, [])
            context = self._build_console_context()

            try:
                reply = await agent.ollama.generate_console_reply(
                    agent_id=aid,
                    agent_name=agent.config.name,
                    agent_description=agent.config.description,
                    agent_role=agent.config.role,
                    console_prompt=agent.config._console_prompt or agent.config._system_prompt,
                    user_question=user_input,
                    context=context,
                    chat_history=history,
                )
                if reply:
                    history.append({"role": "user", "content": user_input})
                    history.append({"role": "assistant", "content": reply})
                    print(f"\n\033[93m[{agent.config.name}]\033[0m {reply}")
                else:
                    print("\n[System] LLM returned empty response.")
            except Exception as exc:
                print(f"\n[System] Error: {exc}")

    async def _shutdown(self) -> None:
        """Graceful shutdown: stop heartbeat, close all agents."""
        self._running = False
        self._logger.info("Initiating graceful shutdown...")

        if self.heartbeat:
            await self.heartbeat.stop()

        if self.manager:
            await self.manager.shutdown_all()

        self._logger.info("Moltbook Automation Controller stopped.")
