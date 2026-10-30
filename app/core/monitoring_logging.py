"""Structured diagnostic events matching the shared Alloy/Loki field contract."""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.core.monitoring import SearchMonitoring


class MonitoringJsonFormatter(logging.Formatter):
    def __init__(self, monitoring: SearchMonitoring) -> None:
        super().__init__()
        self.environment = monitoring.settings.monitoring_environment or {
            "production": "prod",
            "development": "dev",
            "staging": "staging",
        }.get(
            monitoring.settings.app_env,
            monitoring.settings.app_env,
        )

        self.instance = monitoring.settings.monitoring_instance or "unknown"
        self.deployment_slot = monitoring.settings.deployment_slot or "unknown"

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "@timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": "search-engine",
            "environment": self.environment,
            "instance": self.instance,
            "deployment_slot": self.deployment_slot,
            "message": record.getMessage(),
        }
        for key in (
            "request_id",
            "flow",
            "stage",
            "failure_stage",
            "failure_reason",
            "outcome",
            "elapsed_ms",
            "error_type",
            "retry_attempt",
            "operation",
            "method",
            "route",
            "status",
            "response_bytes",
            "warning_codes",
            "runtime",
            "component",
            "setting",
            "value",
        ):
            value = getattr(record, key, None)
            if key == "request_id" and (
                not isinstance(value, str)
                or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value)
            ):
                continue
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)


class QuietStreamHandler(logging.StreamHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # Do not expose the record or fail a search if stdout is unavailable.
        pass


class QuietRotatingFileHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # Disk/collector failure must not change search results.
        pass


def start_monitoring_logging(monitoring: SearchMonitoring) -> None:
    if not monitoring.settings.monitoring_json_logs:
        return
    formatter = MonitoringJsonFormatter(monitoring)
    handlers: list[logging.Handler] = [QuietStreamHandler(sys.stdout)]
    if monitoring.settings.monitoring_log_file:
        path = Path(monitoring.settings.monitoring_log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            QuietRotatingFileHandler(
                path,
                maxBytes=10 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
        )
    for handler in handlers:
        handler.setFormatter(formatter)
        monitoring.logger.addHandler(handler)
