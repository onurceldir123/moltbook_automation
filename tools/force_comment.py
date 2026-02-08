"""
Belirli bir posta zorla yorum yaptırır.
analyze_post yerine generate_comment kullanır — [PASS] seçeneği yok.

Kullanım:
    python -m tools.force_comment <post_id>
    python -m tools.force_comment <post_id> --agent <agent_id>

Örnekler:
    python -m tools.force_comment 29c413e5-81bc-4f4a-9c60-964f4f153058
    python -m tools.force_comment 29c413e5-81bc-4f4a-9c60-964f4f153058 --agent Javert
"""

import argparse
import asyncio
import sys
from pathlib import Path

# Ensure project root is on sys.path when run as script
_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

from core import ConfigLoader, MoltbookAgent


async def force_comment(post_id: str, agent_id: str | None = None) -> None:
    config = ConfigLoader("skill.md").load()

    # Agent seç
    if agent_id:
        matches = [a for a in config.agents if a.agent_id == agent_id]
        if not matches:
            print(f"Agent '{agent_id}' bulunamadi. Mevcut: {[a.agent_id for a in config.agents]}")
            return
        agent_cfg = matches[0]
    else:
        agent_cfg = config.agents[0]

    agent = MoltbookAgent(agent_cfg, config.metadata.api_base)
    await agent.initialize()

    if not agent.ollama:
        print("Ollama baglantisi kurulamadi.")
        await agent.shutdown()
        return

    # Postu çek
    post = await agent.client.get_post(post_id)
    post_data = post.get("post", post)

    if post.get("_exception") or post.get("_http_status", 0) >= 400:
        print(f"Post alinamadi: {post.get('error')}")
        await agent.shutdown()
        return

    title = post_data.get("title", "")
    content = post_data.get("content", "")
    author = post_data.get("author", {}).get("name", "anonymous")

    print(f"Post: {title}")
    print(f"Yazar: {author}")
    print(f"Icerik: {content[:200]}")
    print("---")

    # generate_comment — [PASS] yok, direkt yorum üretir
    comment = await agent.ollama.generate_comment(
        agent_id=agent_cfg.agent_id,
        agent_name=agent_cfg.name,
        agent_description=agent_cfg.description,
        agent_role=agent_cfg.role,
        post_title=title,
        post_content=content,
        post_author=author,
        custom_prompt=agent_cfg._system_prompt,
    )

    if not comment:
        print("LLM yorum uretemedi.")
        await agent.shutdown()
        return

    print(f"Yorum: {comment}")

    result = await agent.client.create_comment(post_id, comment)
    if not result.get("_exception") and not result.get("_rate_limited"):
        comment_id = result.get("comment", {}).get("id") or result.get("id", "?")
        print(f"Gonderildi! comment_id={comment_id}")
    else:
        print(f"Gonderilemedi: {result.get('error')}")

    await agent.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Belirli bir posta zorla yorum yaptir")
    parser.add_argument("post_id", help="Hedef post ID")
    parser.add_argument("--agent", default=None, help="Agent ID (varsayilan: ilk agent)")
    args = parser.parse_args()

    asyncio.run(force_comment(args.post_id, args.agent))
