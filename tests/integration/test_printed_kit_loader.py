"""The generated assembler accepts arbitrary scan order and rejects damaged fragments."""

import gzip
import json
import subprocess
import zlib
from itertools import combinations
from pathlib import Path

from ethernity.qr.codec import QrConfig
from ethernity.workflows.kit import printed, service as kit

_ROOT = Path(__file__).resolve().parents[2]


def _replace_data(fragment: str, data: str, *, index: int | None = None) -> str:
    fields = fragment.split(":", 6)
    if index is not None:
        fields[2] = f"{index:04X}"
    fields[4] = f"{len(data):04X}"
    prefix = ":".join(fields[:5]) + ":"
    return f"{prefix}{zlib.crc32((prefix + data).encode()):08X}:{data}"


def _check_cases(cases: list[dict], tmp_path: Path) -> None:
    input_path = tmp_path / "cases.json"
    input_path.write_text(json.dumps(cases))
    result = subprocess.run(
        ["node", str(_ROOT / "kit/tests/printed_kit_loader_check.mjs"), str(input_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Printed kit assembler checks passed" in result.stdout


def _encoded_case(encoded: str) -> dict:
    size = len(encoded)
    shell, code = [p.decode() for p in printed._startup_payloads(["0" * 12, 5, size, "gzip", size])]
    fragment = _replace_data("EK1:" + "0" * 12 + ":0003:0005:0001:00000000:0", encoded)
    return {"name": encoded, "shell": shell, "code": code, "scans": [fragment]}


def test_base44_decodes_all_block_lengths_and_rejects_overflow_before_gzip(tmp_path: Path) -> None:
    cases = []
    # Zeros, maximum values, and asymmetric byte patterns exercise leading zeros,
    # exact 120-bit arithmetic, byte order, full blocks, and every final block length.
    for size in range(1, 46):
        for data in (bytes(size), b"\xff" * size, bytes(range(size))):
            cases.append(
                {
                    **_encoded_case(printed.encode_base44(data)),
                    "decoded_hex": data.hex(),
                    "expected": "decoded",
                }
            )

    widths = (2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18, 20, 21, 22)
    invalid = ["0" * size for size in range(1, 22) if size not in widths]
    for byte_count, width in enumerate(widths, start=1):
        # First unrepresentable value for this byte count, still a valid Base44 number.
        value = 1 << (8 * byte_count)
        invalid.append(
            "".join(printed.BASE44_ALPHABET[(value // 44**i) % 44] for i in range(width))
        )
    for encoded in invalid:
        for prefix in ("", "0" * 22):
            cases.append(
                {**_encoded_case(prefix + encoded), "save_error": True, "invalid_base44": True}
            )
    _check_cases(cases, tmp_path)


def test_printed_loader_roundtrips_both_variants_and_rejects_bad_scans(tmp_path: Path) -> None:
    cases = []
    for name in (kit.DEFAULT_KIT_BUNDLE_NAME, kit.SCANNER_KIT_BUNDLE_NAME):
        bundle = (_ROOT / "src/ethernity/resources/kit" / name).read_bytes()
        metadata = kit._extract_kit_bundle_loader_metadata(bundle)
        expected = gzip.decompress(kit._decode_base91(metadata.payload, metadata.alphabet)).decode()
        for size in (1799, 1800, kit.DEFAULT_KIT_CHUNK_SIZE):
            startup, code, *parts = [
                p.decode() for p in kit.build_kit_qr_payloads(bundle, size, QrConfig())
            ]
            common = {"name": f"{name}, {size}", "shell": startup, "code": code}
            reordered = list(reversed(parts)) + [parts[0]]
            for separator in ("", "\n", "\r\n\t "):
                cases.append({**common, "scans": [separator.join(reordered)], "expected": expected})
            cases.append({**common, "scans": parts, "file": True, "expected": expected})
            cases.append({**common, "files": reordered, "scans": [], "expected": expected})
            cases.append({**common, "scans": parts[3:], "missing": "of these: 3, 4, 5"})
            damaged = parts[0][:-1] + ("0" if parts[0][-1] != "0" else "1")
            cases.append(
                {**common, "scans": [parts[0], damaged], "error": "Damaged QR", "collected": 1}
            )
            cases.append(
                {
                    **common,
                    "files": [parts[0], damaged, parts[1]],
                    "scans": [],
                    "error": "Damaged QR",
                    "collected": 1,
                }
            )
            cases.append(
                {
                    **common,
                    "scans": [parts[0], _replace_data(parts[0], parts[0][48:] + parts[0][41:48])],
                    "error": "Conflicting QR",
                    "collected": 1,
                }
            )
            cases.append(
                {**common, "scans": [parts[0][:-1]], "error": "Damaged QR", "collected": 0}
            )
            # A valid checksum does not make up for a wrong length.
            cases.append(
                {
                    **common,
                    "scans": [_replace_data(parts[0], "000")],
                    "error": "Damaged QR",
                    "collected": 0,
                }
            )
            cases.append({**common, "scans": ["garbage"], "error": "Invalid scan", "collected": 0})
            other = parts[0][:4] + "FFFFFFFFFFFF" + parts[0][16:]
            cases.append({**common, "scans": [other], "error": "another kit", "collected": 0})
            cases.append(
                {
                    **common,
                    "scans": [_replace_data(parts[0], "000", index=0)],
                    "error": "Damaged QR",
                    "collected": 0,
                }
            )
            cases.append(
                {**common, "scans": [], "unsupported": True, "error": "Cannot open assembly page"}
            )
            # An invalid scan must not discard good parts or prevent a later successful retry.
            cases.append({**common, "scans": [parts[0] + damaged, *parts], "expected": expected})

    oversized = gzip.compress(b"x" * 1000001)
    shell, code, *parts = [
        p.decode() for p in printed.build_payloads(oversized, "gzip", 1800, QrConfig())
    ]
    cases.append(
        {
            "name": "decompression limit",
            "shell": shell,
            "code": code,
            "scans": parts,
            "save_error": True,
        }
    )

    _check_cases(cases, tmp_path)


def _small_kit(data_codes: int) -> tuple[dict, list[str]]:
    """Return a kit whose last data code is shorter than the others."""

    # Stored, not packed, so that its length is known: 22 digits hold 15 bytes.
    payload = bytes(range(256)) * 2
    compressed = gzip.compress(payload, compresslevel=0)
    encoded = printed.encode_base44(compressed)
    size = -(-len(encoded) // data_codes)
    shell, code, *numbered = [
        p.decode()
        for p in printed.build_payloads(
            compressed, "gzip", size + printed.HEADER_SIZE + 31, QrConfig()
        )
    ]
    assert len(numbered) == data_codes + printed.spare_count(len(numbered))
    # Text cannot hold these bytes, so the page gives them back as a browser would read them.
    expected = payload.decode("utf-8", "replace")
    return {"name": f"{data_codes} parts", "shell": shell, "code": code, "expected": expected}, (
        numbered
    )


def test_any_two_lost_codes_are_rebuilt_from_the_others(tmp_path: Path) -> None:
    cases = []
    for data_codes in (1, 2, 3, 5, 8):
        kit_case, numbered = _small_kit(data_codes)
        count = len(numbered)
        for lost in (*combinations(range(count), 1), *combinations(range(count), 2)):
            scans = [code for index, code in enumerate(numbered) if index not in lost]
            numbers = [str(index + 3) for index in lost if index < data_codes]
            replaced = f" The spares replace QR {' and '.join(numbers)}." if numbers else ""
            cases.append({**kit_case, "scans": scans[::-1], "status": f"Ready to save.{replaced}"})
    _check_cases(cases, tmp_path)


def test_three_lost_codes_are_named_until_one_more_is_added(tmp_path: Path) -> None:
    kit_case, numbered = _small_kit(5)
    few = {**kit_case, "scans": numbered[3:]}
    _check_cases(
        [
            {**few, "missing": "4 of 5 codes added. Add any 1 of these: 3, 4, 5"},
            {
                **few,
                "scans": [*numbered[3:], numbered[1]],
                "status": "The spares replace QR 3 and 5",
            },
        ],
        tmp_path,
    )


def test_every_group_of_a_large_kit_has_spares_of_its_own(tmp_path: Path) -> None:
    # 40 parts are in two groups that take turns: 3, 5, 7 and so on, and 4, 6, 8 and so on.
    kit_case, numbered = _small_kit(40)
    assert len(numbered) == 44

    def without(*numbers: int) -> list[str]:
        return [code for index, code in enumerate(numbered, 3) if index not in numbers]

    _check_cases(
        [
            {**kit_case, "scans": without(3, 4, 5, 42), "status": "Ready to save."},
            {**kit_case, "scans": without(3, 43, 42, 45), "status": "Ready to save."},
            {**kit_case, "scans": without(3, 5, 7), "missing": "Add 1 of these: 3, 5, 7"},
            {**kit_case, "scans": without(3, 5, 43), "missing": "Add 1 of these: 3, 5, 43"},
            {
                **kit_case,
                "scans": without(3, 4, 5, 6, 7, 8),
                "missing": "38 of 40 codes added. Add 2 of these: 3, 4, 5, 6, 7, 8",
            },
        ],
        tmp_path,
    )


def test_a_scan_of_all_pages_may_hold_the_startup_codes_too(tmp_path: Path) -> None:
    kit_case, numbered = _small_kit(3)
    startup = [kit_case["shell"], kit_case["code"]]
    everything = "\n".join([*startup, *numbered, *startup])
    _check_cases(
        [{**kit_case, "scans": [everything], "status": "Ready to save.", "notice": ""}], tmp_path
    )
