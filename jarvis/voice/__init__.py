"""Phase 2 — the voice loop.

`protocol` is the wire format; `daemon` is the brain behind it. The
microphone and the speaker live outside Python entirely, in a macOS app
under macos/ that connects as a client.
"""

from .daemon import VoiceDaemon
from .protocol import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION

__all__ = ["VoiceDaemon", "DEFAULT_HOST", "DEFAULT_PORT", "PROTOCOL_VERSION"]
