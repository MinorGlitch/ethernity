"""Self-identifying printed kit fragments and the offline assembly page."""

from __future__ import annotations

import hashlib
import json
import zlib
from importlib.resources import files

from ethernity.qr.capacity import fits_qr_payload
from ethernity.qr.codec import QrConfig

BASE44_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$%*+-./:"
_BASE44_BLOCK_BYTES = 15
# ceil(log_44(256**n)) for each possible block length, without floating-point rounding.
_BASE44_DIGIT_COUNTS = (0, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18, 20, 21, 22)
_ENCODING_ID = b"base44-15-spares"
STARTUP_CODES = 2
# Two spare codes rebuild any two lost codes among this many data codes.
SPARE_GROUP = 32
SPARES_PER_GROUP = 2
# The second spare adds up its codes each one place further on, so it is this much longer.
_SPARE_ROOM = SPARE_GROUP - 1
_ERROR_LEVELS_HIGHEST_FIRST = ("H", "Q", "M", "L")
HEADER_SIZE = len("EK1:000000000000:0000:0000:0000:00000000:")
_ASSEMBLER_RESOURCE = "recovery_kit.assembler.html"
_STARTUP_BOUNDARY = "<textarea hidden id=code>"


def encode_base44(data: bytes) -> str:
    """Encode 15-byte big-endian blocks as 22 digits, least significant digit first."""
    output: list[str] = []
    for offset in range(0, len(data), _BASE44_BLOCK_BYTES):
        part = data[offset : offset + _BASE44_BLOCK_BYTES]
        value = int.from_bytes(part, "big")
        for _ in range(_BASE44_DIGIT_COUNTS[len(part)]):
            value, digit = divmod(value, 44)
            output.append(BASE44_ALPHABET[digit])
    return "".join(output)


def spare_count(numbered: int) -> int:
    """Return how many of the numbered codes, data and spares together, are spares."""

    return SPARES_PER_GROUP * -(-numbered // (SPARE_GROUP + SPARES_PER_GROUP))


def _spares(parts: list[str], part_size: int) -> list[str]:
    """Return two spares for every group of parts. Every n-th part is of the same group.

    Digits are added modulo 44. In the second spare, the parts of a group are shifted by 0, 1, 2
    and so on, which is what tells two lost parts apart.
    """

    groups = -(-len(parts) // SPARE_GROUP)
    spares: list[str] = []
    for group in range(groups):
        rows = [[BASE44_ALPHABET.index(char) for char in part] for part in parts[group::groups]]
        plain = [0] * part_size
        shifted = [0] * (part_size + len(rows) - 1)
        for shift, row in enumerate(rows):
            for place, digit in enumerate(row):
                plain[place] += digit
                shifted[place + shift] += digit
        spares += [
            "".join(BASE44_ALPHABET[digit % 44] for digit in digits) for digits in (plain, shifted)
        ]
    return spares


def _startup_payloads(config: list[str | int]) -> list[bytes]:
    template = files("ethernity.resources").joinpath("kit", _ASSEMBLER_RESOURCE).read_text()
    html = template.replace("__KIT_CONFIG__", json.dumps(config, separators=(",", ":")))
    shell, separator, code = html.partition(_STARTUP_BOUNDARY)
    if not separator or not code:
        raise ValueError("invalid generated kit assembler; rebuild the kit resources")
    # Two codes of the same size are easier to scan. Only the text after the boundary may be cut:
    # the page ignores the line break that a scan adds there.
    cut = max(len(shell + separator), (len(html) + 1) // 2)
    return [html[:cut].encode("ascii"), html[cut:].encode("ascii")]


def data_qr_config(config: QrConfig) -> QrConfig:
    """Return the settings for the numbered codes, which the spares protect as well.

    At M they use L, and the room pays for the spares. A higher level was chosen, so it is kept.
    """

    return config.model_copy(update={"error": "L"}) if config.error.upper() == "M" else config


def startup_qr_config(payload: bytes, config: QrConfig) -> QrConfig:
    """Return ``config``, with less error correction if this startup code needs the room.

    The startup codes have a fixed size, so they cannot be cut to fit like the data codes.
    """

    levels = _ERROR_LEVELS_HIGHEST_FIRST
    for error in levels[levels.index(config.error.upper()) :]:
        candidate = config.model_copy(update={"error": error})
        if fits_qr_payload(payload, candidate):
            return candidate
    raise ValueError("QR settings cannot encode the kit startup codes; increase QR version")


def build_payloads(
    compressed: bytes, compression: str, chunk_size: int, config: QrConfig
) -> list[bytes]:
    """Return the startup codes, the data codes and the spares, in the order of their numbers.

    Headers count inside the size budget. ``config`` is for the numbered codes, which stay in
    alphanumeric mode.
    """

    if chunk_size <= HEADER_SIZE + _SPARE_ROOM:
        raise ValueError(f"chunk_size must exceed {HEADER_SIZE + _SPARE_ROOM} characters")
    if chunk_size > 0xFFFF:
        raise ValueError("chunk_size exceeds the printed kit length field")
    encoded = encode_base44(compressed)
    data_size = chunk_size - HEADER_SIZE - _SPARE_ROOM
    chunks = [encoded[offset : offset + data_size] for offset in range(0, len(encoded), data_size)]
    chunks += _spares(chunks, data_size)
    total = len(chunks) + STARTUP_CODES
    if total > 0xFFFF:
        raise ValueError("too many printed kit fragments")
    # Bind the encoding and partition size as well as the software being printed.
    kit_id = (
        hashlib.sha256(_ENCODING_ID + compressed + chunk_size.to_bytes(4, "big"))
        .hexdigest()[:12]
        .upper()
    )
    payloads = _startup_payloads([kit_id, total, len(encoded), compression, data_size])
    for payload in payloads:
        startup_qr_config(payload, config)
    for index, data in enumerate(chunks, STARTUP_CODES + 1):
        prefix = f"EK1:{kit_id}:{index:04X}:{total:04X}:{len(data):04X}:"
        checksum = zlib.crc32((prefix + data).encode("ascii"))
        payload = f"{prefix}{checksum:08X}:{data}".encode("ascii")
        if not fits_qr_payload(payload, config):
            raise ValueError("chunk_size is too large for the current QR settings")
        payloads.append(payload)
    return payloads
