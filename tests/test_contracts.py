import json
import shutil
from importlib import resources
from pathlib import Path

import pytest
from jsonschema import SchemaError, ValidationError

from pet_companion import contracts
from pet_companion.contracts import load_fixture, validate_action_plan, validate_behavior_intent


def test_valid_fixtures_match_contracts() -> None:
    validate_behavior_intent(load_fixture("behavior-intent.valid.json"))
    validate_action_plan(load_fixture("action-plan.valid.json"))


def test_invalid_action_plan_is_rejected() -> None:
    with pytest.raises(ValidationError):
        validate_action_plan(load_fixture("action-plan.invalid.json"))


def test_fixture_files_are_json() -> None:
    for path in Path("contracts/fixtures").glob("*.json"):
        assert isinstance(json.loads(path.read_text()), dict)


@pytest.mark.parametrize(
    ("text", "error_type"),
    [
        ("[]", TypeError),
        ('{"value": NaN}', ValueError),
        ('{"value": 1e400}', ValueError),
    ],
    ids=["array-root", "nan", "overflow"],
)
def test_decode_json_object_is_public_and_strict(
    text: str,
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        contracts.decode_json_object(text)


@pytest.mark.parametrize(
    "name",
    ["", "../behavior-intent.schema.json", "fixtures/action-plan.valid.json", "unknown.json"],
    ids=["empty", "parent", "nested", "unknown"],
)
def test_load_contract_schema_requires_known_contract_name(name: str) -> None:
    with pytest.raises(ValueError, match="contract schema"):
        contracts.load_contract_schema(name)


def test_load_contract_schema_returns_canonical_schema() -> None:
    schema = contracts.load_contract_schema("behavior-intent.schema.json")

    assert schema["$id"].endswith("/behavior-intent.schema.json")
    assert schema["type"] == "object"


def test_gate1_contract_rejects_pass_phase_with_below_threshold_result() -> None:
    schema = contracts.load_contract_schema("gate1-review-evidence.schema.json")
    manifest = {
        "schema_version": "1.0",
        "review_session_id": "review-1",
        "phase_status": "gate1_passed_provenance_unverified",
        "created_at_utc": "2026-08-12T01:00:00Z",
        "engineering_evidence": {
            "session_id": "engineering-1",
            "commit": "a" * 40,
            "manifest_sha256": "b" * 64,
        },
        "review_inputs": [
            {
                "reviewer_id_digest": str(index) * 64,
                "path": f"reviews/review-{index}.csv",
                "bytes": 10,
                "sha256": "c" * 64,
            }
            for index in range(1, 4)
        ],
        "canonical_scores": {
            "path": "identity-scores.csv",
            "kind": "canonical_scores",
            "bytes": 100,
            "sha256": "d" * 64,
        },
        "final_verifier": {
            "argv": ["python", "scripts/verify_identity_bakeoff.py"],
            "started_at_utc": "2026-08-12T01:00:00Z",
            "ended_at_utc": "2026-08-12T01:00:01Z",
            "exit_code": 1,
            "runs": 5,
            "reviewers": 3,
            "rows": 15,
            "passes": 11,
            "source_sha256": "e" * 64,
        },
        "artifacts": [
            *[
                {
                    "path": f"reviews/review-{index}.csv",
                    "kind": "raw_review",
                    "bytes": 10,
                    "sha256": "c" * 64,
                }
                for index in range(1, 4)
            ],
            {
                "path": "identity-scores.csv",
                "kind": "canonical_scores",
                "bytes": 100,
                "sha256": "d" * 64,
            },
            {
                "path": "final-verifier.txt",
                "kind": "final_verifier_output",
                "bytes": 10,
                "sha256": "f" * 64,
            },
        ],
        "human_review_provenance": "unverified",
    }

    with pytest.raises(ValidationError):
        contracts.Draft202012Validator(schema).validate(manifest)


def test_product_contract_rejects_duplicate_artifact_paths_across_kinds() -> None:
    schema = contracts.load_contract_schema("product-proof-evidence.schema.json")
    manifest = {
        "schema_version": "1.0",
        "proof_session_id": "proof-1",
        "phase_status": "waiting_for_owner_media",
        "created_at_utc": "2026-08-12T01:00:00Z",
        "engineering_evidence": {
            "session_id": "engineering-1",
            "commit": "a" * 40,
            "manifest_sha256": "b" * 64,
        },
        "gate1_evidence": None,
        "authorization": None,
        "owner_review": None,
        "private_identity": None,
        "unity": None,
        "recording": None,
        "artifacts": [
            {
                "path": "same.json",
                "kind": "authorization_record",
                "bytes": 1,
                "sha256": "c" * 64,
            },
            {
                "path": "same.json",
                "kind": "owner_review_record",
                "bytes": 1,
                "sha256": "d" * 64,
            },
        ],
        "owner_final_confirmation": False,
    }

    contracts.Draft202012Validator(schema).validate(manifest)
    from pet_companion.identity.evidence import EvidenceError
    from pet_companion.validation.product_proof import _validate_manifest

    with pytest.raises(EvidenceError, match="unique"):
        _validate_manifest(manifest)


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf")],
    ids=["nan", "positive-infinity", "negative-infinity"],
)
def test_action_plan_rejects_non_finite_numbers(value: float) -> None:
    plan = load_fixture("action-plan.valid.json")
    plan["steps"][1]["speed"] = value

    with pytest.raises(ValidationError, match="non-finite"):
        validate_action_plan(plan)


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf")],
    ids=["nan", "positive-infinity", "negative-infinity"],
)
def test_behavior_intent_rejects_non_finite_numbers(value: float) -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["intensity"] = value

    with pytest.raises(ValidationError, match="non-finite"):
        validate_behavior_intent(intent)


