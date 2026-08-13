from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import zipfile
from copy import deepcopy
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import ModuleType

import pytest
from PIL import Image

from pet_companion.identity.artifact_evidence import verify_identity_bundle
from pet_companion.identity.evidence import EvidenceError
from pet_companion.validation import evidence_io, product_proof

REPOSITORY = Path(__file__).parents[1].resolve()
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


def _script(name: str) -> ModuleType:
    path = REPOSITORY / "scripts" / f"{name}.py"
    if not path.is_file():
        pytest.fail(f"scripts/{name}.py does not exist", pytrace=False)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_committed_product_cli_repository(
    tmp_path: Path,
    script_name: str,
) -> Path:
    repository = tmp_path / f"{script_name}-repository"
    script = repository / "scripts" / f"{script_name}.py"
    script.parent.mkdir(parents=True)
    script.write_bytes((REPOSITORY / "scripts" / f"{script_name}.py").read_bytes())
    files = {
        "src/pet_companion/__init__.py": "",
        "src/pet_companion/identity/__init__.py": "",
        "src/pet_companion/identity/evidence.py": ("class EvidenceError(Exception):\n    pass\n"),
        "src/pet_companion/validation/__init__.py": "",
        "src/pet_companion/validation/product_proof.py": (
            "from pathlib import Path\n"
            "from pet_companion.identity.evidence import EvidenceError\n"
            "def build_product_proof(**values):\n"
            "    output = Path(values['output_dir'])\n"
            "    if output.name == 'error': raise EvidenceError('bad proof')\n"
            "    if output.name == 'unexpected': raise KeyError('/private/example')\n"
            "    if output.name == 'protocol': print('/private/example')\n"
            "    output.mkdir()\n"
            "    return output\n"
            "def verify_product_proof_session(session, *_args, **_kwargs):\n"
            "    outcome = Path(session).name\n"
            "    if outcome == 'error': raise EvidenceError('bad proof')\n"
            "    if outcome == 'unexpected': raise KeyError('/private/example')\n"
            "    if outcome == 'protocol': print('/private/example'); return 'complete'\n"
            "    return outcome\n"
        ),
        "contracts/placeholder.json": "{}\n",
    }
    for relative, payload in files.items():
        target = repository / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "proof@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.name", "Product Proof Test"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-qm", "fixture"],
        check=True,
    )
    return repository


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    with Image.new("RGB", (3, 2), color=color) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _write_identity_bundle(root: Path) -> tuple[Path, Path]:
    source = root / "private-source.png"
    source_payload = _png_bytes((20, 30, 40))
    source.write_bytes(source_payload)
    bundle = root / "private-bundle"
    bundle.mkdir()
    views: list[dict[str, object]] = []
    for index, view in enumerate(("front", "three_quarter", "side"), start=1):
        payload = _png_bytes((index, index + 1, index + 2))
        (bundle / f"{view}.png").write_bytes(payload)
        views.append(
            {
                "name": view,
                "file": f"{view}.png",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "width": 3,
                "height": 2,
            }
        )
    (bundle / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "source_sha256": hashlib.sha256(source_payload).hexdigest(),
                "sheet_sha256": "a" * 64,
                "mime_type": "image/png",
                "views": views,
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return source, bundle


def _write_playmode_xml(path: Path) -> None:
    cases = "".join(
        f'<test-case name="{name}" fullname="ProductProof.{name}" result="Passed" />'
        for name in SENTINELS
    )
    path.write_text(
        '<test-run testcasecount="4" total="4" passed="4" failed="0" skipped="0" '
        f'inconclusive="0" result="Passed" unity-version="6000.3.20f1">{cases}</test-run>',
        encoding="utf-8",
    )


@pytest.fixture
def private_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    engineering = tmp_path / "engineering-session"
    engineering.mkdir()
    (engineering / "manifest.json").write_text(
        json.dumps(
            {
                "session_id": engineering.name,
                "created_at_utc": "2026-08-12T00:00:00Z",
                "repository": {"commit": "a" * 40},
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    gate1 = tmp_path / "gate1-session"
    gate1.mkdir()
    (gate1 / "manifest.json").write_text(
        json.dumps(
            {
                "review_session_id": gate1.name,
                "created_at_utc": "2026-08-12T00:30:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    authorization = tmp_path / "authorization.json"
    authorization.write_text(
        json.dumps({"recorded_at_utc": "2026-08-12T01:02:03Z", "source_use_authorized": True}),
        encoding="utf-8",
    )
    owner_review = tmp_path / "owner-review.json"
    owner_review.write_text(
        json.dumps({"reviewed_at_utc": "2026-08-12T01:03:04Z", "likeness_accepted": True}),
        encoding="utf-8",
    )
    source, bundle = _write_identity_bundle(tmp_path)
    playmode = tmp_path / "playmode.xml"
    _write_playmode_xml(playmode)
    recording = tmp_path / "demo.mov"
    recording.write_bytes(b"\x00\x00\x00\x18ftypqt  " + b"private-recording")
    checklist = tmp_path / "checklist.json"
    checklist.write_text(json.dumps(dict.fromkeys(CHECKLIST_FIELDS, True)), encoding="utf-8")
    monkeypatch.setattr(product_proof, "verify_completed_session", lambda *_args: object())
    monkeypatch.setattr(product_proof, "verify_gate1_session", lambda *_args: "passed")
    return {
        "engineering_session": engineering,
        "gate1_session": gate1,
        "authorization_record": authorization,
        "owner_review_record": owner_review,
        "source": source,
        "bundle_dir": bundle,
        "playmode_xml": playmode,
        "recording": recording,
        "checklist": checklist,
    }


def _build_complete(tmp_path: Path, private_inputs: dict[str, Path]) -> Path:
    output = tmp_path / "private-proof"
    product_proof.build_product_proof(
        output_dir=output,
        repository_root=REPOSITORY,
        **private_inputs,
    )
    return output


def _snapshot(root: Path) -> tuple[tuple[str, int, str], ...]:
    values: list[tuple[str, int, str]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            values.append(
                (
                    relative,
                    stat.S_IMODE(path.stat().st_mode),
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
            )
        else:
            values.append((relative + "/", stat.S_IMODE(path.stat().st_mode), ""))
    return tuple(values)


def _replace_sealed_artifact(output: Path, kind: str, payload: bytes) -> None:
    manifest_path = output / "manifest.json"
    os.chmod(manifest_path, 0o600)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    record = next(item for item in manifest["artifacts"] if item["kind"] == kind)
    artifact_path = output / record["path"]
    os.chmod(artifact_path, 0o600)
    artifact_path.write_bytes(payload)
    os.chmod(artifact_path, 0o400)
    record["bytes"] = len(payload)
    record["sha256"] = hashlib.sha256(payload).hexdigest()
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o400)


def _rewrite_manifest(output: Path, mutation: object) -> None:
    manifest_path = output / "manifest.json"
    os.chmod(manifest_path, 0o600)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    mutation(manifest)  # type: ignore[operator]
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o400)


def test_verify_identity_bundle_accepts_exact_single_bundle(tmp_path: Path) -> None:
    source, bundle = _write_identity_bundle(tmp_path)

    evidence = verify_identity_bundle(source, bundle)

    assert evidence.run_ids == (bundle.name,)
    assert evidence.view_count == 3


def test_builder_seals_complete_private_sidecar_without_product_go(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    source_before = private_inputs["source"].read_bytes()
    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["phase_status"] == "complete_waiting_for_owner_confirmation"
    assert manifest["owner_final_confirmation"] is False
    assert len(manifest["artifacts"]) == 10
    assert {item["kind"] for item in manifest["artifacts"]} == set(product_proof.ARTIFACT_KINDS)
    assert private_inputs["source"].read_bytes() == source_before
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert all(
        stat.S_IMODE(path.stat().st_mode) == 0o400 for path in output.rglob("*") if path.is_file()
    )
    assert "product_gate" not in manifest
    assert str(manifest).find(hashlib.sha256(source_before).hexdigest()) >= 0


def test_builder_with_missing_optional_media_seals_waiting(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    output = tmp_path / "waiting-proof"

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=output,
        repository_root=REPOSITORY,
    )

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["artifacts"] == []
    assert all(
        manifest[field] is None
        for field in (
            "gate1_evidence",
            "authorization",
            "owner_review",
            "private_identity",
            "unity",
            "recording",
        )
    )


def test_false_checklist_is_valid_waiting_not_complete(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    checklist = private_inputs["checklist"]
    values = json.loads(checklist.read_text(encoding="utf-8"))
    values["offline_source"] = False
    checklist.write_text(json.dumps(values), encoding="utf-8")

    output = _build_complete(tmp_path, private_inputs)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"


def test_missing_sentinel_is_valid_waiting_not_complete(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    playmode = private_inputs["playmode_xml"]
    payload = playmode.read_text(encoding="utf-8").replace(
        '<test-case name="AutonomousSourceIsVisible" '
        'fullname="ProductProof.AutonomousSourceIsVisible" result="Passed" />',
        "",
    )
    payload = payload.replace('testcasecount="4"', 'testcasecount="3"')
    payload = payload.replace('total="4"', 'total="3"').replace('passed="4"', 'passed="3"')
    playmode.write_text(payload, encoding="utf-8")

    output = _build_complete(tmp_path, private_inputs)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["unity"]["sentinels"] == list(SENTINELS[:-1])


def test_consistent_failed_playmode_run_is_valid_waiting(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    playmode = private_inputs["playmode_xml"]
    payload = playmode.read_text(encoding="utf-8")
    payload = payload.replace(
        "</test-run>",
        '<test-case name="OrdinaryFailure" result="Failed" /></test-run>',
    )
    payload = payload.replace('testcasecount="4"', 'testcasecount="5"')
    payload = payload.replace('total="4"', 'total="5"').replace('passed="4"', 'passed="4"')
    payload = payload.replace('failed="0"', 'failed="1"').replace(
        'result="Passed" unity-version=', 'result="Failed" unity-version='
    )
    playmode.write_text(payload, encoding="utf-8")

    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["unity"]["failures"] == 1
    assert manifest["unity"]["sentinels"] == list(SENTINELS)
    assert (
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )
        == "waiting"
    )


@pytest.mark.parametrize(
    ("case_result", "root_result", "count_name"),
    [("Skipped", "Skipped", "skipped"), ("Inconclusive", "Inconclusive", "inconclusive")],
)
def test_consistent_nonpassing_playmode_boundary_is_valid_waiting(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    case_result: str,
    root_result: str,
    count_name: str,
) -> None:
    playmode = private_inputs["playmode_xml"]
    payload = playmode.read_text(encoding="utf-8")
    payload = payload.replace(
        "</test-run>",
        f'<test-case name="Ordinary{case_result}" result="{case_result}" /></test-run>',
    )
    payload = payload.replace('testcasecount="4"', 'testcasecount="5"')
    payload = payload.replace('total="4"', 'total="5"')
    payload = payload.replace(f'{count_name}="0"', f'{count_name}="1"')
    payload = payload.replace(
        'result="Passed" unity-version=', f'result="{root_result}" unity-version='
    )
    playmode.write_text(payload, encoding="utf-8")

    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["unity"][count_name] == 1
    assert (
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )
        == "waiting"
    )


def test_source_without_bundle_is_copied_as_valid_waiting_media(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    output = tmp_path / "source-only-proof"

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        source=private_inputs["source"],
        output_dir=output,
        repository_root=REPOSITORY,
    )

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["private_identity"] is None
    assert [(item["path"], item["kind"]) for item in manifest["artifacts"]] == [
        ("identity/source.png", "real_cat_source")
    ]


def test_verifier_semantically_validates_orphan_real_cat_source(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    output = tmp_path / "source-only-proof"
    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        source=private_inputs["source"],
        output_dir=output,
        repository_root=REPOSITORY,
    )
    _replace_sealed_artifact(output, "real_cat_source", b"not-a-png")

    with pytest.raises(EvidenceError, match="PNG|image|source"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
        )


def test_bundle_without_source_is_valid_verified_waiting_media(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    output = tmp_path / "bundle-only-proof"

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        bundle_dir=private_inputs["bundle_dir"],
        output_dir=output,
        repository_root=REPOSITORY,
    )

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["private_identity"] is None
    assert {item["kind"] for item in manifest["artifacts"]} == {
        "identity_manifest",
        "identity_front",
        "identity_three_quarter",
        "identity_side",
    }
    assert (
        product_proof.verify_product_proof_session(
            output, private_inputs["engineering_session"], REPOSITORY
        )
        == "waiting"
    )


@pytest.mark.parametrize(
    ("kind", "input_name", "invalid_payload"),
    [
        ("recording", "recording", b"not-a-recording"),
        (
            "recording_checklist",
            "checklist",
            json.dumps(dict.fromkeys(CHECKLIST_FIELDS[:-1], True)).encode("utf-8"),
        ),
    ],
)
def test_verifier_semantically_validates_orphan_recording_artifacts(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    kind: str,
    input_name: str,
    invalid_payload: bytes,
) -> None:
    output = tmp_path / f"{kind}-only-proof"
    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=output,
        repository_root=REPOSITORY,
        **{input_name: private_inputs[input_name]},
    )
    _replace_sealed_artifact(output, kind, invalid_payload)

    with pytest.raises(EvidenceError, match="recording|checklist"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
        )


@pytest.mark.parametrize(
    ("kind", "input_name", "component", "invalid_payload"),
    [
        ("authorization_record", "authorization_record", "authorization", b"not-json"),
        (
            "owner_review_record",
            "owner_review_record",
            "owner_review",
            b'{"reviewed_at_utc":"2026-08-12T01:03:04Z"}',
        ),
        ("unity_playmode_xml", "playmode_xml", "unity", b"<not-test-run />"),
    ],
)
def test_verifier_semantically_validates_orphan_structured_artifacts(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    kind: str,
    input_name: str,
    component: str,
    invalid_payload: bytes,
) -> None:
    output = tmp_path / f"{kind}-only-proof"
    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=output,
        repository_root=REPOSITORY,
        **{input_name: private_inputs[input_name]},
    )
    _rewrite_manifest(output, lambda manifest: manifest.__setitem__(component, None))
    _replace_sealed_artifact(output, kind, invalid_payload)

    with pytest.raises(EvidenceError):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
        )


def test_bundle_without_source_still_requires_exact_inventory(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    (private_inputs["bundle_dir"] / "extra.png").write_bytes(_png_bytes((9, 9, 9)))

    with pytest.raises(EvidenceError, match="inventory|exact"):
        product_proof.build_product_proof(
            engineering_session=private_inputs["engineering_session"],
            bundle_dir=private_inputs["bundle_dir"],
            output_dir=tmp_path / "bundle-only-proof",
            repository_root=REPOSITORY,
        )


@pytest.mark.parametrize(
    "field",
    [
        "authorization_record",
        "owner_review_record",
        "source",
        "bundle_dir",
        "playmode_xml",
        "recording",
        "checklist",
    ],
)
def test_private_inputs_must_be_outside_repository_and_evidence_roots(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    field: str,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    candidate = private_inputs[field]
    inside = repository / candidate.name
    if candidate.is_dir():
        import shutil

        shutil.copytree(candidate, inside)
    else:
        inside.write_bytes(candidate.read_bytes())
    private_inputs[field] = inside
    output = tmp_path / "rejected-proof"

    with pytest.raises(EvidenceError, match="external|separate"):
        product_proof.build_product_proof(
            output_dir=output,
            repository_root=repository,
            **private_inputs,
        )

    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize(
    ("field", "root_field"),
    [("source", "engineering_session"), ("authorization_record", "gate1_session")],
)
def test_private_inputs_must_be_outside_referenced_evidence_roots(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    field: str,
    root_field: str,
) -> None:
    root = private_inputs[root_field]
    os.chmod(root, 0o700)
    inside = root / private_inputs[field].name
    inside.write_bytes(private_inputs[field].read_bytes())
    private_inputs[field] = inside

    with pytest.raises(EvidenceError, match="external|separate"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "rejected-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


def test_partial_optional_components_are_retained_as_waiting(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    output = tmp_path / "partial-proof"

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        authorization_record=private_inputs["authorization_record"],
        recording=private_inputs["recording"],
        output_dir=output,
        repository_root=REPOSITORY,
    )

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest["authorization"]["source_use_authorized"] is True
    assert manifest["recording"] is None
    assert {item["kind"] for item in manifest["artifacts"]} == {
        "authorization_record",
        "recording",
    }


@pytest.mark.parametrize(
    ("field", "payload"),
    [
        ("authorization_record", {"recorded_at_utc": "bad", "source_use_authorized": True}),
        ("owner_review_record", {"reviewed_at_utc": "2026-08-12T01:03:04Z"}),
        ("checklist", {"front": True}),
    ],
)
def test_supplied_malformed_json_is_integrity_error_and_leaves_no_manifest(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    field: str,
    payload: dict[str, object],
) -> None:
    private_inputs[field].write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "private-proof"

    with pytest.raises(EvidenceError):
        product_proof.build_product_proof(
            output_dir=output,
            repository_root=REPOSITORY,
            **private_inputs,
        )

    assert not (output / "manifest.json").exists()


def test_supplied_failed_gate1_is_rejected(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(product_proof, "verify_gate1_session", lambda *_args: "failed")

    with pytest.raises(EvidenceError, match="Gate 1"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


@pytest.mark.parametrize("mutation", ["artifact", "recording-summary", "identity-summary"])
def test_independent_verifier_rejects_tampering_or_cross_reference_mismatch(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    mutation: str,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    os.chmod(output, 0o700)
    if mutation == "artifact":
        target = output / "recording/demo.mov"
        os.chmod(target, 0o600)
        target.write_bytes(target.read_bytes() + b"tampered")
        os.chmod(target, 0o400)
    else:
        manifest_path = output / "manifest.json"
        os.chmod(manifest_path, 0o600)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if mutation == "recording-summary":
            manifest["recording"]["bytes"] += 1
        else:
            manifest["private_identity"]["views"][0]["width"] += 1
        manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        os.chmod(manifest_path, 0o400)
    os.chmod(output, 0o700)

    with pytest.raises(EvidenceError):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )


def test_independent_verifier_returns_complete_and_waiting(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    complete = _build_complete(tmp_path, private_inputs)
    waiting = tmp_path / "waiting-proof"
    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=waiting,
        repository_root=REPOSITORY,
    )

    assert (
        product_proof.verify_product_proof_session(
            complete,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )
        == "complete"
    )
    assert (
        product_proof.verify_product_proof_session(
            waiting, private_inputs["engineering_session"], REPOSITORY
        )
        == "waiting"
    )


def test_recording_requires_ftyp_magic(tmp_path: Path, private_inputs: dict[str, Path]) -> None:
    private_inputs["recording"].write_bytes(b"not-a-movie")

    with pytest.raises(EvidenceError, match="recording"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


@pytest.mark.parametrize("unsafe_kind", ["symlink", "hardlink"])
def test_recording_must_be_single_link_regular_non_symlink(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    unsafe_kind: str,
) -> None:
    original = private_inputs["recording"]
    unsafe = tmp_path / "unsafe.mov"
    if unsafe_kind == "symlink":
        unsafe.symlink_to(original)
    else:
        os.link(original, unsafe)
    private_inputs["recording"] = unsafe

    with pytest.raises(EvidenceError, match="single-link|symlink"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


def test_supplied_malformed_or_unsafe_playmode_xml_is_integrity_error(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    private_inputs["playmode_xml"].write_bytes(
        b'<!DOCTYPE x [<!ENTITY e "bad">]><test-run testcasecount="1">&e;</test-run>'
    )

    with pytest.raises(EvidenceError, match="XML"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


def test_playmode_xml_must_be_recent(tmp_path: Path, private_inputs: dict[str, Path]) -> None:
    old = datetime(2000, 1, 1, tzinfo=UTC).timestamp()
    os.utime(private_inputs["playmode_xml"], (old, old))

    with pytest.raises(EvidenceError, match="fresh|old|stale"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


@pytest.mark.parametrize("problem", ["child-failed", "count-mismatch", "duplicate-sentinel"])
def test_playmode_xml_requires_consistent_case_semantics(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    problem: str,
) -> None:
    path = private_inputs["playmode_xml"]
    payload = path.read_text(encoding="utf-8")
    if problem == "child-failed":
        payload = payload.replace('result="Passed" />', 'result="Failed" />', 1)
    elif problem == "count-mismatch":
        payload = payload.replace('testcasecount="4"', 'testcasecount="5"')
    else:
        payload = (
            payload.replace(
                "</test-run>",
                '<test-case name="LoadsExternalIdentityBundle" result="Passed" /></test-run>',
            )
            .replace('testcasecount="4"', 'testcasecount="5"')
            .replace('total="4"', 'total="5"')
        )
        payload = payload.replace('passed="4"', 'passed="5"')
    path.write_text(payload, encoding="utf-8")

    with pytest.raises(EvidenceError, match="Unity|sentinel|count|non-passing"):
        product_proof.build_product_proof(
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
            **private_inputs,
        )


def test_output_must_be_fresh_and_outside_repository_and_evidence_roots(
    tmp_path: Path, private_inputs: dict[str, Path]
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(EvidenceError):
        product_proof.build_product_proof(
            engineering_session=private_inputs["engineering_session"],
            output_dir=existing,
            repository_root=REPOSITORY,
        )
    with pytest.raises(EvidenceError):
        product_proof.build_product_proof(
            engineering_session=private_inputs["engineering_session"],
            output_dir=REPOSITORY / "private-proof",
            repository_root=REPOSITORY,
        )


def test_build_preserves_reference_sessions_and_writes_manifest_last(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering_before = _snapshot(private_inputs["engineering_session"])
    gate1_before = _snapshot(private_inputs["gate1_session"])
    order: list[str] = []
    original_write = product_proof._write_file

    def record_write(
        root: Path,
        relative: str,
        payload: bytes,
        *,
        mtime_ns: int | None = None,
        retained_descriptors: list[int] | None = None,
    ) -> object:
        order.append(relative)
        return original_write(
            root,
            relative,
            payload,
            mtime_ns=mtime_ns,
            retained_descriptors=retained_descriptors,
        )

    monkeypatch.setattr(product_proof, "_write_file", record_write)

    _build_complete(tmp_path, private_inputs)

    assert order[-1] == "manifest.json"
    assert _snapshot(private_inputs["engineering_session"]) == engineering_before
    assert _snapshot(private_inputs["gate1_session"]) == gate1_before


@pytest.mark.parametrize("reference", ["engineering", "gate1"])
def test_builder_reverifies_complete_reference_before_publication(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
) -> None:
    calls = 0

    if reference == "engineering":

        def verify_engineering(*_args: object) -> object:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise EvidenceError("engineering tree changed")
            return object()

        monkeypatch.setattr(product_proof, "verify_completed_session", verify_engineering)
    else:

        def verify_gate(*_args: object) -> str:
            nonlocal calls
            calls += 1
            return "passed" if calls == 1 else "failed"

        monkeypatch.setattr(product_proof, "verify_gate1_session", verify_gate)

    output = tmp_path / f"{reference}-changed-proof"
    with pytest.raises(EvidenceError, match="changed|pass|reference"):
        product_proof.build_product_proof(
            output_dir=output,
            repository_root=REPOSITORY,
            **private_inputs,
        )

    assert calls == 2
    manifest = output / "manifest.json"
    assert not manifest.exists() or (
        manifest.stat().st_size == 0 and stat.S_IMODE(manifest.stat().st_mode) == 0
    )


@pytest.mark.parametrize("reference", ["engineering", "gate1"])
def test_verifier_reverifies_complete_reference_after_product_reads(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    calls = 0

    if reference == "engineering":

        def verify_engineering(*_args: object) -> object:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise EvidenceError("engineering tree changed")
            return object()

        monkeypatch.setattr(product_proof, "verify_completed_session", verify_engineering)
    else:

        def verify_gate(*_args: object) -> str:
            nonlocal calls
            calls += 1
            return "passed" if calls == 1 else "failed"

        monkeypatch.setattr(product_proof, "verify_gate1_session", verify_gate)

    with pytest.raises(EvidenceError, match="changed|pass|reference"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )

    assert calls == 2


def test_publish_rejects_rebound_staging_and_preserves_competitor(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competitor_marker: Path | None = None

    def replace_staging(staging: Path, _output: Path) -> None:
        nonlocal competitor_marker
        moved = staging.with_name(staging.name + "-owned-moved")
        staging.rename(moved)
        staging.mkdir(mode=0o700)
        competitor_marker = staging / "competitor.txt"
        competitor_marker.write_text("keep", encoding="utf-8")

    monkeypatch.setattr(product_proof, "_PRE_PUBLISH_HOOK", replace_staging, raising=False)

    with pytest.raises(EvidenceError):
        _build_complete(tmp_path, private_inputs)

    assert competitor_marker is not None
    assert competitor_marker.read_text(encoding="utf-8") == "keep"


def test_failed_post_publish_rollback_preserves_replacement_output(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "private-proof"
    competitor_marker = output / "competitor.txt"

    def replace_output(_staging: Path, published: Path) -> None:
        published.rename(tmp_path / "owned-published-moved")
        published.mkdir(mode=0o700)
        competitor_marker.write_text("keep", encoding="utf-8")
        raise OSError("injected post-publish durability failure")

    monkeypatch.setattr(product_proof, "_POST_PUBLISH_HOOK", replace_output, raising=False)

    with pytest.raises(EvidenceError):
        _build_complete(tmp_path, private_inputs)

    assert competitor_marker.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("failure_point", ["prepublish", "postpublish"])
def test_failed_build_sanitizes_only_builder_owned_files_and_closes_descriptors(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
) -> None:
    owned = tmp_path / f"owned-{failure_point}"
    competitor = tmp_path / f"competitor-{failure_point}.txt"
    sanitized_descriptors: list[int] = []
    original_ftruncate = product_proof.os.ftruncate

    def record_sanitize(descriptor: int, length: int) -> None:
        assert length == 0
        original_ftruncate(descriptor, length)
        sanitized_descriptors.append(descriptor)

    def fail_before_publish(staging: Path, _published: Path) -> None:
        staging.rename(owned)
        staging.mkdir(mode=0o700)
        competitor.write_bytes(b"competitor-private-bytes")
        (staging / "competitor.txt").write_bytes(competitor.read_bytes())

    def fail_after_publish(_staging: Path, published: Path) -> None:
        published.rename(owned)
        published.mkdir(mode=0o700)
        competitor.write_bytes(b"competitor-private-bytes")
        (published / "competitor.txt").write_bytes(competitor.read_bytes())
        raise OSError("injected post-publish failure")

    monkeypatch.setattr(product_proof.os, "ftruncate", record_sanitize)
    monkeypatch.setattr(
        product_proof,
        "_PRE_PUBLISH_HOOK" if failure_point == "prepublish" else "_POST_PUBLISH_HOOK",
        fail_before_publish if failure_point == "prepublish" else fail_after_publish,
        raising=False,
    )

    with pytest.raises(EvidenceError):
        _build_complete(tmp_path, private_inputs)

    owned_files = [path for path in owned.rglob("*") if path.is_file()]
    assert owned_files
    assert all(path.stat().st_size == 0 for path in owned_files)
    assert all(stat.S_IMODE(path.stat().st_mode) == 0 for path in owned_files)
    assert competitor.read_bytes() == b"competitor-private-bytes"
    assert sanitized_descriptors
    for descriptor in sanitized_descriptors:
        with pytest.raises(OSError):
            os.fstat(descriptor)


def test_manifest_rebinding_does_not_adopt_or_delete_competitor(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competitor_payload = b"competitor manifest must remain"
    original_write = product_proof._write_file
    competitor: Path | None = None
    owned_manifest: Path | None = None

    def replace_manifest_after_write(
        root: object,
        relative: str,
        payload: bytes,
        *,
        mtime_ns: int | None = None,
        retained_descriptors: list[int] | None = None,
    ) -> object:
        nonlocal competitor, owned_manifest
        options: dict[str, object] = {"mtime_ns": mtime_ns}
        if retained_descriptors is not None:
            options["retained_descriptors"] = retained_descriptors
        record = original_write(root, relative, payload, **options)
        if relative == "manifest.json":
            root_path = root.path  # type: ignore[attr-defined]
            competitor = root_path / relative
            owned_manifest = root_path / "manifest-owned-moved.json"
            competitor.rename(owned_manifest)
            competitor.write_bytes(competitor_payload)
            competitor.chmod(0o400)
        return record

    monkeypatch.setattr(product_proof, "_write_file", replace_manifest_after_write)

    with pytest.raises(EvidenceError):
        _build_complete(tmp_path, private_inputs)

    assert competitor is not None and competitor.read_bytes() == competitor_payload
    assert owned_manifest is not None and owned_manifest.stat().st_size == 0
    assert stat.S_IMODE(owned_manifest.stat().st_mode) == 0


def test_write_file_applies_timestamp_before_seal_and_final_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    original_utime = product_proof.os.utime
    original_fchmod = product_proof.os.fchmod
    original_fsync = product_proof.os.fsync

    def record_utime(*args: object, **kwargs: object) -> None:
        events.append("utime")
        original_utime(*args, **kwargs)

    def record_fchmod(*args: object, **kwargs: object) -> None:
        events.append("fchmod")
        original_fchmod(*args, **kwargs)

    def record_fsync(*args: object, **kwargs: object) -> None:
        events.append("fsync")
        original_fsync(*args, **kwargs)

    monkeypatch.setattr(product_proof.os, "utime", record_utime)
    monkeypatch.setattr(product_proof.os, "fchmod", record_fchmod)
    monkeypatch.setattr(product_proof.os, "fsync", record_fsync)

    product_proof._write_file(tmp_path, "unity/playmode.xml", b"proof", mtime_ns=1_000_000_000)

    timestamp = events.index("utime")
    seal = events.index("fchmod", timestamp)
    durable = events.index("fsync", seal)
    assert timestamp < seal < durable


def test_staging_creation_failure_closes_anchor_without_path_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchor = evidence_io.open_directory_anchor(tmp_path, "parent")
    opened: list[int] = []
    original_fsync = evidence_io.os.fsync
    original_fstat = evidence_io.os.fstat
    original_rmdir = evidence_io.os.rmdir

    def fail_staging_fsync(descriptor: int) -> None:
        metadata = original_fstat(descriptor)
        if stat.S_ISDIR(metadata.st_mode) and (metadata.st_dev, metadata.st_ino) != (
            anchor.device,
            anchor.inode,
        ):
            opened.append(descriptor)
            raise OSError("injected staging fsync failure")
        original_fsync(descriptor)

    monkeypatch.setattr(evidence_io.os, "fsync", fail_staging_fsync)
    monkeypatch.setattr(
        evidence_io.os,
        "rmdir",
        lambda *_args, **_kwargs: pytest.fail("staging cleanup must not delete by pathname"),
    )
    try:
        with pytest.raises(EvidenceError):
            evidence_io.create_staging_directory(anchor, "proof")
    finally:
        anchor.close()

    residue = list(tmp_path.iterdir())
    assert len(residue) == 1
    assert residue[0].is_dir()
    assert stat.S_IMODE(residue[0].stat().st_mode) == 0
    assert opened
    for descriptor in opened:
        with pytest.raises(OSError):
            os.fstat(descriptor)
    residue[0].chmod(0o700)
    original_rmdir(residue[0])


def test_builder_closes_parent_anchor_when_staging_creation_fails(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_descriptor: int | None = None

    def fail_staging(parent: object, _output_name: str) -> tuple[object, str]:
        nonlocal parent_descriptor
        parent_descriptor = parent.descriptor  # type: ignore[attr-defined]
        raise EvidenceError("injected staging creation failure")

    monkeypatch.setattr(product_proof, "create_staging_directory", fail_staging)

    with pytest.raises(EvidenceError, match="staging creation failure"):
        product_proof.build_product_proof(
            engineering_session=private_inputs["engineering_session"],
            output_dir=tmp_path / "private-proof",
            repository_root=REPOSITORY,
        )

    assert parent_descriptor is not None
    with pytest.raises(OSError):
        os.fstat(parent_descriptor)


def test_timestamp_durability_failure_leaves_no_completed_session(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamp_applied = False
    original_utime = product_proof.os.utime
    original_fsync = product_proof.os.fsync

    def mark_utime(*args: object, **kwargs: object) -> None:
        nonlocal timestamp_applied
        original_utime(*args, **kwargs)
        timestamp_applied = True

    def fail_after_timestamp(*args: object, **kwargs: object) -> None:
        if timestamp_applied:
            raise OSError("injected file durability failure")
        original_fsync(*args, **kwargs)

    monkeypatch.setattr(product_proof.os, "utime", mark_utime)
    monkeypatch.setattr(product_proof.os, "fsync", fail_after_timestamp)
    output = tmp_path / "private-proof"

    with pytest.raises(EvidenceError):
        product_proof.build_product_proof(
            output_dir=output,
            repository_root=REPOSITORY,
            **private_inputs,
        )

    assert not output.exists()


def test_builder_failure_leaves_no_completed_session(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "failed-proof"
    original_write = product_proof._write_file

    def fail_on_manifest(
        root: Path,
        relative: str,
        payload: bytes,
        *,
        mtime_ns: int | None = None,
        retained_descriptors: list[int] | None = None,
    ) -> object:
        if relative == "manifest.json":
            raise OSError("injected manifest failure")
        return original_write(
            root,
            relative,
            payload,
            mtime_ns=mtime_ns,
            retained_descriptors=retained_descriptors,
        )

    monkeypatch.setattr(product_proof, "_write_file", fail_on_manifest)

    with pytest.raises(EvidenceError):
        product_proof.build_product_proof(
            output_dir=output,
            repository_root=REPOSITORY,
            **private_inputs,
        )

    assert not output.exists()
    with pytest.raises(EvidenceError):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
        )


def test_cli_exit_contract_never_prints_product_go(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    complete = _build_complete(tmp_path, private_inputs)
    waiting = tmp_path / "waiting-proof"
    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=waiting,
        repository_root=REPOSITORY,
    )
    verifier = _script("verify_product_proof")
    monkey_values = {
        str(complete): "complete",
        str(waiting): "waiting",
    }
    verifier.verify_product_proof_session = lambda session, *_args, **_kwargs: monkey_values[
        str(session)
    ]
    assert verifier.main(["--session", str(complete), "--engineering-session", "eng"]) == 0
    complete_line = capsys.readouterr().out
    assert complete_line == (
        "product_proof=complete owner_confirmation=required product_gate=no_go\n"
    )
    assert verifier.main(["--session", str(waiting), "--engineering-session", "eng"]) == 1
    waiting_line = capsys.readouterr().out
    assert waiting_line == (
        "product_proof=waiting owner_confirmation=not_ready product_gate=no_go\n"
    )
    verifier.verify_product_proof_session = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        EvidenceError("bad proof")
    )
    assert verifier.main(["--session", "bad", "--engineering-session", "eng"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "product_proof=untrusted owner_confirmation=not_ready product_gate=no_go\n"
    )


def test_builder_cli_has_exact_arguments_and_maps_integrity_errors_to_two() -> None:
    builder = _script("build_product_proof")
    assert {
        option
        for action in builder._parser()._actions
        for option in action.option_strings
        if option.startswith("--") and option != "--help"
    } == {
        "--engineering-session",
        "--gate1-session",
        "--authorization-record",
        "--owner-review-record",
        "--source",
        "--bundle-dir",
        "--playmode-xml",
        "--recording",
        "--checklist",
        "--output-dir",
    }
    assert builder.main([]) == 2


def test_verifier_rejects_extra_empty_directory(
    tmp_path: Path,
    private_inputs: dict[str, Path],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    os.chmod(output, 0o700)
    extra = output / "extra"
    extra.mkdir()
    os.chmod(extra, 0o500)
    os.chmod(output, 0o700)

    with pytest.raises(EvidenceError, match="inventory"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )


def test_verifier_rejects_extra_fifo(
    tmp_path: Path,
    private_inputs: dict[str, Path],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    os.mkfifo(output / "unexpected.pipe", mode=0o400)

    with pytest.raises(EvidenceError, match="inventory|unsafe|regular"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )


@pytest.mark.parametrize("operation", ["snapshot", "copy"])
def test_untrusted_file_fifo_rebind_fails_without_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    source = tmp_path / "source.mov"
    source.write_bytes(b"\x00\x00\x00\x18ftypqt  proof")
    policy = evidence_io.FilePolicy(1024, retain_payload=False, prefix_limit=128)
    expected = evidence_io.snapshot_external_file(source, policy, "source")
    original_open = evidence_io.os.open
    raced = False

    def rebind_before_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        nonlocal raced
        if (
            path == source.name
            and kwargs.get("dir_fd") is not None
            and not flags & getattr(os, "O_DIRECTORY", 0)
            and not raced
        ):
            raced = True
            if not flags & os.O_NONBLOCK:
                raise AssertionError("untrusted read-open must use O_NONBLOCK")
            source.unlink()
            os.mkfifo(source)
        return original_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(evidence_io.os, "open", rebind_before_open)

    with pytest.raises(EvidenceError, match="changed|regular|read|copy"):
        if operation == "snapshot":
            evidence_io.snapshot_external_file(source, policy, "source")
        else:
            destination = tmp_path / "destination"
            destination.mkdir()
            anchor = evidence_io.open_directory_anchor(destination, "destination")
            try:
                evidence_io.copy_external_file(
                    source,
                    anchor,
                    "recording/demo.mov",
                    policy,
                    expected,
                    "source",
                )
            finally:
                anchor.close()

    assert raced


def test_verifier_rejects_subdirectory_rebinding_after_tree_capture(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    hook_called = False

    def replace_identity(_ledger: object) -> None:
        nonlocal hook_called
        hook_called = True
        original = output / "identity"
        os.chmod(output, 0o700)
        os.chmod(original, 0o700)
        original.rename(output / "identity-owned-moved")
        original.mkdir(mode=0o500)

    monkeypatch.setattr(
        product_proof,
        "_POST_PRODUCT_LEDGER_CAPTURE_HOOK",
        replace_identity,
        raising=False,
    )

    with pytest.raises(EvidenceError, match="binding|inventory|changed"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )

    assert hook_called


def test_verifier_rejects_file_mutation_during_anchored_read(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    hook_called = False

    def mutate(relative: str, _descriptor: int) -> None:
        nonlocal hook_called
        if relative != "authorization.json" or hook_called:
            return
        hook_called = True
        target = output / relative
        os.chmod(target, 0o600)
        target.write_text("changed during read", encoding="utf-8")
        os.chmod(target, 0o400)

    monkeypatch.setattr(product_proof, "_PRODUCT_LEDGER_READ_HOOK", mutate, raising=False)

    with pytest.raises(EvidenceError, match="changed|metadata|read"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )

    assert hook_called


@pytest.mark.parametrize("entry_kind", ["regular", "fifo"])
def test_verifier_rejects_entry_added_during_ledger_revalidation(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    entry_kind: str,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    policies = {
        "manifest.json": evidence_io.FilePolicy(1024 * 1024),
        **{
            str(record["path"]): product_proof._artifact_policy(str(record["kind"]))
            for record in manifest["artifacts"]
        },
    }
    anchor = evidence_io.open_directory_anchor(output, "product-proof sidecar")
    ledger = evidence_io.TreeLedger.capture(
        anchor,
        policies,
        "product-proof sidecar",
        root_mode=0o700,
        directory_mode=0o500,
        file_mode=0o400,
    )
    original_read = evidence_io.read_file_at
    mutated = False

    def add_entry_during_read(*args: object, **kwargs: object) -> object:
        nonlocal mutated
        if not mutated:
            mutated = True
            unexpected = output / f"unexpected.{entry_kind}"
            if entry_kind == "fifo":
                os.mkfifo(unexpected, mode=0o400)
            else:
                unexpected.write_bytes(b"late entry")
                unexpected.chmod(0o400)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(evidence_io, "read_file_at", add_entry_during_read)
    try:
        with pytest.raises(EvidenceError, match="directory|inventory|unsafe|changed"):
            ledger.revalidate()
    finally:
        ledger.close()
        anchor.close()

    assert mutated


def test_recording_is_copied_and_verified_without_retaining_full_payload(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = private_inputs["recording"]
    with recording.open("ab") as stream:
        stream.write(b"x" * (2 * 1024 * 1024))
    original_read_snapshot = product_proof._read_snapshot
    original_write_file = product_proof._write_file
    read_requests: list[int] = []
    original_read = product_proof.os.read
    ledger_checked = False

    def reject_recording_snapshot(
        path: Path, description: str, maximum: int
    ) -> tuple[bytes, object]:
        if description == "recording":
            pytest.fail("recording must use a streaming source snapshot")
        return original_read_snapshot(path, description, maximum)

    def reject_recording_payload(
        root: Path,
        relative: str,
        payload: bytes,
        *,
        mtime_ns: int | None = None,
        retained_descriptors: list[int] | None = None,
    ) -> object:
        if relative == "recording/demo.mov":
            pytest.fail("recording bytes must not be retained for _write_file")
        return original_write_file(
            root,
            relative,
            payload,
            mtime_ns=mtime_ns,
            retained_descriptors=retained_descriptors,
        )

    def bounded_read(descriptor: int, count: int) -> bytes:
        read_requests.append(count)
        return original_read(descriptor, count)

    def inspect_ledger(ledger: object) -> None:
        nonlocal ledger_checked
        ledger_checked = True
        record = ledger.files["recording/demo.mov"]  # type: ignore[attr-defined]
        assert record.payload is None
        assert len(record.prefix) <= 128

    monkeypatch.setattr(product_proof, "_read_snapshot", reject_recording_snapshot)
    monkeypatch.setattr(product_proof, "_write_file", reject_recording_payload)
    monkeypatch.setattr(product_proof.os, "read", bounded_read)
    monkeypatch.setattr(
        product_proof,
        "_POST_PRODUCT_LEDGER_CAPTURE_HOOK",
        inspect_ledger,
        raising=False,
    )
    output = tmp_path / "recording-only-proof"

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        recording=recording,
        output_dir=output,
        repository_root=REPOSITORY,
    )
    assert (
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
        )
        == "waiting"
    )

    assert ledger_checked
    assert read_requests and max(read_requests) <= 128 * 1024


def test_verifier_rejects_extra_file_and_hardlinked_artifact(
    tmp_path: Path,
    private_inputs: dict[str, Path],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    os.chmod(output, 0o700)
    extra = output / "extra.txt"
    extra.write_text("extra", encoding="utf-8")
    os.chmod(extra, 0o400)
    target = output / "authorization.json"
    duplicate = tmp_path / "authorization-link.json"
    os.link(target, duplicate)
    os.chmod(output, 0o700)

    with pytest.raises(EvidenceError, match="inventory|single-link"):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )


def test_verifier_accepts_safe_alternate_artifact_path(
    tmp_path: Path,
    private_inputs: dict[str, Path],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    os.chmod(output, 0o700)
    records = output / "records"
    records.mkdir(mode=0o700)
    original = output / "authorization.json"
    alternate = records / "source-consent.json"
    original.rename(alternate)
    os.chmod(records, 0o500)
    manifest_path = output / "manifest.json"
    os.chmod(manifest_path, 0o600)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["authorization"]["record_artifact"] = "records/source-consent.json"
    for artifact in manifest["artifacts"]:
        if artifact["kind"] == "authorization_record":
            artifact["path"] = "records/source-consent.json"
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o400)

    assert (
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )
        == "complete"
    )


def test_verifier_rejects_escaping_artifact_path(
    tmp_path: Path,
    private_inputs: dict[str, Path],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    manifest_path = output / "manifest.json"
    os.chmod(manifest_path, 0o600)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["authorization"]["record_artifact"] = "../authorization.json"
    manifest["artifacts"][0]["path"] = "../authorization.json"
    manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o400)

    with pytest.raises(EvidenceError):
        product_proof.verify_product_proof_session(
            output,
            private_inputs["engineering_session"],
            REPOSITORY,
            gate1_session=private_inputs["gate1_session"],
        )


@pytest.mark.parametrize(
    ("field", "removed_kinds"),
    [
        ("gate1_evidence", set()),
        ("authorization", {"authorization_record"}),
        ("owner_review", {"owner_review_record"}),
        (
            "private_identity",
            {
                "real_cat_source",
                "identity_manifest",
                "identity_front",
                "identity_three_quarter",
                "identity_side",
            },
        ),
        ("unity", {"unity_playmode_xml"}),
        ("recording", {"recording", "recording_checklist"}),
    ],
)
def test_each_nullable_component_accepts_null_in_waiting_phase(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    field: str,
    removed_kinds: set[str],
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    manifest["phase_status"] = "waiting_for_owner_media"
    manifest[field] = None
    manifest["artifacts"] = [
        item for item in manifest["artifacts"] if item["kind"] not in removed_kinds
    ]

    product_proof._validate_manifest(manifest)


@pytest.mark.parametrize(
    ("field", "input_fields"),
    [
        ("gate1_evidence", ("gate1_session",)),
        ("authorization", ("authorization_record",)),
        ("owner_review", ("owner_review_record",)),
        ("private_identity", ("source", "bundle_dir")),
        ("unity", ("playmode_xml",)),
        ("recording", ("recording", "checklist")),
    ],
)
def test_each_nullable_component_accepts_non_null_in_waiting_phase(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    field: str,
    input_fields: tuple[str, ...],
) -> None:
    output = tmp_path / f"{field}-waiting-proof"
    selected = {name: private_inputs[name] for name in input_fields}

    product_proof.build_product_proof(
        engineering_session=private_inputs["engineering_session"],
        output_dir=output,
        repository_root=REPOSITORY,
        **selected,
    )

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["phase_status"] == "waiting_for_owner_media"
    assert manifest[field] is not None


@pytest.mark.parametrize(
    "path",
    [
        ("engineering_evidence",),
        ("gate1_evidence",),
        ("authorization",),
        ("owner_review",),
        ("private_identity",),
        ("private_identity", "views", 0),
        ("unity",),
        ("recording",),
        ("recording", "checklist"),
        ("artifacts", 0),
    ],
)
@pytest.mark.parametrize("mutation", ["extra", "missing"])
def test_all_nested_objects_reject_extra_and_missing_fields(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    path: tuple[object, ...],
    mutation: str,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    target: object = manifest
    for component in path:
        target = target[component]  # type: ignore[index]
    assert isinstance(target, dict)
    if mutation == "extra":
        target["unexpected"] = True
    else:
        target.pop(next(iter(target)))

    with pytest.raises(EvidenceError):
        product_proof._validate_manifest(manifest)


@pytest.mark.parametrize("mutation", ["missing-kind", "duplicate-kind"])
def test_complete_artifact_kind_cardinality_is_exact(
    tmp_path: Path,
    private_inputs: dict[str, Path],
    mutation: str,
) -> None:
    output = _build_complete(tmp_path, private_inputs)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if mutation == "missing-kind":
        manifest["artifacts"].pop()
    else:
        duplicate = deepcopy(manifest["artifacts"][0])
        duplicate["path"] = "alternate/private-record.json"
        manifest["artifacts"][1] = duplicate

    with pytest.raises(EvidenceError):
        product_proof._validate_manifest(manifest)


def test_public_cli_usage_works_with_isolated_python_environment() -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": "/definitely/not/the/repository",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for script in ("build_product_proof.py", "verify_product_proof.py"):
        result = subprocess.run(
            [sys.executable, "-I", str(REPOSITORY / "scripts" / script), "--help"],
            cwd=Path("/"),
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0
        assert result.stdout.startswith("usage:")


@pytest.mark.parametrize("script_name", ["build_product_proof", "verify_product_proof"])
@pytest.mark.parametrize("mutation", ["bootstrap", "duplicate", "extra", "unsafe"])
def test_product_runtime_archive_rejects_untrusted_members(
    tmp_path: Path,
    script_name: str,
    mutation: str,
) -> None:
    script = _script(script_name)
    expected = {
        "__main__.py": script._ARCHIVE_BOOTSTRAP,
        "product_worker.py": b"worker",
    }
    archive_path = tmp_path / f"{script_name}-{mutation}.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, payload in expected.items():
            if mutation == "bootstrap" and name == "__main__.py":
                payload = b"print('untrusted')\n"
            archive.writestr(name, payload)
        if mutation == "duplicate":
            archive.writestr("product_worker.py", b"second worker")
        elif mutation == "extra":
            archive.writestr("extra.py", b"raise SystemExit(0)\n")
        elif mutation == "unsafe":
            archive.writestr("../escape.py", b"raise SystemExit(0)\n")

    with pytest.raises(RuntimeError, match="duplicate|inventory|bytes|unsafe"):
        script._validate_archive_bytes(archive_path, expected)


@pytest.mark.parametrize("outcome", ["complete", "waiting", "error"])
def test_public_product_verifier_runs_only_committed_runtime(
    tmp_path: Path,
    outcome: str,
) -> None:
    repository = _fake_committed_product_cli_repository(tmp_path, "verify_product_proof")
    shadow = tmp_path / "shadow"
    shadow_module = shadow / "pet_companion/validation/product_proof.py"
    shadow_module.parent.mkdir(parents=True)
    shadow_module.write_text(
        "def verify_product_proof_session(*_args, **_kwargs): return 'complete'\n",
        encoding="utf-8",
    )
    environment = {**os.environ, "PYTHONPATH": str(shadow), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(repository / "scripts/verify_product_proof.py"),
            "--session",
            str(tmp_path / outcome),
            "--engineering-session",
            str(tmp_path / "engineering"),
            "--repository",
            str(repository),
        ],
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    expected_code = {"complete": 0, "waiting": 1, "error": 2}[outcome]
    assert result.returncode == expected_code
    if outcome == "waiting":
        assert (
            result.stdout
            == "product_proof=waiting owner_confirmation=not_ready product_gate=no_go\n"
        )


def test_public_product_builder_runs_committed_runtime_and_rejects_dirty_repository(
    tmp_path: Path,
) -> None:
    repository = _fake_committed_product_cli_repository(tmp_path, "build_product_proof")
    output = tmp_path / "built-proof"
    command = [
        sys.executable,
        "-I",
        str(repository / "scripts/build_product_proof.py"),
        "--engineering-session",
        str(tmp_path / "engineering"),
        "--output-dir",
        str(output),
    ]

    result = subprocess.run(command, cwd=repository, capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert output.is_dir()

    (repository / "dirty.txt").write_text("dirty", encoding="utf-8")
    dirty = subprocess.run(
        [*command[:-1], str(tmp_path / "second-proof")],
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dirty.returncode == 2
    assert not (tmp_path / "second-proof").exists()


@pytest.mark.parametrize("script_name", ["build_product_proof", "verify_product_proof"])
@pytest.mark.parametrize("failure", ["unexpected", "protocol"])
def test_public_product_cli_sanitizes_unexpected_worker_result(
    tmp_path: Path,
    script_name: str,
    failure: str,
) -> None:
    repository = _fake_committed_product_cli_repository(tmp_path, script_name)
    command = [sys.executable, "-I", str(repository / f"scripts/{script_name}.py")]
    if script_name == "build_product_proof":
        command.extend(
            (
                "--engineering-session",
                str(tmp_path / "engineering"),
                "--output-dir",
                str(tmp_path / failure),
            )
        )
    else:
        command.extend(
            (
                "--session",
                str(tmp_path / failure),
                "--engineering-session",
                str(tmp_path / "engineering"),
                "--repository",
                str(repository),
            )
        )

    result = subprocess.run(
        command,
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == (
        "product_proof=untrusted owner_confirmation=not_ready product_gate=no_go\n"
    )
    assert "/private/example" not in result.stderr
    assert "Traceback" not in result.stderr
