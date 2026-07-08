"""
alerting.py — Send webhook alerts to Slack, Teams, or generic JSON endpoints.

Called automatically on backup failure, restore verify failure, or health report
critical findings. Also supports a daily digest mode.
"""
import json
import logging
import urllib.request
import urllib.error
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


def send_webhook(
    webhook_url: str,
    title: str,
    message: str,
    status: str,          # 'success', 'failure', 'warning'
    db_name: str,
    details: Optional[dict] = None,
):
    """
    Send a JSON payload to the configured webhook URL.
    Auto-detects Slack vs generic endpoint based on URL pattern.
    """
    if not webhook_url:
        logger.debug("No webhook URL configured — skipping alert.")
        return

    icon = {"success": "✅", "failure": "🔴", "warning": "⚠️"}.get(status, "ℹ️")
    timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")

    if "hooks.slack.com" in webhook_url:
        payload = _build_slack_payload(icon, title, message, db_name, timestamp, status, details)
    else:
        payload = _build_generic_payload(icon, title, message, db_name, timestamp, status, details)

    _post(webhook_url, payload)


def _build_slack_payload(icon, title, message, db_name, timestamp, status, details) -> dict:
    color = {"success": "#36a64f", "failure": "#cc0000", "warning": "#ff9900"}.get(status, "#888")
    fields = [
        {"title": "Database", "value": db_name, "short": True},
        {"title": "Status", "value": f"{icon} {status.upper()}", "short": True},
        {"title": "Timestamp", "value": timestamp, "short": False},
    ]
    if details:
        for k, v in details.items():
            fields.append({"title": k, "value": str(v), "short": True})

    return {
        "attachments": [
            {
                "color": color,
                "title": f"{icon} DB-Sentinel: {title}",
                "text": message,
                "fields": fields,
                "footer": "DB-Sentinel",
                "ts": int(datetime.utcnow().timestamp()),
            }
        ]
    }


def _build_generic_payload(icon, title, message, db_name, timestamp, status, details) -> dict:
    return {
        "source": "db-sentinel",
        "title": f"{icon} {title}",
        "message": message,
        "db_name": db_name,
        "status": status,
        "timestamp": timestamp,
        "details": details or {},
    }


def _post(url: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            logger.info(f"Webhook delivered: HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        logger.warning(f"Webhook HTTP error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        logger.warning(f"Webhook connection error: {e.reason}")
