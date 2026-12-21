"""
VALE UNITY — Integration Monitor package (blueprint sections 3.6, 12, 13)

Gives VISIBILITY into integration health. Operational incident authority stays
with SUPERVISOR: this package reports and hands over, it does not recover.
"""

from .integration_monitor import IntegrationMonitor

__all__ = ["IntegrationMonitor"]
