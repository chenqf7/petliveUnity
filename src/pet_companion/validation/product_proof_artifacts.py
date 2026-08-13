"""Strict artifact semantics and contract policy for product-proof evidence."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO

from jsonschema import ValidationError
from PIL import Image, UnidentifiedImageError

from pet_companion.contracts import Draft202012Validator, load_contract_schema
from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation.evidence_io import FilePolicy, FileRecord
from pet_companion.validation.p0_evidence import EVIDENCE_FORMAT_CHECKER

SCHEMA_VERSION = "1.0"
MANIFEST_NAME = "manifest.json"
PHASE_WAITING = "waiting_for_owner_media"
PHASE_COMPLETE = "complete_waiting_for_owner_confirmation"
SENTINELS = (
    "LoadsExternalIdentityBundle",
    "ValidationOverlayShowsAngleActionAndSource",
    "OfflineFallbackSourceIsVisible",
    "AutonomousSourceIsVisible",
)
CHECKLIST_FIELDS = (
    "front",
    "three_quarter",
    "side",
    "server_source",
    "offline_source",
    "autonomous_source",
    "current_action",
    "source_authorization",
)
ARTIFACT_PATHS = {
    "authorization_record": "authorization.json",
    "owner_review_record": "owner-review.json",
    "real_cat_source": "identity/source.png",
    "identity_manifest": "identity/bundle/manifest.json",
    "identity_front": "identity/bundle/front.png",
    "identity_three_quarter": "identity/bundle/three_quarter.png",
    "identity_side": "identity/bundle/side.png",
    "unity_playmode_xml": "unity/playmode.xml",
    "recording": "recording/demo.mov",
    "recording_checklist": "recording/checklist.json",
}
ARTIFACT_KINDS = tuple(ARTIFACT_PATHS)
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_RECORDING_BYTES = 1024 * 1024 * 1024
MAX_FUTURE_CLOCK_SKEW_NS = 5 * 60 * 1_000_000_000
_TOP_FIELDS = {
    "schema_version",
    "proof_session_id",
    "phase_status",
    "created_at_utc",
    "engineering_evidence",
    "gate1_evidence",
    "authorization",
    "owner_review",
    "private_identity",
    "unity",
    "recording",
    "artifacts",
    "owner_final_confirmation",
}


@dataclass(frozen=True)
class _NUnitCounts:
    total: int
    passed: int
    failed: int
    skipped: int
    inconclusive: int


def strict_json(payload: bytes, description: str) -> dict[str, object]:
    def pairs_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise EvidenceError(f"{description} contains a duplicate field")
            result[key] = value
        return result

    def reject_constant(_value: str) -> object:
        raise EvidenceError(f"{description} contains a non-finite number")

    try:
        value = json.loads(
            payload,
            object_pairs_hook=pairs_hook,
            parse_constant=reject_constant,
        )
    except EvidenceError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise EvidenceError(f"{description} is malformed") from error
    if not isinstance(value, dict):
        raise EvidenceError(f"{description} must contain an object")
    return value


def utc(value: object, description: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise EvidenceError(f"{description} must be an RFC 3339 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as error:
        raise EvidenceError(f"{description} must be an RFC 3339 UTC timestamp") from error
    if parsed.tzinfo != UTC:
        raise EvidenceError(f"{description} must be UTC")
    return value


def exact_record(
    payload: bytes,
    description: str,
    fields: tuple[str, ...],
    timestamp: str | None,
) -> dict[str, object]:
    value = strict_json(payload, description)
    if set(value) != set(fields):
        raise EvidenceError(f"{description} fields are not exact")
    if timestamp is not None:
        utc(value[timestamp], f"{description} timestamp")
    for key in fields:
        if key != timestamp and not isinstance(value[key], bool):
            raise EvidenceError(f"{description} booleans are invalid")
    return value


def artifact(path: str, kind: str, payload: bytes) -> dict[str, object]:
    if not payload:
        raise EvidenceError(f"{kind} artifact must not be empty")
    return {
        "path": path,
        "kind": kind,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def artifact_from_record(path: str, kind: str, record: FileRecord) -> dict[str, object]:
    if record.size <= 0:
        raise EvidenceError(f"{kind} artifact must not be empty")
    return {
        "path": path,
        "kind": kind,
        "bytes": record.size,
        "sha256": record.sha256,
    }


def artifact_policy(kind: str) -> FilePolicy:
    if kind == "recording":
        return FilePolicy(MAX_RECORDING_BYTES, retain_payload=False, prefix_limit=128)
    if kind == "unity_playmode_xml":
        return FilePolicy(MAX_XML_BYTES, retain_payload=True, prefix_limit=128)
    if kind == "identity_manifest":
        return FilePolicy(MAX_JSON_BYTES, retain_payload=True, prefix_limit=128)
    if kind in {"real_cat_source", "identity_front", "identity_three_quarter", "identity_side"}:
        return FilePolicy(MAX_IMAGE_BYTES, retain_payload=True, prefix_limit=128)
    return FilePolicy(MAX_JSON_BYTES, retain_payload=True, prefix_limit=128)


def _nunit_count(container: ET.Element, name: str) -> int:
    raw = container.get(name)
    if raw is None or not raw.isascii() or not raw.isdecimal():
        raise EvidenceError("Unity PlayMode XML count is malformed")
    return int(raw)


def _expected_nunit_result(counts: _NUnitCounts) -> str:
    if counts.failed:
        return "Failed"
    if counts.inconclusive:
        return "Inconclusive"
    if counts.skipped:
        return "Skipped"
    return "Passed"


def _parse_nunit_counts(
    container: ET.Element,
    *,
    label: str,
) -> tuple[_NUnitCounts, list[ET.Element]]:
    counts = _NUnitCounts(
        total=_nunit_count(container, "total"),
        passed=_nunit_count(container, "passed"),
        failed=_nunit_count(container, "failed"),
        skipped=_nunit_count(container, "skipped"),
        inconclusive=_nunit_count(container, "inconclusive"),
    )
    if counts.passed + counts.failed + counts.skipped + counts.inconclusive != counts.total:
        raise EvidenceError(f"Unity PlayMode XML {label} counts do not sum to total")
    if container.get("result") != _expected_nunit_result(counts):
        raise EvidenceError(f"Unity PlayMode XML {label} result contradicts its counts")

    cases = list(container.iter("test-case"))
    actual = {"Passed": 0, "Failed": 0, "Skipped": 0, "Inconclusive": 0}
    for case in cases:
        result = case.get("result")
        if result not in actual:
            raise EvidenceError("Unity PlayMode XML contains an invalid child test result")
        actual[result] += 1
    if (
        counts.total != len(cases)
        or counts.passed != actual["Passed"]
        or counts.failed != actual["Failed"]
        or counts.skipped != actual["Skipped"]
        or counts.inconclusive != actual["Inconclusive"]
    ):
        raise EvidenceError(f"Unity PlayMode XML {label} count does not match descendant tests")
    return counts, cases


def parse_playmode(
    payload: bytes,
    artifact_path: str = ARTIFACT_PATHS["unity_playmode_xml"],
) -> dict[str, object]:
    if not payload:
        raise EvidenceError("Unity PlayMode XML must not be empty")
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise EvidenceError("Unity PlayMode XML declarations are unsafe")
    try:
        root = ET.fromstring(payload)
    except (ET.ParseError, ValueError) as error:
        raise EvidenceError("Unity PlayMode XML is malformed") from error
    if root.tag != "test-run":
        raise EvidenceError("Unity PlayMode XML root must be test-run")
    counts, cases = _parse_nunit_counts(root, label="root")
    testcase_count = root.get("testcasecount")
    if testcase_count is not None and (
        not testcase_count.isascii()
        or not testcase_count.isdecimal()
        or int(testcase_count) != counts.total
    ):
        raise EvidenceError("Unity PlayMode XML testcasecount does not match descendant tests")
    for suite in root.iter("test-suite"):
        _parse_nunit_counts(suite, label="child test-suite")
    passed_sentinels: list[str] = []
    for sentinel in SENTINELS:
        matches = [
            case
            for case in cases
            if (case.get("fullname") or case.get("name", "")).rsplit(".", 1)[-1] == sentinel
            and case.get("result") == "Passed"
        ]
        if len(matches) > 1:
            raise EvidenceError("each passed Unity sentinel may appear at most once")
        if matches:
            passed_sentinels.append(sentinel)
    environment = next(iter(root.iter("environment")), None)
    unity_version = root.attrib.get("unity-version") or (
        environment.attrib.get("unity-version") if environment is not None else None
    )
    if not unity_version:
        raise EvidenceError("Unity PlayMode XML is missing the Unity version")
    return {
        "playmode_xml_artifact": artifact_path,
        "unity_version": unity_version,
        "tests": counts.total,
        "failures": counts.failed,
        "skipped": counts.skipped,
        "inconclusive": counts.inconclusive,
        "sentinels": [name for name in SENTINELS if name in passed_sentinels],
    }


def check_png(payload: bytes, description: str) -> None:
    try:
        with Image.open(BytesIO(payload)) as opened:
            if opened.format != "PNG" or opened.width <= 0 or opened.height <= 0:
                raise EvidenceError(f"{description} must be a non-empty PNG")
            opened.verify()
    except EvidenceError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise EvidenceError(f"{description} must be a readable PNG") from error


def check_recording_prefix(prefix: bytes, size: int) -> None:
    if size < 12 or len(prefix) < 12 or prefix[4:8] != b"ftyp":
        raise EvidenceError("recording must have ISO-BMFF/QuickTime ftyp magic")
    box_size = int.from_bytes(prefix[:4], "big")
    if box_size < 8 or box_size > size:
        raise EvidenceError("recording has an invalid ftyp box")


def validate_manifest(manifest: dict[str, object]) -> None:
    if set(manifest) != _TOP_FIELDS:
        raise EvidenceError("product-proof manifest fields are not exact")
    try:
        Draft202012Validator(
            load_contract_schema("product-proof-evidence.schema.json"),
            format_checker=EVIDENCE_FORMAT_CHECKER,
        ).validate(manifest)
    except ValidationError as error:
        raise EvidenceError("product-proof manifest violates its strict contract") from error
    artifacts = manifest.get("artifacts")
    if isinstance(artifacts, list):
        paths = [item.get("path") for item in artifacts if isinstance(item, dict)]
        kinds = [item.get("kind") for item in artifacts if isinstance(item, dict)]
        if len(paths) != len(set(paths)) or len(kinds) != len(set(kinds)):
            raise EvidenceError("product-proof artifact paths and kinds must be unique")
