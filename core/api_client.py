"""Async HTTP client for the Moltbook API."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp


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
