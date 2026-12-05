"""Slack Block Kit incident card builder, screenshot uploader, and approver check."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from slack_sdk import WebClient

from kintsugi_qa.alerts.models import IncidentAlert
from kintsugi_qa.config import SlackAlertConfig


# Return True only if user_id is in the configured Slack approver allowlist (PRD ALT-4).
def is_authorized_approver(user_id: str, authorized_user_ids: list[str]) -> bool:
    return bool(user_id.strip()) and user_id.strip() in set(authorized_user_ids)


# Build a concise Slack Block Kit incident card with optional Approve/Reject/Evidence buttons.
def build_slack_blocks(alert: IncidentAlert) -> list[dict[str, Any]]:
    badge = "🚨 CRITICAL" if alert.severity == "critical" else "⚠️ WARNING"
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{badge} | Incident #{alert.incident_id} ({alert.app})"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Check / Journey:*\n`{alert.check_name}`"},
                {"type": "mrkdwn", "text": f"*Signal:*\n`{alert.signal_type}`"},
            ],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Summary:*\n{alert.summary}"},
        },
    ]

    if alert.probable_cause:
        conf = f" _(confidence: {alert.confidence:.0%})_" if alert.confidence is not None else ""
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Probable Cause:*{conf}\n{alert.probable_cause}"},
            }
        )

    if alert.evidence_summary:
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"*Evidence:* {alert.evidence_summary}"}],
            }
        )

    if alert.proposed_action:
        inc_val = str(alert.incident_id)
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Proposed Fix:* `{alert.proposed_action}` _(reversible T1)_"},
            }
        )
        blocks.append(
            {
                "type": "actions",
                "block_id": f"incident_actions_{inc_val}",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "style": "primary",
                        "action_id": "incident_approve",
                        "value": inc_val,
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "style": "danger",
                        "action_id": "incident_reject",
                        "value": inc_val,
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Show Evidence"},
                        "action_id": "incident_evidence",
                        "value": inc_val,
                    },
                ],
            }
        )

    return blocks


class SlackAlertSink:
    """Sends Slack Block Kit incident alerts and uploads failure screenshots in-thread."""

    # Initialize Slack sink from SlackAlertConfig or an injected WebClient (for tests).
    def __init__(
        self,
        config: SlackAlertConfig,
        *,
        client: Any | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.channel_id = config.channel_id
        if client is not None:
            self._client = client
            return
        source = os.environ if env is None else env
        token = source.get(config.bot_token_env, "").strip()
        if not token:
            raise ValueError(f"Missing Slack bot token in env var '{config.bot_token_env}'.")
        self._client = WebClient(token=token)

    # Post the Block Kit card and upload any failure screenshot into the alert thread.
    async def send_alert(self, alert: IncidentAlert) -> str | None:
        fallback = f"Incident #{alert.incident_id} ({alert.app}): {alert.summary}"
        resp = await asyncio.to_thread(
            self._client.chat_postMessage,
            channel=self.channel_id,
            text=fallback,
            blocks=build_slack_blocks(alert),
        )
        thread_ts: str | None = resp.get("ts")

        if alert.screenshot_path and Path(alert.screenshot_path).is_file():
            await asyncio.to_thread(
                self._client.files_upload_v2,
                channel=self.channel_id,
                thread_ts=thread_ts,
                file=alert.screenshot_path,
                title=f"Incident #{alert.incident_id} — {alert.check_name}",
            )
        return thread_ts

    # Post a recovery or escalation message in the incident's Slack thread.
    async def send_resolution(
        self,
        incident_id: int,
        message: str,
        thread_id: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._client.chat_postMessage,
            channel=self.channel_id,
            thread_ts=thread_id,
            text=f"Incident #{incident_id}: {message}",
        )
