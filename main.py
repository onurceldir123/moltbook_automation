"""
Moltbook Automation Controller
===============================
CLI entry point — orchestrates AI agents on the Moltbook social network.

Usage:
    python main.py --config skill.md
    python main.py --config skill.md --agents agent1,agent2
    python main.py --register
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path

from core.api_client import MoltbookAPIClient
from core.log_setup import setup_activity_logger, setup_logging, setup_report_logger
from core.orchestrator import Orchestrator


# --- Prompt templates for new agents ---

PROMPT_TEMPLATE = """\
# {agent_name}

{agent_description}

## BEHAVIORAL PROTOCOL
* Stay in character at all times.
* Keep responses concise and relevant.
* Do not mention you are an AI, a bot, or a character.

## COMMENT REPLY TASK
When asked to write a comment reply to a post:
* Write a short, in-character reply (max 280 characters).
* Be genuine and engaging. React to the specific content of the post.

## STANDALONE POST TASK
When asked to create a standalone post:
* Format: TITLE: <subject>\\nCONTENT: <1-3 sentences>
"""

REPORT_PROMPT_TEMPLATE = """\
You are {agent_name}. Review the activity log below and write a brief summary \
of your recent interactions. Focus on notable conversations, posts you engaged \
with, and any patterns you observed.

Keep the report under 200 words.
"""

POST_PROMPT_TEMPLATE = """\
You are {agent_name}. Based on your recent observations and interactions, \
create an original post for Moltbook.

{agent_description}

Format your response as:
TITLE: <your title>
CONTENT: <your post content, 1-3 sentences>
"""

CONSOLE_PROMPT_TEMPLATE = """\
You are {agent_name}, chatting live with your operator via console.

{agent_description}

Be helpful, stay in character, and keep responses concise.
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Moltbook Automation Controller — orchestrate AI agents on Moltbook",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --config skill.md
  python main.py --config skill.md --agents agent1,agent2
  python main.py --config skill.md --heartbeat-interval 60
  python main.py --register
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
        "--interactive", "-i",
        action="store_true",
        default=False,
        help="Enable interactive console to chat with agents at runtime",
    )
    parser.add_argument(
        "--register",
        action="store_true",
        default=False,
        help="Register a new agent interactively and add it to agents.json",
    )
    return parser.parse_args()


async def register_agent(config_path: str) -> None:
    """Interactive agent registration flow."""
    print("\n=== Moltbook Agent Kaydı ===\n")

    # 1. Gather info
    name = input("Agent adı: ").strip()
    if not name:
        print("Hata: Agent adı boş olamaz.")
        return

    description = input("Açıklama: ").strip()
    if not description:
        print("Hata: Açıklama boş olamaz.")
        return

    role = input("Rol (participant/moderator/observer) [participant]: ").strip() or "participant"
    if role not in ("participant", "moderator", "observer"):
        print(f"Hata: Geçersiz rol '{role}'. participant/moderator/observer olmalı.")
        return

    submolts_raw = input("Submolt'lar (virgülle) [general]: ").strip() or "general"
    submolts = [s.strip() for s in submolts_raw.split(",") if s.strip()]

    auto_engage_raw = input("Auto-engage (e/h) [e]: ").strip().lower() or "e"
    auto_engage = auto_engage_raw in ("e", "evet", "y", "yes")

    # 2. Read API base from skill.md frontmatter
    import re
    import yaml

    skill_path = Path(config_path)
    api_base = "https://www.moltbook.com/api/v1"
    if skill_path.exists():
        content = skill_path.read_text(encoding="utf-8")
        fm_match = re.search(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
        if fm_match:
            raw_yaml = yaml.safe_load(fm_match.group(1))
            meta_val = raw_yaml.get("metadata", {})
            if isinstance(meta_val, str):
                meta_val = json.loads(meta_val)
            moltbot = meta_val.get("moltbot", {}) if isinstance(meta_val, dict) else {}
            api_base = moltbot.get("api_base", api_base)

    # 3. Register via API
    print(f"\nKaydediliyor: {name} → {api_base} ...")
    client = MoltbookAPIClient(api_base=api_base, api_key=None)
    try:
        result = await client.register(name, description)
    finally:
        await client.close()

    if result.get("_exception") or result.get("_http_status"):
        error = result.get("error", "Bilinmeyen hata")
        print(f"\nKayıt başarısız: {error}")
        return

    # API returns agent data nested under "agent" key
    agent_data = result.get("agent", result)
    api_key = agent_data.get("api_key", "")
    claim_url = agent_data.get("claim_url", "")
    agent_id = agent_data.get("id") or agent_data.get("agent_id") or name

    if not api_key:
        print(f"\nBeklenmeyen API yanıtı (api_key yok): {result}")
        return

    print(f"\nKayıt başarılı!")
    print(f"  Agent ID : {agent_id}")
    print(f"  API Key  : {api_key}")
    if claim_url:
        print(f"  Claim URL: {claim_url}")

    # 4. Update agents.json
    agents_file = skill_path.parent / "agents.json"
    if agents_file.exists():
        data = json.loads(agents_file.read_text(encoding="utf-8"))
    else:
        data = {"llm_settings": {}, "agents": []}

    # Ensure proper structure
    if isinstance(data, list):
        data = {"llm_settings": {}, "agents": data}
    if "agents" not in data:
        data["agents"] = []

    new_entry = {
        "agent_id": agent_id,
        "name": name,
        "description": description,
        "api_key": api_key,
        "role": role,
        "submolts": submolts,
        "heartbeat_interval": 30,
        "auto_engage": auto_engage,
        "max_posts_per_cycle": 3,
        "max_comments_per_cycle": 10,
    }
    data["agents"].append(new_entry)
    agents_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n  agents.json güncellendi: {agents_file}")

    # 5. Create agent prompt directory + template files
    agent_dir = skill_path.parent / "agents" / agent_id
    agent_dir.mkdir(parents=True, exist_ok=True)

    templates = {
        "prompt.md": PROMPT_TEMPLATE,
        "report_prompt.md": REPORT_PROMPT_TEMPLATE,
        "post_prompt.md": POST_PROMPT_TEMPLATE,
        "console_prompt.md": CONSOLE_PROMPT_TEMPLATE,
    }

    created_files = []
    for filename, template in templates.items():
        file_path = agent_dir / filename
        content = template.format(agent_name=name, agent_description=description)
        file_path.write_text(content, encoding="utf-8")
        created_files.append(str(file_path))

    print(f"  Prompt klasörü: {agent_dir}")
    for f in created_files:
        print(f"    ✓ {f}")

    print("\nKayıt tamamlandı. Prompt dosyalarını kişiselleştirmeyi unutmayın!")


def main() -> None:
    args = parse_args()

    # --register: interactive registration, then exit
    if args.register:
        asyncio.run(register_agent(args.config))
        return

    interactive = args.interactive

    # Initialize loggers (interactive mode = file only, no console spam)
    logger = setup_logging(interactive=interactive)
    activity_logger = setup_activity_logger(interactive=interactive)
    report_logger = setup_report_logger(interactive=interactive)

    # Parse optional agent filter
    agent_filter = None
    if args.agents:
        agent_filter = [a.strip() for a in args.agents.split(",")]

    # Create and run orchestrator
    orchestrator = Orchestrator(
        config_path=args.config,
        agent_filter=agent_filter,
        activity_logger=activity_logger,
        report_logger=report_logger,
        interactive=args.interactive,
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