def test_action_plan_rejects_non_finite_mapping_keys() -> None:
    plan = load_fixture("action-plan.valid.json")
    plan["steps"][0][float("nan")] = "unexpected"

    with pytest.raises(ValidationError, match="non-finite"):
        validate_action_plan(plan)


@pytest.mark.parametrize("value", [0.1, 1.0])
def test_action_plan_accepts_finite_speed_boundaries(value: float) -> None:
    plan = load_fixture("action-plan.valid.json")
    plan["steps"][1]["speed"] = value

    validate_action_plan(plan)


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_behavior_intent_accepts_finite_intensity_boundaries(value: float) -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["intensity"] = value

    validate_behavior_intent(intent)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_load_fixture_rejects_non_finite_json_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    fixture_dir = tmp_path / "fixtures"
    fixture_dir.mkdir()
    (fixture_dir / "non-finite.json").write_text(f'{{"value": {token}}}')
    monkeypatch.setattr(contracts, "CONTRACTS", tmp_path)

    with pytest.raises(ValueError, match="non-finite"):
        load_fixture("non-finite.json")


def test_schema_loader_rejects_non_finite_json_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "behavior-intent.schema.json").write_text('{"type": "object", "maximum": NaN}')
    monkeypatch.setattr(contracts, "CONTRACTS", tmp_path)
    contracts._validator.cache_clear()

    try:
        with pytest.raises(ValueError, match="non-finite"):
            validate_behavior_intent({})
    finally:
        contracts._validator.cache_clear()


def test_schema_loader_rejects_invalid_draft_2020_12_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "behavior-intent.schema.json").write_text('{"type": 42}')
    monkeypatch.setattr(contracts, "CONTRACTS", tmp_path)
    contracts._validator.cache_clear()

    try:
        with pytest.raises(SchemaError):
            validate_behavior_intent({})
    finally:
        contracts._validator.cache_clear()


def test_load_fixture_requires_object_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture_dir = tmp_path / "fixtures"
    fixture_dir.mkdir()
    (fixture_dir / "array.json").write_text("[]")
    monkeypatch.setattr(contracts, "CONTRACTS", tmp_path)

    with pytest.raises(TypeError, match="object"):
        load_fixture("array.json")


@pytest.mark.parametrize("path_kind", ["parent", "nested", "absolute"])
def test_load_fixture_requires_basename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path_kind: str
) -> None:
    contracts_dir = tmp_path / "contracts"
    fixture_dir = contracts_dir / "fixtures"
    fixture_dir.mkdir(parents=True)
    outside = contracts_dir / "outside.json"
    outside.write_text("{}")
    nested = fixture_dir / "nested"
    nested.mkdir()
    (nested / "fixture.json").write_text("{}")
    absolute = tmp_path / "absolute.json"
    absolute.write_text("{}")
    names = {
        "parent": "../outside.json",
        "nested": "nested/fixture.json",
        "absolute": str(absolute),
    }
    monkeypatch.setattr(contracts, "CONTRACTS", contracts_dir)

    with pytest.raises(ValueError, match="basename"):
        load_fixture(names[path_kind])


def test_contracts_fall_back_to_package_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package_root = tmp_path / "package"
    shutil.copytree(Path("contracts"), package_root / "_contracts")
    source_contracts = tmp_path / "missing-source-contracts"
    real_files = resources.files

    def package_files(anchor: str) -> resources.abc.Traversable:
        if anchor == "pet_companion":
            return package_root
        return real_files(anchor)

    monkeypatch.setattr(contracts, "CONTRACTS", source_contracts)
    monkeypatch.setattr(resources, "files", package_files)
    contracts._validator.cache_clear()

    try:
        schema = contracts.load_contract_schema("behavior-intent.schema.json")
        assert schema["type"] == "object"
        validate_behavior_intent(load_fixture("behavior-intent.valid.json"))
        validate_action_plan(load_fixture("action-plan.valid.json"))
        with pytest.raises(ValidationError):
            validate_action_plan(load_fixture("action-plan.invalid.json"))
    finally:
        contracts._validator.cache_clear()
