"""
VALE COGNITIVE — Supporting Cognitive Systems (blueprint reference 1.0).

One module per blueprint section, so the architecture document and the code
can be read side by side:

    contracts   section 5    shared contracts and data discipline
    fabric      section 3.1  Cognitive Fabric
    state       section 3.2  Shared Cognitive State
    events      section 3.3  Event Bus
    routing     section 3.4  Routing System
    memory      section 3.5  Memory System
    knowledge   section 3.6  Knowledge System
    reasoning   section 3.7  Reasoning System
    mcvl        section 3.8  MCVL (Multi-layered Cognitive Verification Layer)
    evolution   section 3.9  Evolution System

Unity Cell Fabric (section 3.10) is a PROPOSAL in the blueprint and is
deliberately NOT implemented here; it is reported as proposed/inactive.

Everything in this package is plain Python (standard library only) and is
thread-safe where state is shared.
"""

from .contracts import CONTRACT_VERSION, SYSTEM_VERSION

__all__ = ["CONTRACT_VERSION", "SYSTEM_VERSION"]
