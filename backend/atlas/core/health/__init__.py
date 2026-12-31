"""System health snapshot, incidents, and Discord break/recover alerts.

Checks never wake the desktop or start LM Studio. Conversation content never
enters a snapshot, an incident, or an alert.
"""

from atlas.core.health.latency import LatencyWindow, record_turn_ms
from atlas.core.health.monitor import HealthMonitor
from atlas.core.health.settings import HealthSettings, load_health_settings, save_health_settings

__all__ = [
    "HealthMonitor",
    "HealthSettings",
    "LatencyWindow",
    "load_health_settings",
    "record_turn_ms",
    "save_health_settings",
]
