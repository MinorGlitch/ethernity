"""File formats shared by the released backup fixtures and live compatibility checks."""

from __future__ import annotations

import hashlib
import struct
import tomllib
from pathlib import Path

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import Frame, decode_frame, encode_frame
from ethernity.encoding.qr_payloads import decode_qr_payload

_BINARY_PAYLOADS_MAGIC = b"EQPB"
_BINARY_PAYLOADS_VERSION = 1


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def directory_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): sha256_file(path)
        for path in directory.rglob("*")
        if path.is_file()
    }


def profile_config_path(workspace: Path, qr_payload_codec: str) -> Path:
    config_text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace(
        '\nqr_payload_codec = "raw" # required: raw | base64',
        f'\nqr_payload_codec = "{qr_payload_codec}" # required: raw | base64',
        1,
    )
    configured_codec = tomllib.loads(config_text)["defaults"]["backup"]["qr_payload_codec"]
    if configured_codec != qr_payload_codec:
        raise AssertionError(f"failed to configure QR payload codec: {qr_payload_codec}")
    path = workspace / f"config-{qr_payload_codec}.toml"
    path.write_text(config_text, encoding="utf-8")
    return path


def read_binary_payload_file(path: Path) -> list[bytes]:
    blob = path.read_bytes()
    if len(blob) < 9:
        raise AssertionError(f"invalid binary payload fixture (too short): {path}")
    if blob[:4] != _BINARY_PAYLOADS_MAGIC:
        raise AssertionError(f"invalid binary payload fixture magic: {path}")
    version = blob[4]
    if version != _BINARY_PAYLOADS_VERSION:
        raise AssertionError(f"unsupported binary payload fixture version: {version}")
    count = struct.unpack(">I", blob[5:9])[0]
    offset = 9
    payloads: list[bytes] = []
    for _ in range(count):
        if offset + 4 > len(blob):
            raise AssertionError(f"truncated binary payload fixture length table: {path}")
        payload_len = struct.unpack(">I", blob[offset : offset + 4])[0]
        offset += 4
        end = offset + payload_len
        if end > len(blob):
            raise AssertionError(f"truncated binary payload fixture payload body: {path}")
        payloads.append(blob[offset:end])
        offset = end
    if offset != len(blob):
        raise AssertionError(f"extra trailing bytes in binary payload fixture: {path}")
    return payloads


def frozen_frames(binary: Path, text: Path) -> list[Frame]:
    """The released binary and text carriers must agree, byte for byte, with today's encoder."""
    payloads = read_binary_payload_file(binary)
    lines = text.read_text(encoding="utf-8").splitlines()
    assert payloads == [decode_qr_payload(line) for line in lines if line.strip()], text
    frames = [decode_frame(payload) for payload in payloads]
    assert [encode_frame(frame) for frame in frames] == payloads, binary
    return frames
