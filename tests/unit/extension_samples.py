"""What the tests about extensions have in common."""

from __future__ import annotations

from ethernity.formats.extension_constants import CHUNK_ALGORITHM_FASTCDC
from ethernity.formats.extension_document import ExtensionChunkingProfile

# Written out: the places where data is cut must not move when the default of the app does.
CHUNKING = ExtensionChunkingProfile(
    algorithm_id=CHUNK_ALGORITHM_FASTCDC,
    target_size=16 * 1024,
    min_size=4 * 1024,
    max_size=64 * 1024,
)
