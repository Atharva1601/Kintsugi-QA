"""Pluggable alert sinks and Slack Socket Mode / Block Kit integration."""

from kintsugi_qa.alerts.models import AlertSink, IncidentAlert, MemoryAlertSink
from kintsugi_qa.alerts.slack import (
    SlackAlertSink,
    build_slack_blocks,
    is_authorized_approver,
)
from kintsugi_qa.alerts.socket_listener import SlackApprovalBridge

__all__ = [
    "AlertSink",
    "IncidentAlert",
    "MemoryAlertSink",
    "SlackAlertSink",
    "SlackApprovalBridge",
    "build_slack_blocks",
    "is_authorized_approver",
]
