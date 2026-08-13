"""Build and independently verify one private product-proof evidence sidecar."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pet_companion.identity.artifact_evidence import (
    VIEW_NAMES,
    verify_identity_artifact_bytes,
)
from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation.evidence_io import (
    DirectoryAnchor,
    FilePolicy,
    FileRecord,
    TreeLedger,
    binding_matches,
    copy_external_file,
    create_staging_directory,
    open_directory_anchor,
    publish_directory_no_replace,
    snapshot_external_file,
    write_bytes,
)
from pet_companion.validation.gate1_review import verify_gate1_session
from pet_companion.validation.p0_evidence import verify_completed_session
from pet_companion.validation.product_proof_artifacts import (
    ARTIFACT_KINDS,
    ARTIFACT_PATHS,
    CHECKLIST_FIELDS,
    MANIFEST_NAME,
    PHASE_COMPLETE,
    PHASE_WAITING,
    SCHEMA_VERSION,
    SENTINELS,
)
from pet_companion.validation.product_proof_artifacts import (
    MAX_FUTURE_CLOCK_SKEW_NS as _MAX_FUTURE_CLOCK_SKEW_NS,
)
from pet_companion.validation.product_proof_artifacts import (
    MAX_IMAGE_BYTES as _MAX_IMAGE_BYTES,
)
from pet_companion.validation.product_proof_artifacts import (
    MAX_JSON_BYTES as _MAX_JSON_BYTES,
)
from pet_companion.validation.product_proof_artifacts import (
    MAX_XML_BYTES as _MAX_XML_BYTES,
)
from pet_companion.validation.product_proof_artifacts import (
    artifact as _artifact,
)
from pet_companion.validation.product_proof_artifacts import (
    artifact_from_record as _artifact_from_record,
)
from pet_companion.validation.product_proof_artifacts import (
    artifact_policy as _artifact_policy,
)
from pet_companion.validation.product_proof_artifacts import (
    check_png as _check_png,
)
from pet_companion.validation.product_proof_artifacts import (
    check_recording_prefix as _check_recording_prefix,
)
from pet_companion.validation.product_proof_artifacts import (
    exact_record as _exact_record,
)
from pet_companion.validation.product_proof_artifacts import (
    parse_playmode as _parse_playmode,
)
from pet_companion.validation.product_proof_artifacts import (
    strict_json as _strict_json,
)
from pet_companion.validation.product_proof_artifacts import (
    utc as _utc,
)
from pet_companion.validation.product_proof_artifacts import (
    validate_manifest as _validate_manifest,
)

_PRE_PUBLISH_HOOK: object | None = None
_POST_PUBLISH_HOOK: object | None = None
_POST_PRODUCT_LEDGER_CAPTURE_HOOK: object | None = None
_PRODUCT_LEDGER_READ_HOOK: object | None = None


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path.expanduser()))


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _invoke_hook(hook: object | None, *args: object) -> None:
    if hook is not None:
        hook(*args)  # type: ignore[operator]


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


def _read_snapshot(path: Path, description: str, maximum: int) -> tuple[bytes, FileRecord]:
    snapshot = snapshot_external_file(
        path,
        FilePolicy(maximum, retain_payload=True, prefix_limit=128),
        description,
    )
    if snapshot.payload is None:
        raise EvidenceError(f"cannot retain {description}")
    return snapshot.payload, snapshot


def _write_file(
    root: Path | DirectoryAnchor,
    relative: str,
    payload: bytes,
    *,
    mtime_ns: int | None = None,
    retained_descriptors: list[int] | None = None,
) -> FileRecord:
    anchor = root if isinstance(root, DirectoryAnchor) else open_directory_anchor(root, "output")
    try:
        return write_bytes(
            anchor,
            relative,
            payload,
            mtime_ns=mtime_ns,
            retained_descriptors=retained_descriptors,
        )
    finally:
        if not isinstance(root, DirectoryAnchor):
            anchor.close()


def _close_owned_files(descriptors: list[int], *, sanitize: bool) -> None:
    for descriptor in reversed(descriptors):
        if sanitize:
            try:
                os.ftruncate(descriptor, 0)
            except OSError:
                pass
            try:
                os.fchmod(descriptor, 0)
            except OSError:
                pass
            try:
                os.fsync(descriptor)
            except OSError:
                pass
        try:
            os.close(descriptor)
        except OSError:
            pass
    descriptors.clear()


def _reference_manifest(
    session: Path,
    description: str,
    maximum: int = _MAX_JSON_BYTES,
) -> tuple[bytes, dict[str, object], FileRecord]:
    payload, snapshot = _read_snapshot(session / MANIFEST_NAME, f"{description} manifest", maximum)
    return payload, _strict_json(payload, f"{description} manifest"), snapshot


def _same_snapshot(path: Path, description: str, maximum: int, expected: FileRecord) -> None:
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
    gate_snapshot: FileRecord | None = None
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

    supplied_payloads: dict[str, tuple[bytes, FileRecord, Path, int]] = {}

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
    bundle_snapshots: dict[str, FileRecord] = {}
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
    recording_path: Path | None = None
    recording_snapshot: FileRecord | None = None
    if recording is not None:
        recording_path = _absolute(recording)
        if any(_is_within(recording_path, root) for root in excluded):
            raise EvidenceError("recording must be external and separate")
        recording_snapshot = snapshot_external_file(
            recording_path,
            _artifact_policy("recording"),
            "recording",
        )
        _check_recording_prefix(recording_snapshot.prefix, recording_snapshot.size)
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
    if recording_snapshot is not None and checklist_value is not None:
        recording_value = {
            "video_artifact": ARTIFACT_PATHS["recording"],
            "checklist_artifact": ARTIFACT_PATHS["recording_checklist"],
            "container": "iso-bmff-or-quicktime",
            "bytes": recording_snapshot.size,
            "sha256": recording_snapshot.sha256,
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
    parent_anchor: DirectoryAnchor | None = None
    staging_anchor: DirectoryAnchor | None = None
    published = False
    retained_descriptors: list[int] = []
    staging_ledger: TreeLedger | None = None
    try:
        parent_anchor = open_directory_anchor(parent, "product-proof output parent")
        staging_anchor, staging_name = create_staging_directory(parent_anchor, output.name)
        staging = staging_anchor.path
        artifacts: list[dict[str, object]] = []
        for kind, (payload, _snapshot, _path, _maximum) in supplied_payloads.items():
            _write_file(
                staging_anchor,
                ARTIFACT_PATHS[kind],
                payload,
                mtime_ns=_snapshot.mtime_ns if kind == "unity_playmode_xml" else None,
                retained_descriptors=retained_descriptors,
            )
            artifacts.append(_artifact(ARTIFACT_PATHS[kind], kind, payload))
        if recording_path is not None and recording_snapshot is not None:
            retained_recording = copy_external_file(
                recording_path,
                staging_anchor,
                ARTIFACT_PATHS["recording"],
                _artifact_policy("recording"),
                recording_snapshot,
                "recording",
                retained_descriptors=retained_descriptors,
            )
            artifacts.append(
                _artifact_from_record(
                    ARTIFACT_PATHS["recording"],
                    "recording",
                    retained_recording,
                )
            )
        if bundle_payloads:
            for name, kind in (
                ("manifest.json", "identity_manifest"),
                ("front.png", "identity_front"),
                ("three_quarter.png", "identity_three_quarter"),
                ("side.png", "identity_side"),
            ):
                payload = bundle_payloads[name]
                _write_file(
                    staging_anchor,
                    ARTIFACT_PATHS[kind],
                    payload,
                    retained_descriptors=retained_descriptors,
                )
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
        manifest_record = _write_file(
            staging_anchor,
            MANIFEST_NAME,
            manifest_payload,
            retained_descriptors=retained_descriptors,
        )
        owned_manifest_binding = (manifest_record.device, manifest_record.inode)
        if not retained_descriptors:
            raise EvidenceError("product-proof manifest ownership was not retained")
        retained_manifest = os.fstat(retained_descriptors[-1])
        if (retained_manifest.st_dev, retained_manifest.st_ino) != owned_manifest_binding:
            raise EvidenceError("product-proof manifest ownership binding changed")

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
        if (
            recording_path is not None
            and recording_snapshot is not None
            and (
                snapshot_external_file(
                    recording_path,
                    _artifact_policy("recording"),
                    "recording",
                )
                != recording_snapshot
            )
        ):
            raise EvidenceError("recording changed during product-proof construction")
        artifact_map_for_ledger = {str(item["path"]): item for item in artifacts}
        policies = {
            MANIFEST_NAME: FilePolicy(_MAX_JSON_BYTES, retain_payload=True, prefix_limit=128),
            **{
                relative: _artifact_policy(str(record["kind"]))
                for relative, record in artifact_map_for_ledger.items()
            },
        }
        staging_ledger = TreeLedger.capture(
            staging_anchor,
            policies,
            "product-proof staging sidecar",
            root_mode=0o700,
            directory_mode=None,
            file_mode=0o400,
            read_hook=_PRODUCT_LEDGER_READ_HOOK,  # type: ignore[arg-type]
        )
        _invoke_hook(_POST_PRODUCT_LEDGER_CAPTURE_HOOK, staging_ledger)
        staging_ledger.seal_directories()
        _invoke_hook(_PRE_PUBLISH_HOOK, staging, output)
        if not binding_matches(parent_anchor.descriptor, staging_name, staging_anchor):
            raise EvidenceError("product-proof staging binding changed before publication")
        publish_directory_no_replace(parent_anchor.descriptor, staging_name, output.name)
        staging_anchor.path = output
        if not binding_matches(parent_anchor.descriptor, output.name, staging_anchor):
            raise EvidenceError("product-proof output binding changed during publication")
        _invoke_hook(_POST_PUBLISH_HOOK, staging, output)
        if not binding_matches(parent_anchor.descriptor, output.name, staging_anchor):
            raise EvidenceError("product-proof output binding changed after publication")
        staging_ledger.revalidate("published product-proof sidecar")
        os.fchmod(staging_anchor.descriptor, 0o700)
        os.fsync(staging_anchor.descriptor)
        os.fsync(parent_anchor.descriptor)
        if not binding_matches(parent_anchor.descriptor, output.name, staging_anchor):
            raise EvidenceError("product-proof output binding changed after durability sync")
        verify_completed_session(engineering, repository)
        if gate1 is not None and verify_gate1_session(gate1, engineering, repository) != "passed":
            raise EvidenceError("supplied Gate 1 sidecar no longer passes")
        _same_snapshot(
            engineering / MANIFEST_NAME,
            "engineering manifest",
            _MAX_JSON_BYTES,
            engineering_snapshot,
        )
        if gate1 is not None and gate_snapshot is not None:
            _same_snapshot(gate1 / MANIFEST_NAME, "Gate 1 manifest", _MAX_JSON_BYTES, gate_snapshot)
        staging_ledger.revalidate("published product-proof sidecar after reference closure")
        if not binding_matches(parent_anchor.descriptor, output.name, staging_anchor):
            raise EvidenceError("product-proof output binding changed after reference closure")
        published = True
        return output
    except EvidenceError:
        raise
    except (OSError, TypeError, ValueError, KeyError, IndexError) as error:
        raise EvidenceError("cannot build private product-proof sidecar") from error
    finally:
        _close_owned_files(retained_descriptors, sanitize=not published)
        if staging_ledger is not None:
            staging_ledger.close()
        if staging_anchor is not None:
            staging_anchor.close()
        if parent_anchor is not None:
            parent_anchor.close()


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
    manifest: dict[str, object],
    artifact_map: dict[str, dict[str, object]],
    ledger: TreeLedger,
) -> tuple[dict[str, bytes], dict[str, FileRecord]]:
    payloads: dict[str, bytes] = {}
    snapshots: dict[str, FileRecord] = {}
    for relative, record in artifact_map.items():
        expected_kind = record.get("kind")
        if expected_kind not in ARTIFACT_KINDS:
            raise EvidenceError("product-proof artifact kind is invalid")
        snapshot = ledger.files[relative]
        if snapshot.mode != 0o400 or (snapshot.size, snapshot.sha256) != (
            record.get("bytes"),
            record.get("sha256"),
        ):
            raise EvidenceError("product-proof artifact metadata does not match bytes")
        if snapshot.payload is not None:
            payloads[relative] = snapshot.payload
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


def _verify_product_proof_session(
    session_dir: Path,
    engineering_session: Path,
    repository_root: Path,
    *,
    gate1_session: Path | None = None,
    resources: list[object],
) -> Literal["complete", "waiting"]:
    """Independently re-derive all facts in one sealed private sidecar."""

    repository = _safe_existing_directory(repository_root, "repository")
    engineering = _safe_existing_directory(engineering_session, "engineering session")
    root = _safe_existing_directory(session_dir, "product-proof sidecar")
    root_anchor = open_directory_anchor(root, "product-proof sidecar")
    resources.append(root_anchor)
    if stat.S_IMODE(root.lstat().st_mode) != 0o700:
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
    gate: Path | None = None
    gate_snapshot: FileRecord | None = None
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
    policies = {
        MANIFEST_NAME: FilePolicy(_MAX_JSON_BYTES, retain_payload=True, prefix_limit=128),
        **{
            relative: _artifact_policy(str(record["kind"]))
            for relative, record in artifact_map.items()
        },
    }
    ledger = TreeLedger.capture(
        root_anchor,
        policies,
        "product-proof sidecar",
        root_mode=0o700,
        directory_mode=0o500,
        file_mode=0o400,
        read_hook=_PRODUCT_LEDGER_READ_HOOK,  # type: ignore[arg-type]
    )
    resources.append(ledger)
    retained_manifest = ledger.files[MANIFEST_NAME]
    if retained_manifest != manifest_snapshot or retained_manifest.payload != manifest_payload:
        raise EvidenceError("product-proof manifest changed during anchored capture")
    _invoke_hook(_POST_PRODUCT_LEDGER_CAPTURE_HOOK, ledger)
    payloads, snapshots = _verify_component_cross_references(manifest, artifact_map, ledger)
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

    authorization_value = (
        _exact_record(
            artifact_payload("authorization_record"),
            "authorization record",
            ("recorded_at_utc", "source_use_authorized"),
            "recorded_at_utc",
        )
        if "authorization_record" in kind_map
        else None
    )
    if manifest["authorization"] is not None:
        if authorization_value is None:
            raise EvidenceError("authorization summary requires its record artifact")
        expected = {
            key: manifest["authorization"][key]
            for key in authorization_value  # type: ignore[index]
        }
        if authorization_value != expected:
            raise EvidenceError("authorization summary does not match record")
    owner_value = (
        _exact_record(
            artifact_payload("owner_review_record"),
            "owner likeness review",
            ("reviewed_at_utc", "likeness_accepted"),
            "reviewed_at_utc",
        )
        if "owner_review_record" in kind_map
        else None
    )
    if manifest["owner_review"] is not None:
        if owner_value is None:
            raise EvidenceError("owner-review summary requires its record artifact")
        expected = {
            key: manifest["owner_review"][key]
            for key in owner_value  # type: ignore[index]
        }
        if owner_value != expected:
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
    actual_unity = None
    if "unity_playmode_xml" in kind_map:
        unity_path = artifact_path("unity_playmode_xml")
        unity_snapshot = snapshots[unity_path]
        if unity_snapshot.mtime_ns < unity_not_before_ns:
            raise EvidenceError("Unity PlayMode XML is stale")
        if unity_snapshot.mtime_ns > time.time_ns() + _MAX_FUTURE_CLOCK_SKEW_NS:
            raise EvidenceError("Unity PlayMode XML timestamp is too far in the future")
        actual_unity = _parse_playmode(payloads[unity_path], unity_path)
    if manifest["unity"] is not None:
        if actual_unity is None:
            raise EvidenceError("Unity summary requires its PlayMode XML artifact")
        if actual_unity != manifest["unity"]:
            raise EvidenceError("Unity summary does not match PlayMode XML")
    video_record = snapshots[artifact_path("recording")] if "recording" in kind_map else None
    if video_record is not None:
        _check_recording_prefix(video_record.prefix, video_record.size)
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
        if video_record is None or checklist_value is None:
            raise EvidenceError("recording summary requires video and checklist artifacts")
        recording_value = manifest["recording"]
        if (
            checklist_value != recording_value["checklist"]  # type: ignore[index]
            or video_record.size != recording_value["bytes"]  # type: ignore[index]
            or video_record.sha256 != recording_value["sha256"]  # type: ignore[index]
            or kind_map["recording"].get("bytes") != recording_value["bytes"]  # type: ignore[index]
            or kind_map["recording"].get("sha256") != recording_value["sha256"]  # type: ignore[index]
        ):
            raise EvidenceError("recording summary does not match private artifacts")

    verify_completed_session(engineering, repository)
    if gate_reference is not None and (
        gate is None or verify_gate1_session(gate, engineering, repository) != "passed"
    ):
        raise EvidenceError("referenced Gate 1 sidecar no longer passes")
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
    ledger.revalidate("product-proof sidecar")
    root_anchor.verify()
    return "complete" if manifest["phase_status"] == PHASE_COMPLETE else "waiting"


def verify_product_proof_session(
    session_dir: Path,
    engineering_session: Path,
    repository_root: Path,
    *,
    gate1_session: Path | None = None,
) -> Literal["complete", "waiting"]:
    """Independently re-derive all facts in one sealed private sidecar."""

    resources: list[object] = []
    try:
        return _verify_product_proof_session(
            session_dir,
            engineering_session,
            repository_root,
            gate1_session=gate1_session,
            resources=resources,
        )
    finally:
        for resource in reversed(resources):
            resource.close()  # type: ignore[attr-defined]


__all__ = [
    "ARTIFACT_KINDS",
    "build_product_proof",
    "verify_completed_session",
    "verify_gate1_session",
    "verify_product_proof_session",
]
