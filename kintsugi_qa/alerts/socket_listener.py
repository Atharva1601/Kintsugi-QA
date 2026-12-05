"""Slack Socket Mode listener routing Approve/Reject button clicks into IncidentOrchestrator."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine
from typing import Any

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from kintsugi_qa.config import SlackAlertConfig

ResumeHandler = Callable[[int, str, str], Coroutine[Any, Any, Any]]


class SlackApprovalBridge:
    """Listens for Block Kit button actions over Slack Socket Mode (no ngrok required)."""

    # Initialize Bolt App and bind Approve / Reject action callbacks to `on_decision`.
    def __init__(
        self,
        config: SlackAlertConfig,
        on_decision: ResumeHandler,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        bot_token = os.environ.get(config.bot_token_env, "").strip()
        app_token = os.environ.get(config.app_token_env, "").strip()
        if not bot_token or not app_token:
            raise ValueError("Both SLACK_BOT_TOKEN and SLACK_APP_TOKEN must be set for Socket Mode.")
        self._app_token = app_token
        self._loop = loop
        self.bolt = App(token=bot_token)
        self._handler: SocketModeHandler | None = None

        # Dispatch an interactive button click onto the asyncio event loop.
        def _dispatch(body: dict[str, Any], decision: str, ack: Any) -> None:
            ack()
            user_id = str(body.get("user", {}).get("id", ""))
            inc_id = int(body["actions"][0]["value"])
            target_loop = self._loop or asyncio.get_event_loop()
            asyncio.run_coroutine_threadsafe(on_decision(inc_id, decision, user_id), target_loop)

        # Handle green Approve button clicks.
        @self.bolt.action("incident_approve")
        def _on_approve(ack: Any, body: dict[str, Any]) -> None:
            _dispatch(body, "approved", ack)

        # Handle red Reject button clicks.
        @self.bolt.action("incident_reject")
        def _on_reject(ack: Any, body: dict[str, Any]) -> None:
            _dispatch(body, "rejected", ack)

        # Acknowledge Show Evidence button clicks.
        @self.bolt.action("incident_evidence")
        def _on_evidence(ack: Any) -> None:
            ack()

    # Start the outbound Socket Mode WebSocket connection in a background daemon thread.
    def start(self) -> None:
        self._handler = SocketModeHandler(self.bolt, self._app_token)
        self._handler.connect()

    # Close the Socket Mode WebSocket connection cleanly.
    def close(self) -> None:
        if self._handler is not None:
            self._handler.close()
