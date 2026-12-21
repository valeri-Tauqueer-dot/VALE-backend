"""
VALE UNITY — Gateways (blueprint sections 3.7 and 3.9)

Thin, contract-enforcing access to supporting systems that may not exist yet.
A gateway never fabricates an answer: with no provider connected it says so.
"""

from .supporting_gateways import MCVLIntegrationAdapter, MemoryKnowledgeGateway

__all__ = ["MCVLIntegrationAdapter", "MemoryKnowledgeGateway"]
