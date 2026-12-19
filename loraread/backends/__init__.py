"""Radio backends: one per mesh network. `base.RadioBackend` holds what they share."""
from __future__ import annotations

NETWORKS = ("meshtastic", "meshcore")
NETWORK_NAMES = {"meshtastic": "Meshtastic", "meshcore": "MeshCore"}
