"""
Milestone 3 — Knowledge & Document Agent Integration Layer
========================================================
Exposes the fail-closed context bridge, lossless response adapter, and
deterministic ``KnowledgeDocumentAgent`` implementing ``BaseAgent``.
"""

from abdelrahman.milestone_3.context_bridge import (
    BridgeResolution,
    ContextBridge,
    FailClosedAuthProvider,
    TrustedAuthProvider,
)
from abdelrahman.milestone_3.knowledge_agent import KnowledgeDocumentAgent
from abdelrahman.milestone_3.response_adapter import adapt_tool_response

__all__ = [
    "BridgeResolution",
    "ContextBridge",
    "FailClosedAuthProvider",
    "KnowledgeDocumentAgent",
    "TrustedAuthProvider",
    "adapt_tool_response",
]
