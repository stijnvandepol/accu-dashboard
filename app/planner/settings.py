"""The one place where adjusted settings are written, with a log of who changed what and why."""

from __future__ import annotations

from typing import Any

from .shadow import KvRead, KvWrite
from .timeutil import format_minute

CONFIG_KEY = 'config'
LOG_KEY = 'config_log'
LOG_ENTRIES = 200


def write_config(
    con: Any, kv_read: KvRead, kv_write: KvWrite, values: dict[str, Any], who: str, why: str | None, now_ms: int
) -> dict[str, Any]:
    """Merges `values` into the adjusted settings (other settings stay as they are) and logs the changes.
    `who`: 'weekcontrole', 'Claude', 'handmatig' or 'setup'."""
    current = kv_read(con, CONFIG_KEY)[0]
    current = current if isinstance(current, dict) else {}
    merged = {**current, **values}
    changes = {
        key: {'oud': current.get(key), 'nieuw': value}
        for key, value in values.items()
        if key not in ('t', 'bron', 'dagFactor') and current.get(key) != value
    }
    kv_write(con, CONFIG_KEY, merged)
    if changes:
        log = kv_read(con, LOG_KEY)[0]
        log = log if isinstance(log, list) else []
        log.append({'t': format_minute(now_ms) + ':00Z', 'wie': who, 'waarom': why, 'wijzigingen': changes})
        kv_write(con, LOG_KEY, log[-LOG_ENTRIES:])
    return merged
