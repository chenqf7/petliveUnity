"""Build and independently verify one private product-proof evidence sidecar."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal

from jsonschema import ValidationError
from PIL import Image, UnidentifiedImageError

from pet_companion.contracts import (
    Draft202012Validator,
    load_contract_schema,
)
from pet_companion.identity.artifact_evidence import (
    VIEW_NAMES,
    verify_identity_artifact_bytes,
)
from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation.gate1_review import (
    _publish_directory_no_replace,
    verify_gate1_session,
)
from pet_companion.validation.p0_evidence import (
    EVIDENCE_FORMAT_CHECKER,
    verify_completed_session,
)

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
_MAX_JSON_BYTES = 4 * 1024 * 1024
_MAX_XML_BYTES = 16 * 1024 * 1024
_MAX_IMAGE_BYTES = 64 * 1024 * 1024
_MAX_RECORDING_BYTES = 1024 * 1024 * 1024
_MAX_FUTURE_CLOCK_SKEW_NS = 5 * 60 * 1_000_000_000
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
class _Snapshot:
    device: int
    inode: int
    mode: int
    links: int
    size: int
    mtime_ns: int
    ctime_ns: int
    sha256: str


@dataclass(frozen=True)
class _NUnitCounts:
    total: int
    passed: int
    failed: int
    skipped: int
    inconclusive: int


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path.expanduser()))


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _safe_existing_directory(path: Path, description: str) -> Path:
    absolute = _absolute(path)
    try:
        metadata = absolute.lstat()
        resolved = absolute.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise EvidenceError(f"{description} is invalid") from error
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode) or resolved != absolute:
        raise EvidenceError(f"{description} must be a non-symlink directory")
    return absolute


def _state(metadata: os.stat_result) -> tuple[int, int, int, int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IFMT(metadata.st_mode),
        stat.S_IMODE(metadata.st_mode),
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _read_snapshot(path: Path, description: str, maximum: int) -> tuple[bytes, _Snapshot]:
    absolute = _absolute(path)
    descriptor: int | None = None
    try:
        if absolute.parent.resolve(strict=True) != absolute.parent:
            raise EvidenceError(f"{description} parent must not use symlinks")
        public_before = absolute.lstat()
        if (
            stat.S_ISLNK(public_before.st_mode)
            or not stat.S_ISREG(public_before.st_mode)
            or public_before.st_nlink != 1
        ):
            raise EvidenceError(f"{description} must be a single-link regular non-symlink file")
        descriptor = os.open(
            absolute,
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
        )
        before = os.fstat(descriptor)
        if _state(before) != _state(public_before):
            raise EvidenceError(f"{description} changed while opening")
        payload = bytearray()
        digest = hashlib.sha256()
        while True:
            remaining = maximum + 1 - len(payload)
            chunk = os.read(descriptor, min(128 * 1024, remaining))
            if not chunk:
                break
            payload.extend(chunk)
            digest.update(chunk)
            if len(payload) > maximum:
                raise EvidenceError(f"{description} is too large")
        after = os.fstat(descriptor)
        public_after = absolute.lstat()
        if _state(after) != _state(before) or _state(public_after) != _state(before):
            raise EvidenceError(f"{description} changed while reading")
        if after.st_size != len(payload):
            raise EvidenceError(f"{description} size changed while reading")
        return bytes(payload), _Snapshot(
            after.st_dev,
            after.st_ino,
            stat.S_IMODE(after.st_mode),
            after.st_nlink,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
            digest.hexdigest(),
        )
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot read {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _strict_json(payload: bytes, description: str) -> dict[str, object]:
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


def _utc(value: object, description: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise EvidenceError(f"{description} must be an RFC 3339 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as error:
        raise EvidenceError(f"{description} must be an RFC 3339 UTC timestamp") from error
    if parsed.tzinfo != UTC:
        raise EvidenceError(f"{description} must be UTC")
    return value


def _exact_record(
    payload: bytes,
    description: str,
    fields: tuple[str, ...],
    timestamp: str | None,
) -> dict[str, object]:
    value = _strict_json(payload, description)
    if set(value) != set(fields):
        raise EvidenceError(f"{description} fields are not exact")
    if timestamp is not None:
        _utc(value[timestamp], f"{description} timestamp")
    for key in fields:
        if key != timestamp and not isinstance(value[key], bool):
            raise EvidenceError(f"{description} booleans are invalid")
    return value


def _artifact(path: str, kind: str, payload: bytes) -> dict[str, object]:
    if not payload:
        raise EvidenceError(f"{kind} artifact must not be empty")
    return {
        "path": path,
        "kind": kind,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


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


def _parse_playmode(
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


def _check_png(payload: bytes, description: str) -> None:
    try:
        with Image.open(BytesIO(payload)) as opened:
            if opened.format != "PNG" or opened.width <= 0 or opened.height <= 0:
                raise EvidenceError(f"{description} must be a non-empty PNG")
            opened.verify()
    except EvidenceError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise EvidenceError(f"{description} must be a readable PNG") from error


def _check_recording(payload: bytes) -> None:
    if len(payload) < 12 or payload[4:8] != b"ftyp":
        raise EvidenceError("recording must have ISO-BMFF/QuickTime ftyp magic")
    box_size = int.from_bytes(payload[:4], "big")
    if box_size < 8 or box_size > len(payload):
        raise EvidenceError("recording has an invalid ftyp box")


def _validate_manifest(manifest: dict[str, object]) -> None:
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


def _write_file(root: Path, relative: str, payload: bytes, *, mtime_ns: int | None = None) -> None:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise EvidenceError("private artifact path is unsafe")
    target = root.joinpath(*pure.parts)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fchmod(descriptor, 0o400)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    if mtime_ns is not None:
        os.utime(target, ns=(mtime_ns, mtime_ns), follow_symlinks=False)


def _seal_tree(root: Path) -> None:
    for current, directories, files in os.walk(root, topdown=False):
        current_path = Path(current)
        for name in files:
            os.chmod(current_path / name, 0o400, follow_symlinks=False)
        for name in directories:
            os.chmod(current_path / name, 0o500, follow_symlinks=False)
        descriptor = os.open(current_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _reference_manifest(
    session: Path,
    description: str,
    maximum: int = _MAX_JSON_BYTES,
) -> tuple[bytes, dict[str, object], _Snapshot]:
    payload, snapshot = _read_snapshot(session / MANIFEST_NAME, f"{description} manifest", maximum)
    return payload, _strict_json(payload, f"{description} manifest"), snapshot


def _same_snapshot(path: Path, description: str, maximum: int, expected: _Snapshot) -> None:
    _payload, actual = _read_snapshot(path, description, maximum)
    if actual != expected:
        raise EvidenceError(f"{description} changed during product-proof construction")


def _timestamp_ns(manifest: dict[str, object], description: str) -> int:
    value = _utc(manifest.get("created_at_utc"), f"{description} created_at_utc")
    return int(datetime.fromisoformat(value.removesuffix("Z") + "+00:00").timestamp() * 1e9)


def build_product_proof(
    *,
    engineering_session: Path,
    output_dir: Path,
    repository_root: Path,
    gate1_session: Path | None = None,
    authorization_record: Path | None = None,
    owner_review_record: Path | None = None,
    source: Path | None = None,
    bundle_dir: Path | None = None,
    playmode_xml: Path | None = None,
    recording: Path | None = None,
    checklist: Path | None = None,
) -> Path:
    """Copy supplied private inputs into a fresh, sealed product-proof sidecar."""

    repository = _safe_existing_directory(repository_root, "repository")
    engineering = _safe_existing_directory(engineering_session, "engineering session")
    gate1 = (
        _safe_existing_directory(gate1_session, "Gate 1 sidecar")
        if gate1_session is not None
        else None
    )
    output = _absolute(output_dir)
    try:
        parent = output.parent.resolve(strict=True)
    except OSError as error:
        raise EvidenceError("product-proof output parent is invalid") from error
    if output.exists() or output.is_symlink() or output.parent != parent:
        raise EvidenceError("product-proof output must be fresh with a non-symlink parent")
    excluded = (repository, engineering, *((gate1,) if gate1 is not None else ()))
    if any(_is_within(output, root) or _is_within(root, output) for root in excluded):
        raise EvidenceError("product-proof output must be external and separate")

    verify_completed_session(engineering, repository)
    engineering_payload, engineering_manifest, engineering_snapshot = _reference_manifest(
        engineering, "engineering"
    )
    try:
        engineering_id = engineering_manifest["session_id"]
        commit = engineering_manifest["repository"]["commit"]  # type: ignore[index]
    except (KeyError, TypeError) as error:
        raise EvidenceError("engineering manifest references are malformed") from error
    if not isinstance(engineering_id, str) or not isinstance(commit, str):
        raise EvidenceError("engineering manifest references are malformed")
    unity_not_before_ns = _timestamp_ns(engineering_manifest, "engineering manifest")

    gate_reference: dict[str, object] | None = None
    gate_snapshot: _Snapshot | None = None
    if gate1 is not None:
        if verify_gate1_session(gate1, engineering, repository) != "passed":
            raise EvidenceError("supplied Gate 1 sidecar did not pass")
        gate_payload, gate_manifest, gate_snapshot = _reference_manifest(gate1, "Gate 1")
        review_id = gate_manifest.get("review_session_id")
        if not isinstance(review_id, str) or not review_id:
            raise EvidenceError("Gate 1 manifest review_session_id is invalid")
        gate_reference = {
            "review_session_id": review_id,
            "manifest_sha256": hashlib.sha256(gate_payload).hexdigest(),
            "machine_outcome": "passed",
        }
        unity_not_before_ns = max(
            unity_not_before_ns,
            _timestamp_ns(gate_manifest, "Gate 1 manifest"),
        )

    supplied_payloads: dict[str, tuple[bytes, _Snapshot, Path, int]] = {}

    def supplied(
        candidate: Path | None,
        kind: str,
        description: str,
        maximum: int,
    ) -> bytes | None:
        if candidate is None:
            return None
        absolute = _absolute(candidate)
        if any(_is_within(absolute, root) for root in excluded):
            raise EvidenceError(f"{description} must be external and separate")
        payload, snapshot = _read_snapshot(candidate, description, maximum)
        supplied_payloads[kind] = (payload, snapshot, absolute, maximum)
        return payload

    authorization_payload = supplied(
        authorization_record, "authorization_record", "authorization record", _MAX_JSON_BYTES
    )
    authorization = (
        _exact_record(
            authorization_payload,
            "authorization record",
            ("recorded_at_utc", "source_use_authorized"),
            "recorded_at_utc",
        )
        if authorization_payload is not None
        else None
    )
    owner_payload = supplied(
        owner_review_record, "owner_review_record", "owner likeness review", _MAX_JSON_BYTES
    )
    owner_review = (
        _exact_record(
            owner_payload,
            "owner likeness review",
            ("reviewed_at_utc", "likeness_accepted"),
            "reviewed_at_utc",
        )
        if owner_payload is not None
        else None
    )
    source_payload = supplied(source, "real_cat_source", "real-cat source", _MAX_IMAGE_BYTES)
    if source_payload is not None:
        _check_png(source_payload, "real-cat source")
    private_identity: dict[str, object] | None = None
    bundle_payloads: dict[str, bytes] = {}
    bundle_snapshots: dict[str, _Snapshot] = {}
    if bundle_dir is not None:
        bundle = _safe_existing_directory(bundle_dir, "identity bundle")
        if any(_is_within(bundle, root) for root in excluded):
            raise EvidenceError("identity bundle must be external and separate")
        expected_bundle_names = {"manifest.json", "front.png", "three_quarter.png", "side.png"}
        try:
            if set(os.listdir(bundle)) != expected_bundle_names:
                raise EvidenceError("identity bundle inventory is not exact")
        except OSError as error:
            raise EvidenceError("cannot inventory identity bundle") from error
        for name in sorted(expected_bundle_names):
            payload, snapshot = _read_snapshot(
                bundle / name,
                f"identity bundle {name}",
                _MAX_JSON_BYTES if name.endswith("json") else _MAX_IMAGE_BYTES,
            )
            bundle_payloads[name] = payload
            bundle_snapshots[name] = snapshot
        evidence = verify_identity_artifact_bytes(
            source_payload,
            {f"bundle/{name}": payload for name, payload in bundle_payloads.items()},
            expected_runs=1,
        )
        bundle_manifest = _strict_json(bundle_payloads["manifest.json"], "identity bundle manifest")
        views_value = bundle_manifest.get("views")
        if not isinstance(views_value, list):
            raise EvidenceError("identity bundle views are malformed")
        views: list[dict[str, object]] = []
        for name, item in zip(VIEW_NAMES, views_value, strict=True):
            if not isinstance(item, dict):
                raise EvidenceError("identity bundle view is malformed")
            kind = "identity_three_quarter" if name == "three_quarter" else f"identity_{name}"
            views.append(
                {
                    "view": name,
                    "artifact": ARTIFACT_PATHS[kind],
                    "width": item["width"],
                    "height": item["height"],
                    "sha256": item["sha256"],
                }
            )
        if source_payload is not None:
            private_identity = {
                "source_artifact": ARTIFACT_PATHS["real_cat_source"],
                "bundle_manifest_artifact": ARTIFACT_PATHS["identity_manifest"],
                "source_sha256": evidence.source_sha256,
                "views": views,
            }

    playmode_payload = supplied(
        playmode_xml, "unity_playmode_xml", "Unity PlayMode XML", _MAX_XML_BYTES
    )
    if playmode_payload is not None:
        playmode_snapshot = supplied_payloads["unity_playmode_xml"][1]
        if playmode_snapshot.mtime_ns < unity_not_before_ns:
            raise EvidenceError("Unity PlayMode XML is stale")
        if playmode_snapshot.mtime_ns > time.time_ns() + _MAX_FUTURE_CLOCK_SKEW_NS:
            raise EvidenceError("Unity PlayMode XML timestamp is too far in the future")
    unity = _parse_playmode(playmode_payload) if playmode_payload is not None else None
    recording_payload = supplied(recording, "recording", "recording", _MAX_RECORDING_BYTES)
    if recording_payload is not None:
        _check_recording(recording_payload)
    checklist_payload = supplied(
        checklist, "recording_checklist", "recording checklist", _MAX_JSON_BYTES
    )
    checklist_value = (
        _exact_record(
            checklist_payload,
            "recording checklist",
            CHECKLIST_FIELDS,
            None,
        )
        if checklist_payload is not None
        else None
    )
    recording_value: dict[str, object] | None = None
    if recording_payload is not None and checklist_value is not None:
        recording_value = {
            "video_artifact": ARTIFACT_PATHS["recording"],
            "checklist_artifact": ARTIFACT_PATHS["recording_checklist"],
            "container": "iso-bmff-or-quicktime",
            "bytes": len(recording_payload),
            "sha256": hashlib.sha256(recording_payload).hexdigest(),
            "checklist": checklist_value,
        }

    ready = (
        gate_reference is not None
        and authorization is not None
        and authorization["source_use_authorized"] is True
        and owner_review is not None
        and owner_review["likeness_accepted"] is True
        and private_identity is not None
        and unity is not None
        and unity["failures"] == unity["skipped"] == unity["inconclusive"] == 0
        and unity["sentinels"] == list(SENTINELS)
        and recording_value is not None
        and all(recording_value["checklist"].values())  # type: ignore[union-attr]
    )
    phase = PHASE_COMPLETE if ready else PHASE_WAITING
    proof_id = output.name
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}-staging-", dir=parent))
    os.chmod(staging, 0o700)
    published = False
    root_descriptor: int | None = None
    try:
        artifacts: list[dict[str, object]] = []
        for kind, (payload, _snapshot, _path, _maximum) in supplied_payloads.items():
            _write_file(
                staging,
                ARTIFACT_PATHS[kind],
                payload,
                mtime_ns=_snapshot.mtime_ns if kind == "unity_playmode_xml" else None,
            )
            artifacts.append(_artifact(ARTIFACT_PATHS[kind], kind, payload))
        if bundle_payloads:
            for name, kind in (
                ("manifest.json", "identity_manifest"),
                ("front.png", "identity_front"),
                ("three_quarter.png", "identity_three_quarter"),
                ("side.png", "identity_side"),
            ):
                payload = bundle_payloads[name]
                _write_file(staging, ARTIFACT_PATHS[kind], payload)
                artifacts.append(_artifact(ARTIFACT_PATHS[kind], kind, payload))
        artifacts.sort(key=lambda item: str(item["path"]))
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "proof_session_id": proof_id,
            "phase_status": phase,
            "created_at_utc": datetime.now(UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z"),
            "engineering_evidence": {
                "session_id": engineering_id,
                "commit": commit,
                "manifest_sha256": hashlib.sha256(engineering_payload).hexdigest(),
            },
            "gate1_evidence": gate_reference,
            "authorization": (
                {
                    "record_artifact": ARTIFACT_PATHS["authorization_record"],
                    **authorization,
                }
                if authorization is not None
                else None
            ),
            "owner_review": (
                {
                    "record_artifact": ARTIFACT_PATHS["owner_review_record"],
                    **owner_review,
                }
                if owner_review is not None
                else None
            ),
            "private_identity": private_identity,
            "unity": unity,
            "recording": recording_value,
            "artifacts": artifacts,
            "owner_final_confirmation": False,
        }
        _validate_manifest(manifest)
        manifest_payload = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        _write_file(staging, MANIFEST_NAME, manifest_payload)

        _same_snapshot(
            engineering / MANIFEST_NAME,
            "engineering manifest",
            _MAX_JSON_BYTES,
            engineering_snapshot,
        )
        if gate1 is not None and gate_snapshot is not None:
            _same_snapshot(gate1 / MANIFEST_NAME, "Gate 1 manifest", _MAX_JSON_BYTES, gate_snapshot)
        for _payload, snapshot, path, maximum in supplied_payloads.values():
            _same_snapshot(path, "supplied private input", maximum, snapshot)
        if bundle_dir is not None:
            if set(os.listdir(_absolute(bundle_dir))) != expected_bundle_names:
                raise EvidenceError("identity bundle inventory changed during construction")
            for name, snapshot in bundle_snapshots.items():
                _same_snapshot(
                    _absolute(bundle_dir) / name,
                    f"identity bundle {name}",
                    _MAX_JSON_BYTES if name.endswith("json") else _MAX_IMAGE_BYTES,
                    snapshot,
                )
        _seal_tree(staging)
        root_descriptor = os.open(
            staging,
            os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_DIRECTORY", 0),
        )
        parent_descriptor = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            _publish_directory_no_replace(parent_descriptor, staging.name, output.name)
            os.fchmod(root_descriptor, 0o700)
            os.fsync(root_descriptor)
            os.fsync(parent_descriptor)
        finally:
            os.close(parent_descriptor)
        published = True
        return output
    except EvidenceError:
        raise
    except (OSError, TypeError, ValueError, KeyError, IndexError) as error:
        raise EvidenceError("cannot build private product-proof sidecar") from error
    finally:
        if root_descriptor is not None:
            os.close(root_descriptor)
        if not published:
            cleanup = staging if staging.exists() else output
            if cleanup.exists():
                try:
                    os.chmod(cleanup, 0o700)
                except OSError:
                    pass
                shutil.rmtree(cleanup, ignore_errors=True)


def _artifact_map(manifest: dict[str, object]) -> dict[str, dict[str, object]]:
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or any(not isinstance(item, dict) for item in artifacts):
        raise EvidenceError("product-proof artifacts are malformed")
    result = {str(item["path"]): item for item in artifacts}
    if len(result) != len(artifacts):
        raise EvidenceError("product-proof artifact paths must be unique")
    kinds = [item.get("kind") for item in artifacts]
    if len(set(kinds)) != len(kinds):
        raise EvidenceError("product-proof artifact kinds must be unique")
    return result


def _verify_component_cross_references(
    root: Path,
    manifest: dict[str, object],
    artifact_map: dict[str, dict[str, object]],
) -> tuple[dict[str, bytes], dict[str, _Snapshot]]:
    expected_names = {MANIFEST_NAME, *artifact_map}
    actual_names = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    if actual_names != expected_names:
        raise EvidenceError("product-proof file inventory is not exact")
    expected_directories = {
        parent.as_posix()
        for relative in artifact_map
        for parent in PurePosixPath(relative).parents
        if parent.as_posix() != "."
    }
    actual_directories = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_dir() and not path.is_symlink()
    }
    if actual_directories != expected_directories:
        raise EvidenceError("product-proof directory inventory is not exact")
    for relative in actual_directories:
        directory = root.joinpath(*PurePosixPath(relative).parts)
        metadata = directory.lstat()
        if stat.S_ISLNK(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o500:
            raise EvidenceError("product-proof directory permissions are invalid")
    payloads: dict[str, bytes] = {}
    snapshots: dict[str, _Snapshot] = {}
    for relative, record in artifact_map.items():
        expected_kind = record.get("kind")
        if expected_kind not in ARTIFACT_KINDS:
            raise EvidenceError("product-proof artifact kind is invalid")
        maximum = (
            _MAX_RECORDING_BYTES
            if expected_kind == "recording"
            else _MAX_XML_BYTES
            if expected_kind == "unity_playmode_xml"
            else _MAX_IMAGE_BYTES
            if expected_kind.startswith("identity_") or expected_kind == "real_cat_source"
            else _MAX_JSON_BYTES
        )
        payload, snapshot = _read_snapshot(root / relative, f"artifact {relative}", maximum)
        if snapshot.mode != 0o400 or (len(payload), snapshot.sha256) != (
            record.get("bytes"),
            record.get("sha256"),
        ):
            raise EvidenceError("product-proof artifact metadata does not match bytes")
        payloads[relative] = payload
        snapshots[relative] = snapshot

    def bound(component: object, field: str, kind: str) -> None:
        if component is None:
            return
        if not isinstance(component, dict) or not isinstance(component.get(field), str):
            raise EvidenceError("product-proof component artifact reference is invalid")
        record = artifact_map.get(component[field])
        if record is None or record.get("kind") != kind:
            raise EvidenceError("product-proof component artifact is missing")

    bound(manifest["authorization"], "record_artifact", "authorization_record")
    bound(manifest["owner_review"], "record_artifact", "owner_review_record")
    bound(manifest["unity"], "playmode_xml_artifact", "unity_playmode_xml")
    if manifest["recording"] is not None:
        bound(manifest["recording"], "video_artifact", "recording")
        bound(manifest["recording"], "checklist_artifact", "recording_checklist")
    if manifest["private_identity"] is not None:
        bound(manifest["private_identity"], "source_artifact", "real_cat_source")
        bound(manifest["private_identity"], "bundle_manifest_artifact", "identity_manifest")
        for view, kind in zip(
            manifest["private_identity"]["views"],  # type: ignore[index]
            ("identity_front", "identity_three_quarter", "identity_side"),
            strict=True,
        ):
            record = artifact_map.get(view["artifact"])
            if record is None or record.get("kind") != kind:
                raise EvidenceError("private identity view artifact reference is invalid")
    return payloads, snapshots


def verify_product_proof_session(
    session_dir: Path,
    engineering_session: Path,
    repository_root: Path,
    *,
    gate1_session: Path | None = None,
) -> Literal["complete", "waiting"]:
    """Independently re-derive all facts in one sealed private sidecar."""

    repository = _safe_existing_directory(repository_root, "repository")
    engineering = _safe_existing_directory(engineering_session, "engineering session")
    root = _safe_existing_directory(session_dir, "product-proof sidecar")
    root_before = root.lstat()
    if stat.S_IMODE(root_before.st_mode) != 0o700:
        raise EvidenceError("product-proof sidecar permissions are invalid")
    manifest_payload, manifest_snapshot = _read_snapshot(
        root / MANIFEST_NAME, "product-proof manifest", _MAX_JSON_BYTES
    )
    if manifest_snapshot.mode != 0o400:
        raise EvidenceError("product-proof manifest permissions are invalid")
    manifest = _strict_json(manifest_payload, "product-proof manifest")
    _validate_manifest(manifest)
    if manifest["proof_session_id"] != root.name:
        raise EvidenceError("product-proof session ID does not match its directory")
    verify_completed_session(engineering, repository)
    engineering_payload, engineering_manifest, engineering_snapshot = _reference_manifest(
        engineering, "engineering"
    )
    engineering_reference = manifest["engineering_evidence"]
    if not isinstance(engineering_reference, dict) or engineering_reference != {
        "session_id": engineering_manifest.get("session_id"),
        "commit": engineering_manifest.get("repository", {}).get("commit")
        if isinstance(engineering_manifest.get("repository"), dict)
        else None,
        "manifest_sha256": hashlib.sha256(engineering_payload).hexdigest(),
    }:
        raise EvidenceError("engineering evidence reference does not match source")
    unity_not_before_ns = _timestamp_ns(engineering_manifest, "engineering manifest")
    gate_reference = manifest["gate1_evidence"]
    gate_snapshot: _Snapshot | None = None
    if gate_reference is not None:
        if gate1_session is None:
            raise EvidenceError("Gate 1 source sidecar is required for verification")
        gate = _safe_existing_directory(gate1_session, "Gate 1 sidecar")
        if verify_gate1_session(gate, engineering, repository) != "passed":
            raise EvidenceError("referenced Gate 1 sidecar did not pass")
        gate_payload, gate_manifest, gate_snapshot = _reference_manifest(gate, "Gate 1")
        if gate_reference != {
            "review_session_id": gate_manifest.get("review_session_id"),
            "manifest_sha256": hashlib.sha256(gate_payload).hexdigest(),
            "machine_outcome": "passed",
        }:
            raise EvidenceError("Gate 1 evidence reference does not match source")
        unity_not_before_ns = max(
            unity_not_before_ns,
            _timestamp_ns(gate_manifest, "Gate 1 manifest"),
        )
    elif gate1_session is not None:
        raise EvidenceError("unreferenced Gate 1 sidecar was supplied")
    artifact_map = _artifact_map(manifest)
    payloads, snapshots = _verify_component_cross_references(root, manifest, artifact_map)
    kind_map = {str(record["kind"]): record for record in artifact_map.values()}

    def artifact_path(kind: str) -> str:
        try:
            return str(kind_map[kind]["path"])
        except KeyError as error:
            raise EvidenceError(f"product-proof {kind} artifact is missing") from error

    def artifact_payload(kind: str) -> bytes:
        return payloads[artifact_path(kind)]

    source_payload = artifact_payload("real_cat_source") if "real_cat_source" in kind_map else None
    if source_payload is not None:
        _check_png(source_payload, "real-cat source")

    bundle_kinds = {
        "identity_manifest",
        "identity_front",
        "identity_three_quarter",
        "identity_side",
    }
    supplied_bundle_kinds = bundle_kinds & set(kind_map)
    if supplied_bundle_kinds and supplied_bundle_kinds != bundle_kinds:
        raise EvidenceError("private identity bundle artifact group is incomplete")
    verified_bundle = None
    if supplied_bundle_kinds:
        verified_bundle = verify_identity_artifact_bytes(
            source_payload,
            {
                f"bundle/{name}": artifact_payload(kind)
                for name, kind in (
                    ("manifest.json", "identity_manifest"),
                    ("front.png", "identity_front"),
                    ("three_quarter.png", "identity_three_quarter"),
                    ("side.png", "identity_side"),
                )
            },
            expected_runs=1,
        )

    if manifest["authorization"] is not None:
        value = _exact_record(
            artifact_payload("authorization_record"),
            "authorization record",
            ("recorded_at_utc", "source_use_authorized"),
            "recorded_at_utc",
        )
        expected = {key: manifest["authorization"][key] for key in value}  # type: ignore[index]
        if value != expected:
            raise EvidenceError("authorization summary does not match record")
    if manifest["owner_review"] is not None:
        value = _exact_record(
            artifact_payload("owner_review_record"),
            "owner likeness review",
            ("reviewed_at_utc", "likeness_accepted"),
            "reviewed_at_utc",
        )
        expected = {key: manifest["owner_review"][key] for key in value}  # type: ignore[index]
        if value != expected:
            raise EvidenceError("owner-review summary does not match record")
    if manifest["private_identity"] is not None:
        if verified_bundle is None:
            raise EvidenceError("private identity summary requires a complete bundle")
        if verified_bundle.source_sha256 != manifest["private_identity"]["source_sha256"]:  # type: ignore[index]
            raise EvidenceError("private identity source summary is invalid")
        if kind_map["real_cat_source"].get("sha256") != verified_bundle.source_sha256:
            raise EvidenceError("private identity source artifact digest is inconsistent")
        bundle_manifest = _strict_json(
            artifact_payload("identity_manifest"),
            "private identity bundle manifest",
        )
        bundle_views = bundle_manifest.get("views")
        if not isinstance(bundle_views, list):
            raise EvidenceError("private identity bundle views are malformed")
        expected_views: list[dict[str, object]] = []
        for name, item, kind in zip(
            VIEW_NAMES,
            bundle_views,
            ("identity_front", "identity_three_quarter", "identity_side"),
            strict=True,
        ):
            if not isinstance(item, dict):
                raise EvidenceError("private identity bundle view is malformed")
            expected_views.append(
                {
                    "view": name,
                    "artifact": artifact_path(kind),
                    "width": item.get("width"),
                    "height": item.get("height"),
                    "sha256": item.get("sha256"),
                }
            )
        if expected_views != manifest["private_identity"]["views"]:  # type: ignore[index]
            raise EvidenceError("private identity view summary does not match bundle manifest")
        for view, kind in zip(
            expected_views,
            ("identity_front", "identity_three_quarter", "identity_side"),
            strict=True,
        ):
            if kind_map[kind].get("sha256") != view["sha256"]:
                raise EvidenceError("private identity view artifact digest is inconsistent")
    if manifest["unity"] is not None:
        unity_path = artifact_path("unity_playmode_xml")
        unity_snapshot = snapshots[unity_path]
        if unity_snapshot.mtime_ns < unity_not_before_ns:
            raise EvidenceError("Unity PlayMode XML is stale")
        if unity_snapshot.mtime_ns > time.time_ns() + _MAX_FUTURE_CLOCK_SKEW_NS:
            raise EvidenceError("Unity PlayMode XML timestamp is too far in the future")
        actual = _parse_playmode(payloads[unity_path], unity_path)
        if actual != manifest["unity"]:
            raise EvidenceError("Unity summary does not match PlayMode XML")
    video = artifact_payload("recording") if "recording" in kind_map else None
    if video is not None:
        _check_recording(video)
    checklist_value = (
        _exact_record(
            artifact_payload("recording_checklist"),
            "recording checklist",
            CHECKLIST_FIELDS,
            None,
        )
        if "recording_checklist" in kind_map
        else None
    )
    if manifest["recording"] is not None:
        if video is None or checklist_value is None:
            raise EvidenceError("recording summary requires video and checklist artifacts")
        recording_value = manifest["recording"]
        if (
            checklist_value != recording_value["checklist"]  # type: ignore[index]
            or len(video) != recording_value["bytes"]  # type: ignore[index]
            or hashlib.sha256(video).hexdigest() != recording_value["sha256"]  # type: ignore[index]
            or kind_map["recording"].get("bytes") != recording_value["bytes"]  # type: ignore[index]
            or kind_map["recording"].get("sha256") != recording_value["sha256"]  # type: ignore[index]
        ):
            raise EvidenceError("recording summary does not match private artifacts")

    _same_snapshot(
        engineering / MANIFEST_NAME,
        "engineering manifest",
        _MAX_JSON_BYTES,
        engineering_snapshot,
    )
    if gate_reference is not None and gate_snapshot is not None and gate1_session is not None:
        _same_snapshot(
            _absolute(gate1_session) / MANIFEST_NAME,
            "Gate 1 manifest",
            _MAX_JSON_BYTES,
            gate_snapshot,
        )
    for relative, snapshot in snapshots.items():
        kind = artifact_map[relative]["kind"]
        maximum = (
            _MAX_RECORDING_BYTES
            if kind == "recording"
            else _MAX_XML_BYTES
            if kind == "unity_playmode_xml"
            else _MAX_IMAGE_BYTES
            if kind
            in {"real_cat_source", "identity_front", "identity_three_quarter", "identity_side"}
            else _MAX_JSON_BYTES
        )
        _same_snapshot(root / relative, f"artifact {relative}", maximum, snapshot)
    final_payload, final_snapshot = _read_snapshot(
        root / MANIFEST_NAME, "product-proof manifest", _MAX_JSON_BYTES
    )
    if final_payload != manifest_payload or final_snapshot != manifest_snapshot:
        raise EvidenceError("product-proof manifest changed during verification")
    root_after = root.lstat()
    if _state(root_after) != _state(root_before):
        raise EvidenceError("product-proof sidecar binding changed during verification")
    return "complete" if manifest["phase_status"] == PHASE_COMPLETE else "waiting"


__all__ = [
    "ARTIFACT_KINDS",
    "build_product_proof",
    "verify_completed_session",
    "verify_gate1_session",
    "verify_product_proof_session",
]
