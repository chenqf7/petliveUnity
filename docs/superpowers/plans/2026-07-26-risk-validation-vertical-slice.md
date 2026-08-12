# Digital Cat Risk-Validation Vertical Slice Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a three-week, end-to-end vertical slice that proves sparse-media multi-angle identity generation, constrained behavior-to-action compilation, and a Unity 2.5D cat that continues acting when the user does nothing.

**Architecture:** A Python FastAPI prototype owns identity-generation jobs, behavior context, model adapters, policy validation, and deterministic action compilation. JSON Schema files are the protocol source of truth; Python and Unity validate the same fixtures. A Unity 6 mobile-oriented scene loads a three-angle avatar bundle, executes action plans, and runs a local utility-based life loop when the server is idle or unavailable.

**Tech Stack:** Python 3.12, uv, FastAPI, Pydantic v2, JSON Schema Draft 2020-12, pytest, Google Gen AI SDK, Pillow, Unity 6000.3.20f1, C#, Unity Test Framework, Newtonsoft.Json, Unity CLI with Unity batch-mode fallback.

---

## Scope decomposition

The approved product specification contains four independently deployable subsystems. This plan implements only the risk-validation vertical slice. It intentionally precedes these successor plans:

1. `identity-and-prop-production-pipeline`: queued media ingestion, model bake-off, moderation, correction UI, asset registry, CDN, and rollback.
2. `behavior-memory-and-director-service`: persistent evidence, candidate habits, confirmation workflows, retrieval, provider routing, privacy controls, and observability.
3. `unity-avatar-action-runtime`: production 2D rig, at least 20 action families, prop templates, mobile performance, audio, and Web export assets.
4. `beta-platform-and-operations`: accounts, mobile onboarding, Web client, notifications, deletion/export, consent, monitoring, cost controls, and release automation.

Do not start a successor plan until this plan's go/no-go report passes all three gates in Task 13.

## File map

```text
.
├── Makefile
├── pyproject.toml
├── uv.lock
├── .env.example
├── contracts/
│   ├── behavior-intent.schema.json
│   ├── action-plan.schema.json
│   └── fixtures/
│       ├── behavior-intent.valid.json
│       ├── action-plan.valid.json
│       └── action-plan.invalid.json
├── src/pet_companion/
│   ├── __init__.py
│   ├── api.py
│   ├── settings.py
│   ├── contracts.py
│   ├── behavior/
│   │   ├── __init__.py
│   │   ├── compiler.py
│   │   ├── context.py
│   │   └── director.py
│   └── identity/
│       ├── __init__.py
│       ├── provider.py
│       ├── gemini_provider.py
│       └── pipeline.py
├── tests/
│   ├── test_api.py
│   ├── test_compiler.py
│   ├── test_context.py
│   ├── test_contracts.py
│   ├── test_director.py
│   ├── test_identity_pipeline.py
│   ├── test_settings.py
│   ├── test_unity_project.py
│   ├── test_unity_script.py
│   └── fixtures/
│       └── identity/
│           └── synthetic-cat-source.png
├── scripts/
│   ├── generate_identity_fixture.py
│   ├── run_identity_bakeoff.py
│   ├── score_identity_bakeoff.py
│   └── unity.sh
├── artifacts/
│   └── .gitkeep
├── clients/unity/PetCompanion/
│   ├── Assets/
│   │   ├── PetCompanion/
│   │   │   ├── Contracts/
│   │   │   │   ├── ActionPlanDto.cs
│   │   │   │   └── ActionPlanValidator.cs
│   │   │   ├── Runtime/
│   │   │   │   ├── ActionRuntime.cs
│   │   │   │   ├── AngleSelector.cs
│   │   │   │   ├── AutonomousLifeLoop.cs
│   │   │   │   ├── BackendClient.cs
│   │   │   │   └── UtilityActionSelector.cs
│   │   │   └── Editor/
│   │   │       ├── BuildValidationScene.cs
│   │   │       └── PetCompanion.Editor.asmdef
│   │   ├── PetCompanion.Runtime.asmdef
│   │   ├── Scenes/
│   │   │   └── Validation.unity
│   │   └── Tests/
│   │       ├── EditMode/
│   │       │   ├── ActionPlanValidatorTests.cs
│   │       │   ├── AngleSelectorTests.cs
│   │       │   └── UtilityActionSelectorTests.cs
│   │       └── PlayMode/
│   │           └── ActionRuntimeTests.cs
│   ├── Packages/
│   │   └── manifest.json
│   └── ProjectSettings/
│       └── ProjectVersion.txt
└── docs/validation/
    ├── identity-rubric.md
    ├── identity-scores.csv
    └── risk-validation-report.md
```

`artifacts/` contains generated evaluation outputs and must be ignored except for `.gitkeep`. The source fixture is synthetic and contains no user media.

## Authoritative references

- Gemini image generation supports image-and-text input and documents video input for `gemini-3.1-flash-image`: [Google AI image generation](https://ai.google.dev/gemini-api/docs/generate-content/image-generation).
- Unity Test Framework supports Edit Mode and Play Mode tests: [Unity Test Framework](https://docs.unity3d.com/Manual/com.unity.test-framework.html).
- Unity's Editor command-line reference warns that `-quit` must not be combined with `-runTests`: [Unity Editor command-line arguments](https://docs.unity3d.com/6000.3/Documentation/Manual/EditorCommandLineArguments.html).
- Unity CLI is experimental and supports editor/project management plus the Pipeline package: [Unity CLI documentation](https://docs.unity.com/en-us/unity-cli/use-unity-cli).
- Starlette's TestClient uses the `httpx2` package: [Starlette TestClient](https://www.starlette.io/testclient/).

### Task 1: Scaffold the Python prototype

**Files:**
- Create: `pyproject.toml`
- Create: `Makefile`
- Create: `.env.example`
- Create: `src/pet_companion/__init__.py`
- Create: `src/pet_companion/api.py`
- Create: `src/pet_companion/settings.py`
- Create: `scripts/unity.sh`
- Create: `tests/test_api.py`
- Create: `tests/test_settings.py`
- Create: `tests/test_unity_script.py`
- Modify: `.gitignore`

- [ ] **Step 1: Write the failing scaffold tests**

```python
# tests/test_api.py
from fastapi.testclient import TestClient

from pet_companion.api import app


def test_health_check() -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
```

```python
# tests/test_settings.py
from pet_companion.settings import Settings


def test_google_api_key_is_secret() -> None:
    raw_key = "super-secret-test-key"
    settings = Settings(google_api_key=raw_key)

    assert raw_key not in repr(settings)
    assert raw_key not in settings.model_dump_json()
    assert settings.google_api_key.get_secret_value() == raw_key
```

```python
# tests/test_unity_script.py
import os
import subprocess
from pathlib import Path


def test_unity_test_command_waits_for_editmode_results(tmp_path: Path) -> None:
    fake_editor = tmp_path / "fake-unity"
    fake_editor.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n")
    fake_editor.chmod(0o755)

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    environment = os.environ | {"UNITY_EDITOR_BINARY": str(fake_editor)}
    completed = subprocess.run(
        [script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.splitlines() == [
        "-batchmode",
        "-nographics",
        "-projectPath",
        "clients/unity/PetCompanion",
        "-runTests",
        "-testPlatform",
        "editmode",
        "-testResults",
        "clients/unity/PetCompanion/TestResults/editmode.xml",
        "-logFile",
        "clients/unity/PetCompanion/TestResults/editmode.log",
    ]
```

- [ ] **Step 2: Create the package definition and verify the test fails**

```toml
# pyproject.toml
[project]
name = "pet-companion"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = [
  "fastapi",
  "google-genai",
  "jsonschema",
  "pillow",
  "pydantic",
  "pydantic-settings",
  "python-multipart",
  "uvicorn",
]

[dependency-groups]
dev = [
  "httpx2",
  "pytest",
  "pytest-asyncio",
  "pytest-cov",
  "ruff",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/pet_companion"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"

[tool.ruff]
line-length = 100
target-version = "py312"
```

Run:

```bash
uv sync
uv run pytest tests/test_api.py tests/test_settings.py tests/test_unity_script.py -q
```

Expected: FAIL because the package and Unity adapter do not exist.

- [ ] **Step 3: Implement the minimal app and settings**

```python
# src/pet_companion/__init__.py
__all__ = ["__version__"]
__version__ = "0.1.0"
```

```python
# src/pet_companion/settings.py
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_api_key: SecretStr = SecretStr("")
    identity_model: str = "gemini-3.1-flash-image"
    director_model: str = "gemini-2.5-flash"
    director_timeout_seconds: float = 2.5

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
```

```python
# src/pet_companion/api.py
from fastapi import FastAPI

app = FastAPI(title="Pet Companion Risk Slice")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
```

```dotenv
# .env.example
GOOGLE_API_KEY=
IDENTITY_MODEL=gemini-3.1-flash-image
DIRECTOR_MODEL=gemini-2.5-flash
DIRECTOR_TIMEOUT_SECONDS=2.5
```

```makefile
# Makefile
.PHONY: test lint api

test:
	uv run pytest

lint:
	uv run ruff check src tests scripts

api:
	uv run uvicorn pet_companion.api:app --reload --port 8080
```

```bash
#!/usr/bin/env bash
# scripts/unity.sh
set -euo pipefail

project_path="clients/unity/PetCompanion"
results_path="${project_path}/TestResults"
mkdir -p "${results_path}"

usage() {
  printf 'usage: scripts/unity.sh test <editmode|playmode>\n' >&2
  exit 64
}

if [[ "${1:-}" != "test" ]]; then
  usage
fi

platform="${2:-}"
if [[ "${platform}" != "editmode" && "${platform}" != "playmode" ]]; then
  usage
fi

editor_binary="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity}"
if [[ ! -x "${editor_binary}" ]]; then
  printf 'Unity editor not found: %s\n' "${editor_binary}" >&2
  exit 69
fi

"${editor_binary}" \
  -batchmode \
  -nographics \
  -projectPath "${project_path}" \
  -runTests \
  -testPlatform "${platform}" \
  -testResults "${results_path}/${platform}.xml" \
  -logFile "${results_path}/${platform}.log"
```

Run:

```bash
chmod +x scripts/unity.sh
```

Append to `.gitignore`:

```gitignore
.env
.venv/
__pycache__/
.pytest_cache/
.ruff_cache/
artifacts/*
!artifacts/.gitkeep
clients/unity/PetCompanion/Library/
clients/unity/PetCompanion/Logs/
clients/unity/PetCompanion/Temp/
clients/unity/PetCompanion/TestResults/
```

- [ ] **Step 4: Run tests and lint**

Run:

```bash
uv run pytest tests/test_api.py tests/test_settings.py tests/test_unity_script.py -q
uv run ruff check src tests
```

Expected: three passing tests, no Starlette deprecation warning, and no lint errors.

- [ ] **Step 5: Commit**

```bash
git add .gitignore .env.example Makefile pyproject.toml uv.lock src scripts/unity.sh tests
git commit -m "chore: scaffold risk-validation backend"
```

### Task 2: Define shared behavior contracts

**Initial feature files (`feat: define behavior and action contracts`):**
- Create: `contracts/behavior-intent.schema.json`
- Create: `contracts/action-plan.schema.json`
- Create: `contracts/fixtures/behavior-intent.valid.json`
- Create: `contracts/fixtures/action-plan.valid.json`
- Create: `contracts/fixtures/action-plan.invalid.json`
- Create: `src/pet_companion/contracts.py`
- Create: `tests/test_contracts.py`

**Hardening follow-up files (`fix: enforce portable contract validation`):**
- Modify: `pyproject.toml`
- Modify: `src/pet_companion/contracts.py`
- Modify: `tests/test_contracts.py`
- Modify: `docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md`

#### Phase A: Initial contract feature

- [ ] **Step 1: Write the initial failing contract tests**

```python
# tests/test_contracts.py
import json
from pathlib import Path

import pytest
from jsonschema import ValidationError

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
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```bash
uv run pytest tests/test_contracts.py -q
```

Expected: collection fails because `pet_companion.contracts` does not exist.

- [ ] **Step 3: Add the canonical JSON Schemas, fixtures, and initial loader**

`contracts/behavior-intent.schema.json`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://pet-companion.local/contracts/behavior-intent.schema.json",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "intent_id", "intent", "emotion", "intensity", "target", "reason_refs", "caption_mode"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "intent_id": {"type": "string", "minLength": 1, "maxLength": 80},
    "intent": {
      "type": "string",
      "enum": ["observe", "approach_and_greet", "approach_and_settle", "play", "withdraw", "rest"]
    },
    "emotion": {
      "type": "string",
      "enum": ["calm", "curious", "cautious_affection", "excited", "annoyed", "sleepy"]
    },
    "intensity": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    "target": {
      "type": "object",
      "additionalProperties": false,
      "required": ["kind", "id"],
      "properties": {
        "kind": {"type": "string", "enum": ["user", "prop", "location", "none"]},
        "id": {"type": "string", "maxLength": 80}
      }
    },
    "reason_refs": {
      "type": "array",
      "maxItems": 5,
      "items": {"type": "string", "maxLength": 120}
    },
    "caption_mode": {"type": "string", "enum": ["off", "optional"]}
  }
}
```

`contracts/action-plan.schema.json`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://pet-companion.local/contracts/action-plan.schema.json",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "plan_id", "source", "steps", "interrupt_policy", "fallback_action"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "plan_id": {"type": "string", "minLength": 1, "maxLength": 80},
    "source": {"type": "string", "enum": ["interactive", "simulation"]},
    "steps": {
      "type": "array",
      "minItems": 1,
      "maxItems": 8,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["action"],
        "properties": {
          "action": {
            "type": "string",
            "enum": ["idle_observe", "look_at", "walk_to", "greet", "play_ball", "enter_bed", "turn_in_bed", "settle", "withdraw"]
          },
          "duration_ms": {"type": "integer", "minimum": 100, "maximum": 10000},
          "speed": {"type": "number", "minimum": 0.1, "maximum": 1.0},
          "intensity": {"type": "number", "minimum": 0.0, "maximum": 1.0},
          "tail_speed": {"type": "number", "minimum": 0.0, "maximum": 1.0},
          "loops": {"type": "integer", "minimum": 1, "maximum": 3},
          "target": {"type": "string", "maxLength": 80},
          "variant": {"type": "string", "enum": ["default", "open", "closed"]}
        }
      }
    },
    "interrupt_policy": {"const": "at_safe_transition"},
    "fallback_action": {"const": "idle_observe"}
  }
}
```

`contracts/fixtures/behavior-intent.valid.json`:

```json
{
  "schema_version": "1.0",
  "intent_id": "intent_fixture_01",
  "intent": "approach_and_settle",
  "emotion": "cautious_affection",
  "intensity": 0.64,
  "target": {"kind": "prop", "id": "favorite_bed"},
  "reason_refs": ["habit:observe_first"],
  "caption_mode": "optional"
}
```

`contracts/fixtures/action-plan.valid.json`:

```json
{
  "schema_version": "1.0",
  "plan_id": "plan_fixture_01",
  "source": "interactive",
  "steps": [
    {"action": "look_at", "duration_ms": 800},
    {"action": "walk_to", "speed": 0.58, "target": "favorite_bed"},
    {"action": "enter_bed", "variant": "open"},
    {"action": "turn_in_bed", "loops": 1},
    {"action": "settle", "tail_speed": 0.22}
  ],
  "interrupt_policy": "at_safe_transition",
  "fallback_action": "idle_observe"
}
```

`contracts/fixtures/action-plan.invalid.json`:

```json
{
  "schema_version": "1.0",
  "plan_id": "plan_invalid_01",
  "source": "interactive",
  "steps": [{"action": "execute_arbitrary_code", "speed": 12.0}],
  "interrupt_policy": "immediate",
  "fallback_action": "none"
}
```

```python
# src/pet_companion/contracts.py
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"


@lru_cache(maxsize=2)
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / name).read_text())
    return Draft202012Validator(schema)


def validate_behavior_intent(value: dict[str, Any]) -> None:
    _validator("behavior-intent.schema.json").validate(value)


def validate_action_plan(value: dict[str, Any]) -> None:
    _validator("action-plan.schema.json").validate(value)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((CONTRACTS / "fixtures" / name).read_text())
```

- [ ] **Step 4: Run the initial contract tests**

Run:

```bash
uv run pytest tests/test_contracts.py -q
```

Expected: all three initial tests pass.

- [ ] **Step 5: Commit the initial seven-file feature**

```bash
git add contracts/behavior-intent.schema.json contracts/action-plan.schema.json \
  contracts/fixtures/behavior-intent.valid.json \
  contracts/fixtures/action-plan.valid.json \
  contracts/fixtures/action-plan.invalid.json \
  src/pet_companion/contracts.py tests/test_contracts.py
git commit -m "feat: define behavior and action contracts"
```

#### Phase B: Portable and strict validation hardening

- [ ] **Step 6: Extend the contract suite with hardening coverage**

Replace `tests/test_contracts.py` with this final form:

```python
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
```

- [ ] **Step 7: Capture the hardening RED**

Run the focused suite against the initial implementation:

```bash
uv run pytest tests/test_contracts.py -q
```

Expected: FAIL because NaN bypasses range checks, Python accepts non-standard
and overflow-created non-finite numbers, invalid schema shapes are not
meta-validated, the public strict decoder and allowlisted schema loader do not
exist, unsafe fixture paths and non-object roots are accepted, and a missing
source contract tree has no package-resource fallback.

Build and install the still-unhardened wheel from a temporary directory:

```bash
hardening_red="$(mktemp -d)"
uv build --wheel --out-dir "$hardening_red/dist"
uv run python -m zipfile -l "$hardening_red"/dist/*.whl
uv venv "$hardening_red/venv"
uv pip install --python "$hardening_red/venv/bin/python" jsonschema
uv pip install --python "$hardening_red/venv/bin/python" --no-deps \
  "$hardening_red"/dist/*.whl
mkdir "$hardening_red/run"
(
  cd "$hardening_red/run"
  "$hardening_red/venv/bin/python" -c \
    'from pet_companion.contracts import load_fixture; load_fixture("action-plan.valid.json")'
)
```

Expected: the wheel listing contains no `pet_companion/_contracts` files and the
isolated load fails with `FileNotFoundError`.

- [ ] **Step 8: Add strict portable contract loading**

Replace `src/pet_companion/contracts.py` with the final implementation:

```python
import json
from functools import lru_cache
from importlib import resources
from math import isfinite
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
_CONTRACT_SCHEMA_NAMES = frozenset(
    {
        "action-plan.schema.json",
        "behavior-intent.schema.json",
    }
)


def _contract_text(*parts: str) -> str:
    if CONTRACTS.is_dir():
        return CONTRACTS.joinpath(*parts).read_text(encoding="utf-8")
    resource = resources.files("pet_companion").joinpath("_contracts", *parts)
    return resource.read_text(encoding="utf-8")


def _reject_non_finite_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number is not permitted: {value}")


def _ensure_finite(value: Any) -> None:
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("non-finite number is not permitted")
    if isinstance(value, dict):
        for key, nested in value.items():
            _ensure_finite(key)
            _ensure_finite(nested)
    elif isinstance(value, list):
        for nested in value:
            _ensure_finite(nested)


def decode_json_object(text: str) -> dict[str, Any]:
    value = json.loads(text, parse_constant=_reject_non_finite_constant)
    if not isinstance(value, dict):
        raise TypeError("JSON root must be an object")
    _ensure_finite(value)
    return value


def load_contract_schema(name: str) -> dict[str, Any]:
    if name not in _CONTRACT_SCHEMA_NAMES:
        raise ValueError(f"unknown contract schema: {name!r}")
    schema = decode_json_object(_contract_text(name))
    Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=2)
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_contract_schema(name))


def validate_behavior_intent(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("behavior-intent.schema.json").validate(value)


def validate_action_plan(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("action-plan.schema.json").validate(value)


def load_fixture(name: str) -> dict[str, Any]:
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("fixture name must be a basename")
    return decode_json_object(_contract_text("fixtures", name))
```

Keep `contracts/` as the canonical Unity/Python source tree and map it into the
wheel:

```toml
# pyproject.toml
[tool.hatch.build.targets.wheel.force-include]
"contracts" = "pet_companion/_contracts"
```

Keep the Task 2, Task 5 Phase B, and Task 14 snippets synchronized around the
public strict loader, packaged contract resources, and offline director
construction.

- [ ] **Step 9: Verify the hardened contracts and installed wheel**

Run:

```bash
uv run pytest tests/test_contracts.py -q
uv run ruff check src tests

task2_tmp="$(mktemp -d)"
uv build --wheel --out-dir "$task2_tmp/dist"
uv run python -m zipfile -l "$task2_tmp"/dist/*.whl
uv venv "$task2_tmp/venv"
uv pip install --python "$task2_tmp/venv/bin/python" jsonschema
uv pip install --python "$task2_tmp/venv/bin/python" --no-deps "$task2_tmp"/dist/*.whl
mkdir "$task2_tmp/run"
(
  cd "$task2_tmp/run"
  "$task2_tmp/venv/bin/python" - <<'PY'
from jsonschema import ValidationError

from pet_companion.contracts import (
    load_contract_schema,
    load_fixture,
    validate_action_plan,
    validate_behavior_intent,
)

schema = load_contract_schema("behavior-intent.schema.json")
assert schema["type"] == "object"
validate_behavior_intent(load_fixture("behavior-intent.valid.json"))
validate_action_plan(load_fixture("action-plan.valid.json"))
try:
    validate_action_plan(load_fixture("action-plan.invalid.json"))
except ValidationError:
    pass
else:
    raise AssertionError("invalid action fixture was accepted")

for value in (float("nan"), float("inf"), float("-inf")):
    plan = load_fixture("action-plan.valid.json")
    plan["steps"][1]["speed"] = value
    try:
        validate_action_plan(plan)
    except ValidationError:
        pass
    else:
        raise AssertionError(f"non-finite action speed was accepted: {value!r}")
PY
)
```

Expected: all focused tests pass; both schemas meta-validate; direct NaN and
infinities plus decoded `NaN`, `Infinity`, `-Infinity`, and `1e400` are rejected;
finite range boundaries remain valid; the wheel contains both schemas and all
three fixtures under `pet_companion/_contracts`; and, outside the repository,
the isolated install validates both valid fixtures while rejecting the invalid
fixture and each of NaN, positive infinity, and negative infinity.

- [ ] **Step 10: Commit the hardening follow-up**

```bash
git add docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md \
  pyproject.toml src/pet_companion/contracts.py tests/test_contracts.py
git commit -m "fix: enforce portable contract validation"
```

### Task 3: Implement deterministic action compilation

**Files:**
- Create: `src/pet_companion/behavior/__init__.py`
- Create: `src/pet_companion/behavior/compiler.py`
- Create: `tests/test_compiler.py`
- Modify in Phase B: `src/pet_companion/behavior/compiler.py`
- Modify in Phase B: `tests/test_compiler.py`
- Modify in Phase B: `docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md`

#### Phase A: Basic mapping

- [x] **Step A1: Add the original two compiler tests**

The first delivery tested the `approach_and_settle` action names for an available target and
the exact idle fallback for a missing target. The initial RED was the expected
`ModuleNotFoundError: No module named 'pet_companion.behavior'`.

- [x] **Step A2: Add the basic compiler**

The first compiler validated both contracts, emitted UUID-backed plan IDs, mapped
`approach_and_settle` plus an available target ID to the five-step bed sequence, and routed
everything else to `_idle_plan()`.

- [x] **Step A3: Verify and commit the initial feature**

Observed Phase A counts were two focused compiler tests, 27 compiler-plus-contract tests, and
30 tests in the full suite. The initial feature commit was
`c95823a` (`feat: compile behavior intents into safe action plans`).

#### Phase B: Constrain the supported bed mapping

- [x] **Step B1: Strengthen the compiler regression tests**

```python
# tests/test_compiler.py
from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import load_fixture, validate_action_plan


def test_approach_and_settle_compiles_to_bed_sequence() -> None:
    plan = compile_intent(
        load_fixture("behavior-intent.valid.json"), available_props={"favorite_bed"}
    )

    validate_action_plan(plan)
    assert plan["steps"] == [
        {"action": "look_at", "duration_ms": 800},
        {"action": "walk_to", "speed": 0.58, "target": "favorite_bed"},
        {"action": "enter_bed", "variant": "open"},
        {"action": "turn_in_bed", "loops": 1},
        {"action": "settle", "tail_speed": 0.22},
    ]


def test_missing_bed_degrades_to_observe() -> None:
    plan = compile_intent(load_fixture("behavior-intent.valid.json"), available_props=set())

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]


def test_user_target_with_bed_id_degrades_to_observe() -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["target"]["kind"] = "user"

    plan = compile_intent(intent, available_props={"favorite_bed"})

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]


def test_available_non_bed_prop_degrades_to_observe() -> None:
    intent = load_fixture("behavior-intent.valid.json")
    intent["target"] = {"kind": "prop", "id": "toy_ball"}

    plan = compile_intent(intent, available_props={"toy_ball"})

    validate_action_plan(plan)
    assert plan["steps"] == [{"action": "idle_observe", "duration_ms": 1200}]
```

- [x] **Step B2: Verify the semantic regression tests fail against the Phase A gate**

Run:

```bash
uv run pytest tests/test_compiler.py -q
```

Expected against the Phase A compiler: the two original/strengthened cases pass, while the
`user` target and available non-bed prop cases fail because the broad gate emits the bed
sequence. Observed RED: two failed and two passed.

- [x] **Step B3: Require the explicit supported bed mapping**

```python
# src/pet_companion/behavior/__init__.py
__all__: list[str] = []
```

```python
# src/pet_companion/behavior/compiler.py
from collections.abc import Set as AbstractSet
from typing import Any
from uuid import uuid4

from pet_companion.contracts import validate_action_plan, validate_behavior_intent


def _idle_plan() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "plan_id": f"plan_{uuid4().hex}",
        "source": "interactive",
        "steps": [{"action": "idle_observe", "duration_ms": 1200}],
        "interrupt_policy": "at_safe_transition",
        "fallback_action": "idle_observe",
    }


def compile_intent(intent: dict[str, Any], available_props: AbstractSet[str]) -> dict[str, Any]:
    validate_behavior_intent(intent)
    target_id = intent["target"]["id"]

    if (
        intent["intent"] == "approach_and_settle"
        and intent["target"]["kind"] == "prop"
        and target_id == "favorite_bed"
        and "favorite_bed" in available_props
    ):
        plan = {
            "schema_version": "1.0",
            "plan_id": f"plan_{uuid4().hex}",
            "source": "interactive",
            "steps": [
                {"action": "look_at", "duration_ms": 800},
                {"action": "walk_to", "speed": 0.58, "target": target_id},
                {"action": "enter_bed", "variant": "open"},
                {"action": "turn_in_bed", "loops": 1},
                {"action": "settle", "tail_speed": 0.22},
            ],
            "interrupt_policy": "at_safe_transition",
            "fallback_action": "idle_observe",
        }
    else:
        plan = _idle_plan()

    validate_action_plan(plan)
    return plan
```

- [x] **Step B4: Run focused, contract, full-suite, and static verification**

Run:

```bash
uv run pytest tests/test_compiler.py -q
uv run pytest tests/test_compiler.py tests/test_contracts.py -q
uv run pytest -q
uv run ruff check .
git diff --check
```

Observed Phase B counts: four focused compiler tests, 29 compiler-plus-contract tests, and
32 tests in the full suite. Validate all four generated plans against the shared action-plan
schema. Probe two identical calls to confirm their `steps` match while their valid UUID-backed
`plan_id` values differ.

- [x] **Step B5: Commit the constrained mapping separately**

```bash
git add src/pet_companion/behavior/compiler.py tests/test_compiler.py \
  docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md
git commit -m "fix: constrain bed action compilation"
```

### Task 4: Build context without simulation-memory pollution

**Files:**
- Create: `src/pet_companion/behavior/context.py`
- Create: `tests/test_context.py`

- [ ] **Step 1: Write failing context tests**

```python
# tests/test_context.py
from pet_companion.behavior.context import MemoryRecord, build_context


def test_context_excludes_simulated_behavior_from_real_habits() -> None:
    memories = [
        MemoryRecord("habit:observe_first", "confirmed", "user", 1.0),
        MemoryRecord("habit:plays_ball", "observation", "simulation", 0.9),
        MemoryRecord("habit:likes_bed", "observation", "video", 0.8),
    ]

    context = build_context("come rest", memories, max_memories=3)

    assert [item["id"] for item in context["memories"]] == [
        "habit:observe_first",
        "habit:likes_bed",
    ]


def test_context_prefers_confirmed_then_confidence() -> None:
    memories = [
        MemoryRecord("habit:a", "observation", "video", 0.95),
        MemoryRecord("habit:b", "confirmed", "user", 0.60),
    ]

    context = build_context("hello", memories, max_memories=1)

    assert context["memories"][0]["id"] == "habit:b"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_context.py -q
```

Expected: FAIL because `pet_companion.behavior.context` does not exist.

- [ ] **Step 3: Implement context construction**

```python
# src/pet_companion/behavior/context.py
from dataclasses import asdict, dataclass
from typing import Literal


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    status: Literal["observation", "candidate", "confirmed"]
    source_kind: Literal["user", "video", "interaction", "simulation"]
    confidence: float


def build_context(
    user_input: str,
    memories: list[MemoryRecord],
    max_memories: int = 5,
) -> dict[str, object]:
    eligible = [record for record in memories if record.source_kind != "simulation"]
    eligible.sort(
        key=lambda record: (record.status == "confirmed", record.confidence),
        reverse=True,
    )
    return {
        "user_input": user_input,
        "memories": [asdict(record) for record in eligible[:max_memories]],
    }
```

- [ ] **Step 4: Run context tests**

Run:

```bash
uv run pytest tests/test_context.py -q
```

Expected: two passing tests.

- [ ] **Step 5: Commit**

```bash
git add src/pet_companion/behavior/context.py tests/test_context.py
git commit -m "feat: build evidence-safe behavior context"
```

### Task 5: Add a model director with validated fallback

**Phase A files (`feat: add validated behavior director fallback`):**
- Create: `src/pet_companion/behavior/director.py`
- Create: `tests/test_director.py`
- Create: `scripts/run_director_bakeoff.py`

**Phase B files (`fix: harden director provider boundary`):**
- Modify: `src/pet_companion/contracts.py`
- Modify: `src/pet_companion/behavior/director.py`
- Modify: `tests/test_contracts.py`
- Modify: `tests/test_director.py`
- Modify: `docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md`

#### Phase A: Initial director feature

- [ ] **Step 1: Write failing director tests**

```python
# tests/test_director.py
import asyncio

import pytest

from pet_companion.behavior.director import Director, DirectorResult


class FakeModel:
    def __init__(
        self,
        payload: dict[str, object] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ):
        self.payload = payload
        self.error = error
        self.delay_seconds = delay_seconds

    async def generate_intent(self, context: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


@pytest.mark.asyncio
async def test_invalid_model_output_degrades_to_safe_plan() -> None:
    director = Director(FakeModel(payload={"intent": "run_code"}))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert isinstance(result, DirectorResult)
    assert result.degraded is True
    assert result.plan["steps"][0]["action"] == "idle_observe"


@pytest.mark.asyncio
async def test_model_timeout_degrades_to_safe_plan() -> None:
    director = Director(
        FakeModel(payload={"unused": True}, delay_seconds=0.02),
        timeout_seconds=0.001,
    )

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert result.reason == "model_error"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_director.py -q
```

Expected: FAIL because `Director` does not exist.

- [ ] **Step 3: Implement the director and safe fallback**

```python
# src/pet_companion/behavior/director.py
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types
from jsonschema import ValidationError

from pet_companion.behavior.compiler import compile_intent


class IntentModel(Protocol):
    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        raise NotImplementedError


class GeminiIntentModel:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("GOOGLE_API_KEY is required for live behavior direction")
        self._client = genai.Client(api_key=api_key)
        self._model = model
        schema_path = (
            Path(__file__).resolve().parents[3] / "contracts" / "behavior-intent.schema.json"
        )
        self._schema = json.loads(schema_path.read_text())

    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        prompt = (
            "You are a cat behavior director. Return one JSON object matching the supplied schema. "
            "Use only enum values from the schema. Never emit code, URLs, animation names, or "
            "claims unsupported by reason_refs. Context: " + json.dumps(context, ensure_ascii=False)
        )
        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=self._schema,
            ),
        )
        if not response.text:
            raise ValueError("behavior model returned no JSON")
        return json.loads(response.text)


@dataclass(frozen=True)
class DirectorResult:
    plan: dict[str, Any]
    degraded: bool
    reason: str


def _fallback_intent() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "intent_id": "fallback_observe",
        "intent": "observe",
        "emotion": "calm",
        "intensity": 0.2,
        "target": {"kind": "none", "id": ""},
        "reason_refs": [],
        "caption_mode": "off",
    }


class Director:
    def __init__(self, model: IntentModel, timeout_seconds: float = 2.5):
        self._model = model
        self._timeout_seconds = timeout_seconds

    async def direct(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> DirectorResult:
        try:
            intent = await asyncio.wait_for(
                self._model.generate_intent(context),
                timeout=self._timeout_seconds,
            )
            plan = compile_intent(intent, available_props)
            return DirectorResult(plan=plan, degraded=False, reason="model")
        except (ValidationError, TimeoutError, ValueError, KeyError, TypeError):
            plan = compile_intent(_fallback_intent(), available_props)
            return DirectorResult(plan=plan, degraded=True, reason="model_error")
```

```python
# scripts/run_director_bakeoff.py
import asyncio

from pet_companion.behavior.director import Director, GeminiIntentModel
from pet_companion.contracts import validate_action_plan
from pet_companion.settings import Settings


async def main() -> None:
    settings = Settings()
    director = Director(
        GeminiIntentModel(
            settings.google_api_key.get_secret_value(),
            settings.director_model,
        ),
        timeout_seconds=settings.director_timeout_seconds,
    )
    context = {
        "user_input": "去你最喜欢的窝里休息吧",
        "memories": [
            {
                "id": "habit:observe_first",
                "status": "confirmed",
                "source_kind": "user",
                "confidence": 1.0,
            }
        ],
    }
    degraded = 0
    for _ in range(20):
        result = await director.direct(context, {"favorite_bed"})
        validate_action_plan(result.plan)
        degraded += int(result.degraded)
    print(f"runs=20 degraded={degraded}")
    raise SystemExit(0 if degraded <= 2 else 1)


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 4: Run director tests and gate the live provider bake-off**

Run:

```bash
uv run pytest tests/test_director.py -q
uv run python -m py_compile scripts/run_director_bakeoff.py
```

Expected: two passing tests and a compiling bake-off script. Check whether
`GOOGLE_API_KEY` is nonempty without printing it. With no key, do not run paid
calls and confirm a forced-empty key fails clearly. With an existing key and
explicit authorization, run the live bake-off; it validates 20 ActionPlans and
allows no more than two degraded results.

- [ ] **Step 5: Commit**

```bash
git add src/pet_companion/behavior/director.py tests/test_director.py scripts/run_director_bakeoff.py
git commit -m "feat: add validated behavior director fallback"
```

#### Phase B: Harden provider, response, and packaged-resource boundaries

- [ ] **Step 6: Add provider, schema-resource, strict-output, success, and cancellation regressions**

Replace `tests/test_director.py` with this RED form:

```python
import asyncio
from typing import Any

import httpx
import pytest
from google.genai import errors

import pet_companion.behavior.director as director_module
from pet_companion.behavior.director import Director, DirectorResult, GeminiIntentModel
from pet_companion.contracts import validate_action_plan


class FakeModel:
    def __init__(
        self,
        payload: dict[str, object] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ):
        self.payload = payload
        self.error = error
        self.delay_seconds = delay_seconds

    async def generate_intent(self, context: dict[str, object]) -> dict[str, object]:
        await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


class FakeResponse:
    def __init__(self, text: str | None):
        self.text = text


class FakeModels:
    def __init__(
        self,
        response_text: str | None = None,
        error: Exception | None = None,
    ):
        self.response_text = response_text
        self.error = error

    async def generate_content(self, **kwargs: object) -> FakeResponse:
        if self.error is not None:
            raise self.error
        return FakeResponse(self.response_text)


class FakeAio:
    def __init__(self, models: FakeModels):
        self.models = models


class FakeGenAIClient:
    def __init__(
        self,
        response_text: str | None = None,
        error: Exception | None = None,
    ):
        self.aio = FakeAio(FakeModels(response_text=response_text, error=error))


class CancellableModel:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def valid_settle_intent() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "intent_id": "intent_test_01",
        "intent": "approach_and_settle",
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": ["habit:observe_first"],
        "caption_mode": "optional",
    }


@pytest.mark.asyncio
async def test_valid_model_output_compiles_favorite_bed_sequence() -> None:
    director = Director(FakeModel(payload=valid_settle_intent()))

    result = await director.direct(
        {"user_input": "rest", "memories": []},
        {"favorite_bed"},
    )

    assert result.degraded is False
    assert result.reason == "model"
    assert [step["action"] for step in result.plan["steps"]] == [
        "look_at",
        "walk_to",
        "enter_bed",
        "turn_in_bed",
        "settle",
    ]
    validate_action_plan(result.plan)


@pytest.mark.asyncio
async def test_invalid_model_output_degrades_to_safe_plan() -> None:
    director = Director(FakeModel(payload={"intent": "run_code"}))

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert isinstance(result, DirectorResult)
    assert result.degraded is True
    assert result.plan["steps"][0]["action"] == "idle_observe"


@pytest.mark.asyncio
async def test_model_timeout_degrades_to_safe_plan() -> None:
    director = Director(
        FakeModel(payload={"unused": True}, delay_seconds=0.02),
        timeout_seconds=0.001,
    )

    result = await director.direct({"user_input": "hello", "memories": []}, set())

    assert result.degraded is True
    assert result.reason == "model_error"


@pytest.mark.parametrize(
    "provider_error",
    [
        errors.ServerError(503, {"message": "down"}),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["google-server-error", "httpx-read-timeout"],
)
@pytest.mark.asyncio
async def test_provider_failure_degrades_to_safe_plan(
    monkeypatch: pytest.MonkeyPatch,
    provider_error: Exception,
) -> None:
    fake_client = FakeGenAIClient(error=provider_error)
    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    model = GeminiIntentModel("test-key", "test-model")

    result = await Director(model).direct(
        {"user_input": "hello", "memories": []},
        set(),
    )

    assert result.degraded is True
    assert result.reason == "model_error"
    assert result.plan["steps"][0]["action"] == "idle_observe"
    validate_action_plan(result.plan)


def test_gemini_model_loads_canonical_behavior_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []
    expected_schema = {"type": "object"}
    fake_client = FakeGenAIClient(response_text="{}")

    def fake_load_contract_schema(name: str) -> dict[str, Any]:
        requested.append(name)
        return expected_schema

    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    monkeypatch.setattr(
        director_module,
        "load_contract_schema",
        fake_load_contract_schema,
        raising=False,
    )

    model = GeminiIntentModel("test-key", "test-model")

    assert requested == ["behavior-intent.schema.json"]
    assert model._schema is expected_schema


@pytest.mark.parametrize(
    "response_text",
    ["", "[]", '{"intent": NaN}', "{"],
    ids=["empty", "array", "non-finite", "malformed"],
)
@pytest.mark.asyncio
async def test_gemini_model_rejects_invalid_response_as_domain_error(
    monkeypatch: pytest.MonkeyPatch,
    response_text: str,
) -> None:
    fake_client = FakeGenAIClient(response_text=response_text)
    monkeypatch.setattr(director_module.genai, "Client", lambda api_key: fake_client)
    model = GeminiIntentModel("test-key", "test-model")

    with pytest.raises(Exception) as error_info:
        await model.generate_intent({"user_input": "hello", "memories": []})

    assert error_info.type is director_module.IntentModelError
    assert str(error_info.value) == "behavior provider returned invalid JSON"


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_cancels_model() -> None:
    model = CancellableModel()
    task = asyncio.create_task(Director(model).direct({}, set()))
    await model.started.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.cancelled.is_set()
```

Add these public contract-helper tests to `tests/test_contracts.py`, and exercise
the schema loader inside `test_contracts_fall_back_to_package_resources`:

```python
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


# Inside test_contracts_fall_back_to_package_resources, after monkeypatching:
schema = contracts.load_contract_schema("behavior-intent.schema.json")
assert schema["type"] == "object"
```

- [ ] **Step 7: Capture Phase B RED and the passing characterizations**

Run:

```bash
uv run pytest -q \
  tests/test_director.py::test_valid_model_output_compiles_favorite_bed_sequence \
  tests/test_director.py::test_caller_cancellation_propagates_and_cancels_model
uv run pytest -q tests/test_director.py::test_provider_failure_degrades_to_safe_plan
uv run pytest -q tests/test_director.py::test_gemini_model_loads_canonical_behavior_schema
uv run pytest -q tests/test_director.py::test_gemini_model_rejects_invalid_response_as_domain_error
uv run pytest -q \
  tests/test_contracts.py::test_decode_json_object_is_public_and_strict \
  tests/test_contracts.py::test_load_contract_schema_requires_known_contract_name \
  tests/test_contracts.py::test_load_contract_schema_returns_canonical_schema \
  tests/test_contracts.py::test_contracts_fall_back_to_package_resources
```

Expected:

- Success and caller cancellation are existing characterizations and pass `2/2`.
- Both provider cases fail because raw Google `ServerError` and HTTPX
  `ReadTimeout` escape.
- The schema seam fails because the source-relative constructor does not call
  `load_contract_schema`.
- All four strict-output cases fail: arrays and NaN are accepted, while empty
  and malformed JSON raise non-domain exceptions.
- The nine selected contract cases fail because the public strict decoder and
  allowlisted schema loader do not exist.

- [ ] **Step 8: Add the public contract API and hardened director**

Use this final `src/pet_companion/contracts.py`:

```python
import json
from functools import lru_cache
from importlib import resources
from math import isfinite
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
_CONTRACT_SCHEMA_NAMES = frozenset(
    {
        "action-plan.schema.json",
        "behavior-intent.schema.json",
    }
)


def _contract_text(*parts: str) -> str:
    if CONTRACTS.is_dir():
        return CONTRACTS.joinpath(*parts).read_text(encoding="utf-8")
    resource = resources.files("pet_companion").joinpath("_contracts", *parts)
    return resource.read_text(encoding="utf-8")


def _reject_non_finite_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number is not permitted: {value}")


def _ensure_finite(value: Any) -> None:
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("non-finite number is not permitted")
    if isinstance(value, dict):
        for key, nested in value.items():
            _ensure_finite(key)
            _ensure_finite(nested)
    elif isinstance(value, list):
        for nested in value:
            _ensure_finite(nested)


def decode_json_object(text: str) -> dict[str, Any]:
    value = json.loads(text, parse_constant=_reject_non_finite_constant)
    if not isinstance(value, dict):
        raise TypeError("JSON root must be an object")
    _ensure_finite(value)
    return value


def load_contract_schema(name: str) -> dict[str, Any]:
    if name not in _CONTRACT_SCHEMA_NAMES:
        raise ValueError(f"unknown contract schema: {name!r}")
    schema = decode_json_object(_contract_text(name))
    Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=2)
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_contract_schema(name))


def validate_behavior_intent(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("behavior-intent.schema.json").validate(value)


def validate_action_plan(value: dict[str, Any]) -> None:
    try:
        _ensure_finite(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    _validator("action-plan.schema.json").validate(value)


def load_fixture(name: str) -> dict[str, Any]:
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("fixture name must be a basename")
    return decode_json_object(_contract_text("fixtures", name))
```

Use this final `src/pet_companion/behavior/director.py`:

```python
import asyncio
import json
from dataclasses import dataclass
from typing import Any, Protocol

from google import genai
from google.genai import types
from jsonschema import ValidationError

from pet_companion.behavior.compiler import compile_intent
from pet_companion.contracts import decode_json_object, load_contract_schema


class IntentModelError(Exception):
    pass


class IntentModel(Protocol):
    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        raise NotImplementedError


class GeminiIntentModel:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("GOOGLE_API_KEY is required for live behavior direction")
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._schema = load_contract_schema("behavior-intent.schema.json")

    async def generate_intent(self, context: dict[str, object]) -> dict[str, Any]:
        prompt = (
            "You are a cat behavior director. Return one JSON object matching the supplied schema. "
            "Use only enum values from the schema. Never emit code, URLs, animation names, or "
            "claims unsupported by reason_refs. Context: " + json.dumps(context, ensure_ascii=False)
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_json_schema=self._schema,
                ),
            )
        except Exception as error:
            raise IntentModelError("behavior provider request failed") from error
        if not response.text:
            raise IntentModelError("behavior provider returned invalid JSON")
        try:
            return decode_json_object(response.text)
        except (TypeError, ValueError) as error:
            raise IntentModelError("behavior provider returned invalid JSON") from error


@dataclass(frozen=True)
class DirectorResult:
    plan: dict[str, Any]
    degraded: bool
    reason: str


def _fallback_intent() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "intent_id": "fallback_observe",
        "intent": "observe",
        "emotion": "calm",
        "intensity": 0.2,
        "target": {"kind": "none", "id": ""},
        "reason_refs": [],
        "caption_mode": "off",
    }


class Director:
    def __init__(self, model: IntentModel, timeout_seconds: float = 2.5):
        self._model = model
        self._timeout_seconds = timeout_seconds

    async def direct(
        self,
        context: dict[str, object],
        available_props: set[str],
    ) -> DirectorResult:
        try:
            intent = await asyncio.wait_for(
                self._model.generate_intent(context),
                timeout=self._timeout_seconds,
            )
            plan = compile_intent(intent, available_props)
            return DirectorResult(plan=plan, degraded=False, reason="model")
        except (ValidationError, TimeoutError, IntentModelError):
            plan = compile_intent(_fallback_intent(), available_props)
            return DirectorResult(plan=plan, degraded=True, reason="model_error")
```

After `IntentModelError` exists, tighten the strict-output test import and
assertion:

```python
from pet_companion.behavior.director import (
    Director,
    DirectorResult,
    GeminiIntentModel,
    IntentModelError,
)

# In test_gemini_model_rejects_invalid_response_as_domain_error:
with pytest.raises(
    IntentModelError,
    match="^behavior provider returned invalid JSON$",
):
    await model.generate_intent({"user_input": "hello", "memories": []})
```

- [ ] **Step 9: Verify GREEN, packaged resources, cancellation, and the live-call gate**

Run:

```bash
uv run pytest tests/test_director.py -q
uv run pytest tests/test_contracts.py -q
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check \
  src/pet_companion/contracts.py \
  src/pet_companion/behavior/director.py \
  tests/test_contracts.py \
  tests/test_director.py

task5_tmp="$(mktemp -d)"
uv build --wheel --out-dir "$task5_tmp/dist"
uv venv "$task5_tmp/venv"
uv pip install --python "$task5_tmp/venv/bin/python" jsonschema google-genai
uv pip install --python "$task5_tmp/venv/bin/python" --no-deps "$task5_tmp"/dist/*.whl
mkdir "$task5_tmp/run"
(
  cd "$task5_tmp/run"
  "$task5_tmp/venv/bin/python" - <<'PY'
from pathlib import Path

import pet_companion.behavior.director as director_module
from pet_companion.behavior.director import GeminiIntentModel

module_path = Path(director_module.__file__).resolve()
assert "site-packages" in module_path.parts
model = GeminiIntentModel("wheel-smoke-key", "wheel-smoke-model")
assert model._schema["$id"].endswith("/behavior-intent.schema.json")
PY
)
```

Expected: 11 director tests, 33 contract tests, and the full suite pass. The
provider cases degrade to schema-valid idle plans; strict response cases raise
the generic domain error; caller cancellation propagates and cancels the model
coroutine. The outside-repository wheel imports from `site-packages` and
constructs `GeminiIntentModel` from packaged `_contracts` without calling the
provider.

Compile/import `scripts/run_director_bakeoff.py` without executing it. Check only
whether `GOOGLE_API_KEY` is nonempty, without printing its value. If absent, do
not run the 20 live calls; verify that a forced-empty key fails clearly before
provider access. If present, obtain explicit authorization before incurring the
20 calls.

- [ ] **Step 10: Commit the hardening follow-up separately**

```bash
git add \
  docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md \
  src/pet_companion/contracts.py \
  src/pet_companion/behavior/director.py \
  tests/test_contracts.py \
  tests/test_director.py
git commit -m "fix: harden director provider boundary"
```

### Task 6: Expose the end-to-end director API

**Files:**
- Modify: `src/pet_companion/api.py`
- Create: `tests/test_api_direct.py`

- [ ] **Step 1: Write a failing API test**

```python
# tests/test_api_direct.py
from fastapi.testclient import TestClient

from pet_companion.api import app


def test_direct_endpoint_returns_action_plan() -> None:
    response = TestClient(app).post(
        "/v1/direct",
        json={
            "user_input": "去你最喜欢的窝休息吧",
            "available_props": ["favorite_bed"],
            "memories": [
                {
                    "id": "habit:observe_first",
                    "status": "confirmed",
                    "source_kind": "user",
                    "confidence": 1.0,
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["plan"]["fallback_action"] == "idle_observe"
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```bash
uv run pytest tests/test_api_direct.py -q
```

Expected: FAIL with HTTP 404.

- [ ] **Step 3: Add the request model and deterministic prototype director**

```python
# src/pet_companion/api.py
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pet_companion.behavior.compiler import compile_intent
from pet_companion.behavior.context import MemoryRecord, build_context

app = FastAPI(title="Pet Companion Risk Slice")


class MemoryInput(BaseModel):
    id: str
    status: Literal["observation", "candidate", "confirmed"]
    source_kind: Literal["user", "video", "interaction", "simulation"]
    confidence: float = Field(ge=0.0, le=1.0)


class DirectRequest(BaseModel):
    user_input: str = Field(min_length=1, max_length=500)
    available_props: list[str] = Field(default_factory=list, max_length=8)
    memories: list[MemoryInput] = Field(default_factory=list, max_length=50)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/direct")
def direct(request: DirectRequest) -> dict[str, object]:
    records = [MemoryRecord(**item.model_dump()) for item in request.memories]
    context = build_context(request.user_input, records)
    confirmed_ids = {item["id"] for item in context["memories"] if item["status"] == "confirmed"}
    intent = {
        "schema_version": "1.0",
        "intent_id": "prototype_director",
        "intent": "approach_and_settle" if "habit:observe_first" in confirmed_ids else "observe",
        "emotion": "cautious_affection",
        "intensity": 0.64,
        "target": {"kind": "prop", "id": "favorite_bed"},
        "reason_refs": sorted(confirmed_ids),
        "caption_mode": "optional",
    }
    plan = compile_intent(intent, set(request.available_props))
    return {"plan": plan, "degraded": False, "context": context}
```

- [ ] **Step 4: Run all Python tests**

Run:

```bash
uv run pytest -q
```

Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/pet_companion/api.py tests/test_api_direct.py
git commit -m "feat: expose behavior direction endpoint"
```

### Task 7: Build the sparse-media identity generation harness

**Files:**
- Create: `src/pet_companion/identity/__init__.py`
- Create: `src/pet_companion/identity/provider.py`
- Create: `src/pet_companion/identity/pipeline.py`
- Create: `src/pet_companion/identity/gemini_provider.py`
- Create: `tests/test_identity_pipeline.py`
- Create: `scripts/generate_identity_fixture.py`
- Create: `scripts/run_identity_bakeoff.py`
- Create: `artifacts/.gitkeep`

- [ ] **Step 1: Write failing pipeline tests with an in-memory provider**

```python
# tests/test_identity_pipeline.py
from io import BytesIO
from pathlib import Path

from PIL import Image

from pet_companion.identity.pipeline import generate_avatar_views


class FakeIdentityProvider:
    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        image = Image.new("RGB", (900, 300), color=(180, 160, 140))
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def test_pipeline_splits_three_equal_views(tmp_path: Path) -> None:
    source = Image.new("RGB", (256, 256), color=(100, 100, 100))
    source_buffer = BytesIO()
    source.save(source_buffer, format="PNG")

    manifest = generate_avatar_views(
        source=source_buffer.getvalue(),
        mime_type="image/png",
        provider=FakeIdentityProvider(),
        output_dir=tmp_path,
    )

    assert [view["name"] for view in manifest["views"]] == ["front", "three_quarter", "side"]
    assert all((tmp_path / view["file"]).exists() for view in manifest["views"])
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```bash
uv run pytest tests/test_identity_pipeline.py -q
```

Expected: FAIL because the identity package does not exist.

- [ ] **Step 3: Implement the provider contract and sheet splitter**

```python
# src/pet_companion/identity/__init__.py
__all__: list[str] = []
```

```python
# src/pet_companion/identity/provider.py
from typing import Protocol


class IdentityProvider(Protocol):
    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        raise NotImplementedError
```

```python
# src/pet_companion/identity/pipeline.py
import hashlib
import json
from io import BytesIO
from pathlib import Path

from PIL import Image

from pet_companion.identity.provider import IdentityProvider

VIEW_NAMES = ("front", "three_quarter", "side")


def generate_avatar_views(
    source: bytes,
    mime_type: str,
    provider: IdentityProvider,
    output_dir: Path,
) -> dict[str, object]:
    output_dir.mkdir(parents=True, exist_ok=True)
    sheet_bytes = provider.generate_sheet(source, mime_type)
    sheet = Image.open(BytesIO(sheet_bytes)).convert("RGBA")
    if sheet.width < 3:
        raise ValueError("identity sheet must be at least three pixels wide")

    boundaries = tuple((index * sheet.width) // 3 for index in range(4))
    views: list[dict[str, object]] = []
    for index, name in enumerate(VIEW_NAMES):
        panel = sheet.crop((boundaries[index], 0, boundaries[index + 1], sheet.height))
        file_name = f"{name}.png"
        path = output_dir / file_name
        panel.save(path)
        views.append(
            {
                "name": name,
                "file": file_name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "width": panel.width,
                "height": panel.height,
            }
        )

    manifest: dict[str, object] = {"schema_version": "1.0", "views": views}
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest
```

- [ ] **Step 4: Implement the live Gemini provider and explicit bake-off scripts**

```python
# src/pet_companion/identity/gemini_provider.py
from google import genai
from google.genai import types


class GeminiIdentityProvider:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise ValueError("GOOGLE_API_KEY is required for live identity generation")
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        prompt = (
            "Create exactly one landscape identity sheet with three equal panels and no borders. "
            "Show the same cat full-body in neutral standing pose: front view, three-quarter view, "
            "and right-side profile. Preserve coat markings, eye color, ear shape, body proportions, "
            "collar, and unusual identity features from the reference. Use a premium realistic 2.5D "
            "game-character style, plain warm-neutral background, consistent scale and lighting. "
            "No text, labels, logos, watermark, props, or extra animals."
        )
        response = self._client.models.generate_content(
            model=self._model,
            contents=[
                types.Part.from_bytes(data=source, mime_type=mime_type),
                prompt,
            ],
            config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
        )
        for candidate in response.candidates or []:
            for part in candidate.content.parts or []:
                if part.inline_data is not None and part.inline_data.data is not None:
                    return bytes(part.inline_data.data)
        raise ValueError("identity provider returned no image")
```

```python
# scripts/generate_identity_fixture.py
from pathlib import Path

from google import genai
from google.genai import types

from pet_companion.settings import Settings


def main() -> None:
    settings = Settings()
    api_key = settings.google_api_key.get_secret_value()
    if not api_key:
        raise SystemExit("Set GOOGLE_API_KEY before generating the synthetic fixture")
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=settings.identity_model,
        contents=(
            "Generate one photorealistic full-body studio photo of an adult silver tabby cat. "
            "Identity anchors: white muzzle, chest and front paws; a small warm orange patch above "
            "the left eye; emerald-green eyes; a nick in the right ear; brick-red collar and round "
            "cobalt-blue tag. Neutral standing pose, warm-gray background, no text or watermark."
        ),
        config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
    )
    output = Path("tests/fixtures/identity/synthetic-cat-source.png")
    output.parent.mkdir(parents=True, exist_ok=True)
    for candidate in response.candidates or []:
        for part in candidate.content.parts or []:
            if part.inline_data is not None and part.inline_data.data is not None:
                output.write_bytes(bytes(part.inline_data.data))
                print(output)
                return
    raise SystemExit("Fixture generation returned no image")


if __name__ == "__main__":
    main()
```

```python
# scripts/run_identity_bakeoff.py
from datetime import UTC, datetime
from pathlib import Path

from pet_companion.identity.gemini_provider import GeminiIdentityProvider
from pet_companion.identity.pipeline import generate_avatar_views
from pet_companion.settings import Settings


def main() -> None:
    settings = Settings()
    api_key = settings.google_api_key.get_secret_value()
    if not api_key:
        raise SystemExit("Set GOOGLE_API_KEY before running the identity bake-off")
    source_path = Path("tests/fixtures/identity/synthetic-cat-source.png")
    if not source_path.exists():
        raise SystemExit(f"Missing fixture: {source_path}")
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir = Path("artifacts/identity-bakeoff") / run_id
    manifest = generate_avatar_views(
        source=source_path.read_bytes(),
        mime_type="image/png",
        provider=GeminiIdentityProvider(api_key, settings.identity_model),
        output_dir=output_dir,
    )
    print(output_dir / "manifest.json")
    print(manifest)


if __name__ == "__main__":
    main()
```

Run:

```bash
uv run pytest tests/test_identity_pipeline.py -q
```

Expected: one passing test. Do not run live generation in CI.

- [ ] **Step 5: Commit**

```bash
git add src/pet_companion/identity tests/test_identity_pipeline.py scripts artifacts/.gitkeep
git commit -m "feat: add sparse-media identity bakeoff harness"
```

### Task 8: Scaffold the Unity project and validate shared fixtures

**Files:**
- Create: `clients/unity/PetCompanion/ProjectSettings/ProjectVersion.txt`
- Create: `clients/unity/PetCompanion/Packages/manifest.json`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanDto.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanValidator.cs`
- Create: `clients/unity/PetCompanion/Assets/Tests/EditMode/ActionPlanValidatorTests.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion.Runtime.asmdef`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Editor/PetCompanion.Editor.asmdef`
- Create: `clients/unity/PetCompanion/Assets/Tests/EditMode/PetCompanion.EditModeTests.asmdef`
- Create: `tests/test_unity_project.py`

- [ ] **Step 1: Create the project manifests**

```text
# clients/unity/PetCompanion/ProjectSettings/ProjectVersion.txt
m_EditorVersion: 6000.3.20f1
m_EditorVersionWithRevision: 6000.3.20f1 (c9ba695d4f07)
```

```json
// clients/unity/PetCompanion/Packages/manifest.json
{
  "dependencies": {
    "com.unity.2d.animation": "13.0.4",
    "com.unity.nuget.newtonsoft-json": "3.2.1",
    "com.unity.test-framework": "1.4.6",
    "com.unity.ugui": "2.0.0"
  }
}
```

```json
// clients/unity/PetCompanion/Assets/PetCompanion.Runtime.asmdef
{
  "name": "PetCompanion.Runtime",
  "rootNamespace": "PetCompanion",
  "references": ["Unity.Newtonsoft.Json"],
  "autoReferenced": true
}
```

```json
// clients/unity/PetCompanion/Assets/PetCompanion/Editor/PetCompanion.Editor.asmdef
{
  "name": "PetCompanion.Editor",
  "rootNamespace": "PetCompanion.EditorTools",
  "references": ["PetCompanion.Runtime"],
  "includePlatforms": ["Editor"],
  "autoReferenced": false
}
```

```json
// clients/unity/PetCompanion/Assets/Tests/EditMode/PetCompanion.EditModeTests.asmdef
{
  "name": "PetCompanion.EditModeTests",
  "rootNamespace": "PetCompanion.Tests",
  "references": ["PetCompanion.Runtime"],
  "optionalUnityReferences": ["TestAssemblies"],
  "includePlatforms": ["Editor"],
  "autoReferenced": false
}
```

- [ ] **Step 2: Write the failing Unity validator test**

```csharp
// clients/unity/PetCompanion/Assets/Tests/EditMode/ActionPlanValidatorTests.cs
using NUnit.Framework;
using PetCompanion.Contracts;

namespace PetCompanion.Tests
{
    public sealed class ActionPlanValidatorTests
    {
        [Test]
        public void RejectsUnknownAction()
        {
            const string json =
                "{\"schema_version\":\"1.0\",\"plan_id\":\"bad\",\"source\":\"interactive\"," +
                "\"steps\":[{\"action\":\"run_code\"}],\"interrupt_policy\":\"at_safe_transition\"," +
                "\"fallback_action\":\"idle_observe\"}";

            Assert.That(ActionPlanValidator.TryParse(json, out _, out var error), Is.False);
            Assert.That(error, Does.Contain("run_code"));
        }

        [Test]
        public void RejectsOutOfRangeSpeed()
        {
            const string json =
                "{\"schema_version\":\"1.0\",\"plan_id\":\"fast\",\"source\":\"interactive\"," +
                "\"steps\":[{\"action\":\"walk_to\",\"speed\":5.0}]," +
                "\"interrupt_policy\":\"at_safe_transition\",\"fallback_action\":\"idle_observe\"}";

            Assert.That(ActionPlanValidator.TryParse(json, out _, out var error), Is.False);
            Assert.That(error, Does.Contain("speed"));
        }
    }
}
```

- [ ] **Step 3: Run Edit Mode tests to verify failure**

Run:

```bash
unity install 6000.3.20f1 -m android ios webgl
./scripts/unity.sh test editmode
```

Expected: compilation fails because `ActionPlanValidator` does not exist.

- [ ] **Step 4: Implement DTOs and validation**

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanDto.cs
using System;
using System.Collections.Generic;
using Newtonsoft.Json;

namespace PetCompanion.Contracts
{
    [Serializable]
    public sealed class ActionStepDto
    {
        [JsonProperty("action")] public string Action = "";
        [JsonProperty("duration_ms")] public int? DurationMs;
        [JsonProperty("speed")] public float? Speed;
        [JsonProperty("intensity")] public float? Intensity;
        [JsonProperty("tail_speed")] public float? TailSpeed;
        [JsonProperty("loops")] public int? Loops;
        [JsonProperty("target")] public string Target = "";
        [JsonProperty("variant")] public string Variant = "";
    }

    [Serializable]
    public sealed class ActionPlanDto
    {
        [JsonProperty("schema_version")] public string SchemaVersion = "";
        [JsonProperty("plan_id")] public string PlanId = "";
        [JsonProperty("source")] public string Source = "";
        [JsonProperty("steps")] public List<ActionStepDto> Steps = new();
        [JsonProperty("interrupt_policy")] public string InterruptPolicy = "";
        [JsonProperty("fallback_action")] public string FallbackAction = "";
    }
}
```

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanValidator.cs
using System.Collections.Generic;
using Newtonsoft.Json;

namespace PetCompanion.Contracts
{
    public static class ActionPlanValidator
    {
        private static readonly HashSet<string> AllowedActions = new()
        {
            "idle_observe", "look_at", "walk_to", "greet", "play_ball",
            "enter_bed", "turn_in_bed", "settle", "withdraw"
        };

        public static bool TryParse(string json, out ActionPlanDto plan, out string error)
        {
            plan = null;
            error = "";
            try
            {
                plan = JsonConvert.DeserializeObject<ActionPlanDto>(json);
            }
            catch (JsonException exception)
            {
                error = exception.Message;
                return false;
            }

            if (
                plan == null
                || plan.SchemaVersion != "1.0"
                || plan.PlanId.Length < 1
                || plan.PlanId.Length > 80
                || (plan.Source != "interactive" && plan.Source != "simulation")
                || plan.InterruptPolicy != "at_safe_transition"
                || plan.FallbackAction != "idle_observe"
                || plan.Steps.Count is < 1 or > 8
            )
            {
                error = "invalid action plan header";
                return false;
            }

            foreach (var step in plan.Steps)
            {
                if (!AllowedActions.Contains(step.Action))
                {
                    error = $"unknown action: {step.Action}";
                    return false;
                }
                if (
                    step.DurationMs.HasValue
                    && (step.DurationMs.Value < 100 || step.DurationMs.Value > 10000)
                )
                {
                    error = $"duration_ms out of range for {step.Action}";
                    return false;
                }
                if (
                    step.Speed.HasValue
                    && (step.Speed.Value < 0.1f || step.Speed.Value > 1f)
                )
                {
                    error = $"speed out of range for {step.Action}";
                    return false;
                }
                if (
                    (step.Intensity.HasValue
                        && (step.Intensity.Value < 0f || step.Intensity.Value > 1f))
                    || (step.TailSpeed.HasValue
                        && (step.TailSpeed.Value < 0f || step.TailSpeed.Value > 1f))
                )
                {
                    error = $"intensity out of range for {step.Action}";
                    return false;
                }
                if (
                    step.Loops.HasValue
                    && (step.Loops.Value < 1 || step.Loops.Value > 3)
                )
                {
                    error = $"loops out of range for {step.Action}";
                    return false;
                }
            }

            return true;
        }
    }
}
```

Run:

```bash
./scripts/unity.sh test editmode
```

Expected: Unity XML result reports all Edit Mode tests passed.

- [ ] **Step 5: Commit**

```bash
git add clients/unity/PetCompanion
git commit -m "feat: validate shared action plans in Unity"
```

### Task 9: Implement the local autonomous utility selector

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/UtilityActionSelector.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AutonomousLifeLoop.cs`
- Create: `clients/unity/PetCompanion/Assets/Tests/EditMode/UtilityActionSelectorTests.cs`

- [ ] **Step 1: Write failing utility-selection tests**

```csharp
// clients/unity/PetCompanion/Assets/Tests/EditMode/UtilityActionSelectorTests.cs
using System.Collections.Generic;
using NUnit.Framework;
using PetCompanion.Runtime;

namespace PetCompanion.Tests
{
    public sealed class UtilityActionSelectorTests
    {
        [Test]
        public void HighBoredomSelectsPlayWhenOffCooldown()
        {
            var state = new LifeState(energy: 0.8f, stimulationNeed: 0.9f, comfort: 0.5f);
            var actions = new List<UtilityAction>
            {
                new("settle", 0.2f, 0f, 0.8f),
                new("play_ball", 0.1f, 0.9f, 0f)
            };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.That(selected.Id, Is.EqualTo("play_ball"));
        }

        [Test]
        public void RecentActionReceivesRepeatPenalty()
        {
            var state = new LifeState(energy: 0.8f, stimulationNeed: 0.9f, comfort: 0.5f);
            var actions = new List<UtilityAction>
            {
                new("play_ball", 0.1f, 0.9f, 0.8f),
                new("idle_observe", 0.5f, 0.5f, 0f)
            };

            var selected = UtilityActionSelector.Select(state, actions);

            Assert.That(selected.Id, Is.EqualTo("idle_observe"));
        }
    }
}
```

- [ ] **Step 2: Run Edit Mode tests to verify failure**

Run:

```bash
./scripts/unity.sh test editmode
```

Expected: compilation fails because utility types do not exist.

- [ ] **Step 3: Implement deterministic utility scoring**

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Runtime/UtilityActionSelector.cs
using System;
using System.Collections.Generic;

namespace PetCompanion.Runtime
{
    public readonly struct LifeState
    {
        public LifeState(float energy, float stimulationNeed, float comfort)
        {
            Energy = energy;
            StimulationNeed = stimulationNeed;
            Comfort = comfort;
        }

        public float Energy { get; }
        public float StimulationNeed { get; }
        public float Comfort { get; }
    }

    public readonly struct UtilityAction
    {
        public UtilityAction(
            string id,
            float basePreference,
            float stimulationWeight,
            float repeatPenalty
        )
        {
            Id = id;
            BasePreference = basePreference;
            StimulationWeight = stimulationWeight;
            RepeatPenalty = repeatPenalty;
        }

        public string Id { get; }
        public float BasePreference { get; }
        public float StimulationWeight { get; }
        public float RepeatPenalty { get; }
    }

    public static class UtilityActionSelector
    {
        public static UtilityAction Select(LifeState state, IReadOnlyList<UtilityAction> actions)
        {
            if (actions == null)
            {
                throw new ArgumentNullException(nameof(actions));
            }
            if (actions.Count == 0)
            {
                throw new ArgumentException("at least one action is required", nameof(actions));
            }

            var best = actions[0];
            var bestScore = Score(state, best);
            for (var index = 1; index < actions.Count; index++)
            {
                var score = Score(state, actions[index]);
                if (score > bestScore)
                {
                    best = actions[index];
                    bestScore = score;
                }
            }
            return best;
        }

        private static float Score(LifeState state, UtilityAction action)
        {
            // Energy and Comfort remain in the state contract until actions define
            // meaningful, action-specific weights for them.
            return action.BasePreference
                + state.StimulationNeed * action.StimulationWeight
                - action.RepeatPenalty;
        }
    }
}
```

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AutonomousLifeLoop.cs
using System;
using System.Collections.Generic;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public sealed class AutonomousLifeLoop : MonoBehaviour
    {
        [SerializeField] private float decisionIntervalSeconds = 6f;
        public event Action<string> ActionSelected;

        private float _elapsed;
        private readonly List<UtilityAction> _actions = new()
        {
            new UtilityAction("idle_observe", 0.5f, 0.2f, 0f),
            new UtilityAction("play_ball", 0.1f, 0.9f, 0f),
            new UtilityAction("settle", 0.3f, 0f, 0f)
        };

        public void ConfigureDecisionIntervalForTest(float seconds)
        {
            decisionIntervalSeconds = seconds;
        }

        private void Update()
        {
            _elapsed += Time.deltaTime;
            if (_elapsed < decisionIntervalSeconds)
            {
                return;
            }
            _elapsed = 0f;
            var state = new LifeState(0.7f, 0.6f, 0.5f);
            ActionSelected?.Invoke(UtilityActionSelector.Select(state, _actions).Id);
        }
    }
}
```

- [ ] **Step 4: Run Edit Mode tests**

Run:

```bash
./scripts/unity.sh test editmode
```

Expected: all Edit Mode tests pass.

- [ ] **Step 5: Commit**

```bash
git add clients/unity/PetCompanion/Assets/PetCompanion/Runtime clients/unity/PetCompanion/Assets/Tests/EditMode
git commit -m "feat: add autonomous utility behavior"
```

### Task 10: Build the three-angle 2.5D runtime

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AngleSelector.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/ActionRuntime.cs`
- Create: `clients/unity/PetCompanion/Assets/Tests/EditMode/AngleSelectorTests.cs`
- Create: `clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs`
- Create: `clients/unity/PetCompanion/Assets/Tests/PlayMode/PetCompanion.PlayModeTests.asmdef`

- [ ] **Step 1: Write failing angle and runtime tests**

```csharp
// clients/unity/PetCompanion/Assets/Tests/EditMode/AngleSelectorTests.cs
using NUnit.Framework;
using PetCompanion.Runtime;

namespace PetCompanion.Tests
{
    public sealed class AngleSelectorTests
    {
        [TestCase(0f, AvatarAngle.Front)]
        [TestCase(35f, AvatarAngle.ThreeQuarter)]
        [TestCase(90f, AvatarAngle.Side)]
        public void SelectsExpectedAngle(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(24.999f, AvatarAngle.Front)]
        [TestCase(25f, AvatarAngle.ThreeQuarter)]
        [TestCase(64.999f, AvatarAngle.ThreeQuarter)]
        [TestCase(65f, AvatarAngle.Side)]
        [TestCase(-24.999f, AvatarAngle.Front)]
        [TestCase(-25f, AvatarAngle.ThreeQuarter)]
        [TestCase(-65f, AvatarAngle.Side)]
        public void UsesAbsoluteHeadingWithInclusiveBandTransitions(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(360f, AvatarAngle.Front)]
        [TestCase(325f, AvatarAngle.ThreeQuarter)]
        [TestCase(295f, AvatarAngle.Side)]
        [TestCase(385f, AvatarAngle.ThreeQuarter)]
        [TestCase(-360f, AvatarAngle.Front)]
        [TestCase(-325f, AvatarAngle.ThreeQuarter)]
        [TestCase(180f, AvatarAngle.Side)]
        [TestCase(384.999f, AvatarAngle.Front)]
        [TestCase(424.999f, AvatarAngle.ThreeQuarter)]
        [TestCase(425f, AvatarAngle.Side)]
        public void NormalizesToShortestCircularHeading(
            float heading,
            AvatarAngle expected
        )
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(expected)
            );
        }

        [TestCase(float.NaN)]
        [TestCase(float.PositiveInfinity)]
        [TestCase(float.NegativeInfinity)]
        public void NonFiniteHeadingFallsBackToFront(float heading)
        {
            Assert.That(
                AngleSelector.Select(heading),
                Is.EqualTo(AvatarAngle.Front)
            );
        }
    }
}
```

```csharp
// clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs
using System.Collections;
using NUnit.Framework;
using PetCompanion.Runtime;
using UnityEngine;
using UnityEngine.TestTools;

namespace PetCompanion.Tests
{
    public sealed class ActionRuntimeTests
    {
        private const string TwoStepPlanJson =
            "{\"schema_version\":\"1.0\","
            + "\"plan_id\":\"playback-order\","
            + "\"source\":\"interactive\","
            + "\"steps\":["
            + "{\"action\":\"look_at\"},"
            + "{\"action\":\"settle\",\"duration_ms\":250}"
            + "],"
            + "\"interrupt_policy\":\"at_safe_transition\","
            + "\"fallback_action\":\"idle_observe\"}";

        [Test]
        public void PlaybackPlanPreservesStepThenFallbackOrder()
        {
            var playback = ActionPlaybackPlan.FromJson(
                TwoStepPlanJson
            );

            Assert.That(playback.IsFallbackOnly, Is.False);
            Assert.That(playback.Frames, Has.Count.EqualTo(3));
            Assert.That(
                playback.Frames[0].Action,
                Is.EqualTo("look_at")
            );
            Assert.That(
                playback.Frames[0].DurationSeconds,
                Is.EqualTo(0.1f).Within(0.0001f)
            );
            Assert.That(
                playback.Frames[1].Action,
                Is.EqualTo("settle")
            );
            Assert.That(
                playback.Frames[1].DurationSeconds,
                Is.EqualTo(0.25f).Within(0.0001f)
            );
            Assert.That(
                playback.Frames[2].Action,
                Is.EqualTo("idle_observe")
            );
            Assert.That(
                playback.Frames[2].DurationSeconds,
                Is.Zero
            );
        }

        [TestCase(null)]
        [TestCase("")]
        [TestCase("{")]
        [TestCase(
            "{\"schema_version\":\"1.0\","
                + "\"steps\":[{\"action\":\"bad\"}]}"
        )]
        public void InvalidJsonCreatesIdleOnlyFallback(string json)
        {
            var playback = ActionPlaybackPlan.FromJson(json);

            Assert.That(playback.IsFallbackOnly, Is.True);
            Assert.That(playback.Frames, Has.Count.EqualTo(1));
            Assert.That(
                playback.Frames[0].Action,
                Is.EqualTo("idle_observe")
            );
            Assert.That(
                playback.Frames[0].DurationSeconds,
                Is.Zero
            );
        }

        [UnityTest]
        public IEnumerator InvalidPlanFallsBackToIdle()
        {
            var gameObject = new GameObject("runtime");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );

            runtime.PlayJson(
                "{\"schema_version\":\"1.0\","
                    + "\"steps\":[{\"action\":\"bad\"}]}"
            );
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator ValidPlanAdvancesThroughStepsThenFallback()
        {
            var gameObject = new GameObject("runtime-order");
            var runtime = gameObject.AddComponent<ActionRuntime>();

            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );

            yield return new WaitForSeconds(0.15f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("settle")
            );

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator InvalidPlanStopsPriorPlayback()
        {
            var gameObject = new GameObject("runtime-interruption");
            var runtime = gameObject.AddComponent<ActionRuntime>();
            runtime.PlayJson(TwoStepPlanJson);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("look_at")
            );

            runtime.PlayJson(null);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );

            yield return new WaitForSeconds(0.3f);
            Assert.That(
                runtime.CurrentAction,
                Is.EqualTo("idle_observe")
            );
            Object.Destroy(gameObject);
        }

        [UnityTest]
        public IEnumerator AutonomousLoopEmitsAValidActionWithoutServer()
        {
            var gameObject = new GameObject("life-loop");
            var lifeLoop = gameObject.AddComponent<AutonomousLifeLoop>();
            lifeLoop.ConfigureDecisionIntervalForTest(0f);
            string selected = null;
            lifeLoop.ActionSelected += action => selected = action;

            yield return null;

            Assert.That(
                selected == "idle_observe"
                    || selected == "play_ball"
                    || selected == "settle",
                Is.True
            );
            Object.Destroy(gameObject);
        }
    }
}
```

```json
// clients/unity/PetCompanion/Assets/Tests/PlayMode/PetCompanion.PlayModeTests.asmdef
{
  "name": "PetCompanion.PlayModeTests",
  "rootNamespace": "PetCompanion.Tests",
  "references": ["PetCompanion.Runtime"],
  "optionalUnityReferences": ["TestAssemblies"],
  "autoReferenced": false
}
```

`PetCompanion.Contracts` is a namespace compiled into the
`PetCompanion.Runtime` assembly by the root asmdef; there is no separate
`PetCompanion.Contracts` assembly reference to add. If the contracts are split
into their own asmdef later, both runtime and test asmdefs must reference it
explicitly because asmdef references are not transitive.

Unity Test Framework 1.4.6 ships a customized NUnit 3.5 surface. Keep these
tests to compatible assertions such as sequential `Assert.That` calls; do not
use newer aggregate-assertion or multi-value constraint helpers.

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Expected: compilation fails because angle and runtime types do not exist.

- [ ] **Step 3: Implement angle selection and safe playback**

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AngleSelector.cs
using System;

namespace PetCompanion.Runtime
{
    public enum AvatarAngle
    {
        Front,
        ThreeQuarter,
        Side
    }

    public static class AngleSelector
    {
        public static AvatarAngle Select(float headingDegrees)
        {
            if (
                float.IsNaN(headingDegrees)
                || float.IsInfinity(headingDegrees)
            )
            {
                return AvatarAngle.Front;
            }

            var normalizedHeading = headingDegrees % 360f;
            if (normalizedHeading > 180f)
            {
                normalizedHeading -= 360f;
            }
            else if (normalizedHeading < -180f)
            {
                normalizedHeading += 360f;
            }

            var heading = Math.Abs(normalizedHeading);
            if (heading < 25f)
            {
                return AvatarAngle.Front;
            }
            if (heading < 65f)
            {
                return AvatarAngle.ThreeQuarter;
            }
            return AvatarAngle.Side;
        }
    }
}
```

```csharp
// clients/unity/PetCompanion/Assets/PetCompanion/Runtime/ActionRuntime.cs
using System.Collections;
using System.Collections.Generic;
using PetCompanion.Contracts;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public readonly struct ActionPlaybackFrame
    {
        internal ActionPlaybackFrame(
            string action,
            float durationSeconds
        )
        {
            Action = action;
            DurationSeconds = durationSeconds;
        }

        public string Action { get; }

        public float DurationSeconds { get; }
    }

    public sealed class ActionPlaybackPlan
    {
        private const string IdleAction = "idle_observe";
        private const int DefaultDurationMilliseconds = 100;

        private ActionPlaybackPlan(
            IReadOnlyList<ActionPlaybackFrame> frames,
            bool isFallbackOnly
        )
        {
            Frames = frames;
            IsFallbackOnly = isFallbackOnly;
        }

        public IReadOnlyList<ActionPlaybackFrame> Frames { get; }

        public bool IsFallbackOnly { get; }

        public static ActionPlaybackPlan FromJson(string json)
        {
            if (
                !ActionPlanValidator.TryParse(
                    json,
                    out var plan,
                    out _
                )
            )
            {
                return CreateFallback();
            }

            var frames = new List<ActionPlaybackFrame>(
                plan.Steps.Count + 1
            );
            foreach (var step in plan.Steps)
            {
                frames.Add(
                    new ActionPlaybackFrame(
                        step.Action,
                        (step.DurationMs
                            ?? DefaultDurationMilliseconds) / 1000f
                    )
                );
            }
            frames.Add(
                new ActionPlaybackFrame(plan.FallbackAction, 0f)
            );
            return new ActionPlaybackPlan(
                frames.AsReadOnly(),
                isFallbackOnly: false
            );
        }

        private static ActionPlaybackPlan CreateFallback()
        {
            var frames = new List<ActionPlaybackFrame>
            {
                new ActionPlaybackFrame(IdleAction, 0f)
            };
            return new ActionPlaybackPlan(
                frames.AsReadOnly(),
                isFallbackOnly: true
            );
        }
    }

    public sealed class ActionRuntime : MonoBehaviour
    {
        public string CurrentAction { get; private set; } = "idle_observe";

        public void PlayJson(string json)
        {
            StopAllCoroutines();
            var playback = ActionPlaybackPlan.FromJson(json);
            if (playback.IsFallbackOnly)
            {
                CurrentAction = playback.Frames[0].Action;
                return;
            }

            StartCoroutine(Play(playback));
        }

        private IEnumerator Play(ActionPlaybackPlan playback)
        {
            foreach (var frame in playback.Frames)
            {
                CurrentAction = frame.Action;
                if (frame.DurationSeconds > 0f)
                {
                    yield return new WaitForSeconds(
                        frame.DurationSeconds
                    );
                }
            }
        }
    }
}
```

- [ ] **Step 4: Run Edit Mode and Play Mode tests**

Run:

```bash
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Expected: all Unity tests pass.

- [ ] **Step 5: Commit**

```bash
git add clients/unity/PetCompanion/Assets
git commit -m "feat: add three-angle action runtime foundation"
```

### Task 11: Connect Unity to the director API

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/AssemblyInfo.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BackendProtocol.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BackendClient.cs`
- Create:
  `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BoundedDownloadHandler.cs`
- Create:
  `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BoundedResponseBuffer.cs`
- Create:
  `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/RequestGenerationGate.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Editor/BuildValidationScene.cs`
- Create with a trusted native Unity Editor:
  `clients/unity/PetCompanion/Assets/Scenes/Validation.unity`
- Modify:
  `clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanValidator.cs`
- Modify:
  `clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs`
- Create:
  `clients/unity/PetCompanion/Assets/Tests/PlayMode/BackendTransportTests.cs`
- Modify:
  `clients/unity/PetCompanion/Assets/Tests/PlayMode/PetCompanion.PlayModeTests.asmdef`
- Modify: `tests/test_unity_project.py`
- Extend locally, but do not commit: ignored `work/dotnet-tests/` C# 9
  compatibility harness

`Validation.unity` is a native Unity serialization artifact. Do not hand-author
Unity YAML or invent `.meta` GUID references. Until a trusted, correctly signed
Unity 6000.3.20f1 Editor is available, keep the auditable
`BuildValidationScene.cs` generator and report the scene file, import, and
hierarchy verification as blocked.

- [ ] **Step 1: Add protocol and fallback tests before implementation**

Add ordinary NUnit tests in `ActionRuntimeTests.cs` for the pure
`BackendProtocol` seam:

- `BuildDirectRequestJson` round-trips quotes, backslashes, newlines, Chinese,
  emoji, every U+0000 through U+001F control character, and a JSON null without
  producing malformed JSON.
- The request has exactly `user_input`, `available_props`, and `memories`;
  props are exactly `["favorite_bed"]` and memories are empty.
- `IsValidUserInput` matches the API's 1 through 500 Unicode-code-point bounds.
  Null, empty, and 501 code points are rejected locally; whitespace is not
  stripped because the FastAPI contract does not strip it.
- Endpoint construction accepts HTTPS and loopback HTTP only. It rejects null,
  empty, relative, non-loopback HTTP, non-HTTP schemes, userinfo, query,
  fragment, and malformed inputs without throwing.
- A plan is selected only from an exact response envelope containing an object
  `plan`, boolean `degraded`, and object `context`, and only when
  `ActionPlanValidator` accepts the plan.
- Null, empty, oversized, malformed, non-object, non-RFC-8259, duplicate-key,
  wrong-shape, missing-plan, and invalid-plan responses all select one strictly
  valid simulation-source offline idle plan.

Use only APIs supported by Unity Test Framework 1.4.6 / NUnit 3.5. Do not use
`Assert.Multiple` or `Is.AnyOf`. Because the Play Mode tests directly use
Json.NET tokens, add `Unity.Newtonsoft.Json` directly to the Play Mode test
asmdef; asmdef references are not transitive.

Add native-only `[UnityTest]` coverage:

- Start a valid 10-second `look_at` action, direct to
  `http://127.0.0.1:1`, and assert that the client actively replaces it with
  offline idle. A short plan is invalid test setup because it could naturally
  return to idle during the three-second network timeout.
- Configure null and empty base URLs from a non-idle state and assert immediate
  safe fallback without constructing a malformed request.

The ignored .NET harness compiles `[UnityTest]` methods but does not execute
them.

- Add ordinary NUnit tests in `BackendTransportTests.cs` for the pure bounded
  byte buffer and request-generation gate. Cover chunked multi-byte UTF-8,
  the exact 64 KiB boundary, one-byte overflow, declared-length overflow,
  bytes beyond a declared length, invalid UTF-8, first-generation currency,
  replacement invalidation, and explicit lifecycle invalidation.
- Add static adapter checks in `tests/test_unity_project.py` for redirect
  blocking, bounded-handler wiring, size-before-whitespace guard ordering,
  internals visibility, latest-request lifecycle wiring, and the absence of
  broad `catch (Exception)` swallowing in `BackendClient`.

- [ ] **Step 2: Capture RED in the C# 9 harness**

Run:

```bash
PET_COMPANION_REPO_ROOT="$PWD" \
DOTNET_CLI_HOME="$PWD/work/dotnet-home" \
./work/dotnet/dotnet test \
  work/dotnet-tests/PetCompanion.Contracts.Tests.csproj \
  --no-restore --nologo --verbosity minimal
```

Expected before implementation: `CS0103` for missing `BackendProtocol` and
`CS0246` for missing `BackendClient`. The 2026-07-26 Task 11 execution observed
those exact failures after a clean 134-test baseline.

- [ ] **Step 3: Implement the pure protocol seam**

`BackendProtocol.cs` must not depend on `UnityEngine.Networking`.

- Serialize the request with the project Json.NET `JObject` / `JArray`
  serializer. Do not concatenate JSON or add a hand-written escape function.
- Build the endpoint with `Uri.TryCreate`; normalize trailing slashes, permit
  HTTPS or loopback HTTP, and return failure for unsafe or invalid base URLs.
- Reject response text above the explicit size limit before parsing.
- Check null, empty, and size limits before scanning for whitespace, so an
  oversized whitespace response is rejected in constant time before the
  linear whitespace check.
- Check strict RFC 8259 transport, reject duplicate properties, require the
  exact response envelope shape, serialize its `plan` token, and pass that text
  through `ActionPlanValidator.TryParse`.
- Construct the single offline simulation idle plan with Json.NET and validate
  it once with `ActionPlanValidator`; every failure path returns that plan.
- Keep the strict-transport helper internal to the runtime assembly rather than
  expanding the public contracts API.

- [ ] **Step 4: Implement the UnityWebRequest adapter**

`BackendClient` must require an `ActionRuntime`, accept configuration without
calling `TrimEnd` on a possibly null value, and short-circuit before networking
when the runtime, input, or endpoint is invalid.

- Disable redirects with `redirectLimit = 0`; a validated origin must not be
  able to redirect the client to an unvalidated destination.
- Replace `DownloadHandlerBuffer` with `BoundedDownloadHandler`, a
  `DownloadHandlerScript` backed by a fixed-capacity
  `BoundedResponseBuffer`. The handler must reject a declared or streamed body
  above 64 KiB before retaining excess bytes, reassemble chunked UTF-8, and
  decode with strict invalid-byte rejection. The post-download character check
  remains defense in depth, not the hard transport boundary.
- Use a latest-request-wins generation gate. On the first `MoveNext`,
  `DirectForTest` must begin a generation and abort the prior active request
  before resolving the runtime or validating the new input/endpoint. Every
  remote and offline result applies only to the captured runtime when that
  generation is still current.
- `Configure`, `OnDisable`, and `OnDestroy` must invalidate the current
  generation and abort the active request. An old coroutine may dispose only
  its own request and must not clear a newer request from `_activeRequest`.
- Connection failure, timeout, and protocol error flow through
  `UnityWebRequest.result` to the strict offline plan. Malformed success
  responses and invalid plans also select that plan. Do not broadly swallow
  construction, `SendWebRequest`, `Abort`, or `ActionRuntime.PlayJson`
  exceptions; programming and lifecycle errors must remain observable.

The adapter must remain compatible with Unity 6 and C# 9.

- [ ] **Step 5: Add the auditable validation-scene generator**

`BuildValidationScene.Create` must create:

- orthographic `Main Camera` at `(0, 0, -10)`;
- `Pet` with `ActionRuntime`, `BackendClient`, and `AutonomousLifeLoop`; and
- `Front`, `ThreeQuarter`, and `Side` children, each with a `SpriteRenderer`.

It saves only through `EditorSceneManager.SaveScene` to
`Assets/Scenes/Validation.unity`. `tests/test_unity_project.py` statically
audits the generator source, but that test is not scene import or hierarchy
proof.

The ignored harness may add minimal UnityEngine, UnityWebRequest,
`DownloadHandlerScript`, and EditorSceneManager stubs to compile the runtime
and Editor adapters with `LangVersion=9.0`. Its network, abort, native download
callback, and scene methods must throw `NotSupportedException`; it must not fake
transport, coroutine scheduling, cancellation, native response callbacks,
scene serialization, or Editor success.

- [ ] **Step 6: Generate and verify the scene only with a trusted Editor**

When a trusted Unity 6000.3.20f1 Editor is available:

```bash
UNITY_EDITOR_BINARY="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity}"
"${UNITY_EDITOR_BINARY}" \
  -batchmode \
  -nographics \
  -quit \
  -projectPath clients/unity/PetCompanion \
  -executeMethod PetCompanion.EditorTools.BuildValidationScene.Create \
  -logFile clients/unity/PetCompanion/Logs/build-validation-scene.log
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Require a zero exit status, a saved `Validation.unity`, successful import, the
expected hierarchy/components, and passing native Edit/Play Mode tests. Do not
claim these checks from source inspection or the .NET harness.

Current 2026-07-26 boundary: no trusted native Editor is installed. Redirected
China-distribution packages had mismatched contents and invalid signatures and
were not executed. Therefore `-executeMethod`, native Unity tests,
UnityWebRequest/coroutine behavior, native `DownloadHandlerScript` callbacks,
request abort/cancellation timing, scene serialization, and scene import have
not run; `Validation.unity` remains intentionally absent rather than fabricated.

- [ ] **Step 7: Run a layered API smoke, not a Unity end-to-end claim**

Terminal A:

```bash
make api
```

Terminal B:

```bash
curl -sS -X POST http://127.0.0.1:8080/v1/direct \
  -H 'Content-Type: application/json' \
  -d '{
    "user_input":"去窝里休息",
    "available_props":["favorite_bed"],
    "memories":[{
      "id":"habit:observe_first",
      "status":"confirmed",
      "source_kind":"user",
      "confidence":1.0
    }]
  }'
```

Validate the exact envelope and its non-idle plan separately from the C# tests.
The production Task 11 client currently sends `memories=[]`, so its normal API
success plan is also idle. Curl plus isolated Unity tests is a layered smoke;
it does not prove Unity-to-API end-to-end transport. Stop the API with
`Ctrl-C`.

- [ ] **Step 8: Verify the non-native scope and record boundaries**

Run the full C# 9 harness, `pytest`, Ruff, JSON/asmdef parsing, static scene
generator checks, forbidden-NUnit-API scan, and `git diff --check`. Record the
RED and GREEN counts. The ordinary C# harness executes the pure protocol,
buffer, and generation-gate NUnit tests and provides C# 9 compile coverage for
the adapters; it does not execute `[UnityTest]` coroutines or stubbed native
APIs. Report native Unity Edit/Play Mode, UnityWebRequest/coroutines,
`DownloadHandlerScript` callbacks, abort timing, `-executeMethod`,
`Validation.unity` generation, scene import, and hierarchy inspection as not
run until Step 6 is possible.

2026-07-26 review RED evidence:

- the redirect source contract failed before `redirectLimit = 0`;
- bounded-handler source contracts failed and the C# harness reported
  `CS0246` before `BoundedResponseBuffer` existed;
- the guard-order contract failed before the explicit null/empty/size guards;
- latest-request source contracts failed and the C# harness reported `CS0246`
  before `RequestGenerationGate` existed; and
- the no-swallow contract failed while `BackendClient` still contained broad
  `catch (Exception)` blocks.

2026-07-26 non-native GREEN evidence after review fixes:

- C# 9 compatibility harness: 189 passed, 0 failed;
- Python suite: 109 passed;
- Ruff check, JSON/asmdef parsing, static adapter/scene checks,
  forbidden-NUnit-API scan, and `git diff --check`: passed; and
- in-process FastAPI `TestClient` smoke: exact three-field response envelope
  with a first `look_at` step passed.

These results do not change the native boundary above. The in-process API smoke
is not a Unity-to-API transport test, and the ignored compile harness does not
turn its throwing native stubs into runtime evidence.

- [ ] **Step 9: Commit only the verified non-native scope**

After independent review, stage the protocol, adapter, generator, tests,
asmdef, validator compatibility change, and canonical plan explicitly:

```bash
git add \
  clients/unity/PetCompanion/Assets/PetCompanion/AssemblyInfo.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Contracts/ActionPlanValidator.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BackendProtocol.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BackendClient.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BoundedDownloadHandler.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BoundedResponseBuffer.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Runtime/RequestGenerationGate.cs \
  clients/unity/PetCompanion/Assets/PetCompanion/Editor/BuildValidationScene.cs \
  clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs \
  clients/unity/PetCompanion/Assets/Tests/PlayMode/BackendTransportTests.cs \
  clients/unity/PetCompanion/Assets/Tests/PlayMode/PetCompanion.PlayModeTests.asmdef \
  tests/test_unity_project.py \
  docs/superpowers/plans/2026-07-26-risk-validation-vertical-slice.md
git commit -m "feat: connect Unity runtime to behavior director"
```

Do not include `Validation.unity`: it does not exist until the trusted native
Editor work in Step 6 succeeds. Do not commit the ignored `work/dotnet-tests/`
harness. During Task 11 implementation, leave this commit step unexecuted until
the requested independent review is complete.

### Task 12: Harden the Unity CLI adapter and fallback

**Files:**
- Modify: `scripts/unity.sh`
- Modify: `tests/test_unity_script.py`

- [ ] **Step 1: Write failing adapter tests**

```python
# tests/test_unity_script.py
import os
import subprocess
from pathlib import Path


def test_unity_test_command_waits_for_editmode_results(tmp_path: Path) -> None:
    fake_editor = tmp_path / "fake-unity"
    fake_editor.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n")
    fake_editor.chmod(0o755)

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "unity.sh"
    environment = os.environ | {"UNITY_EDITOR_BINARY": str(fake_editor)}
    completed = subprocess.run(
        [script_path, "test", "editmode"],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.splitlines() == [
        "-batchmode",
        "-nographics",
        "-projectPath",
        "clients/unity/PetCompanion",
        "-runTests",
        "-testPlatform",
        "editmode",
        "-testResults",
        "clients/unity/PetCompanion/TestResults/editmode.xml",
        "-logFile",
        "clients/unity/PetCompanion/TestResults/editmode.log",
    ]


def test_unity_script_rejects_unknown_command() -> None:
    result = subprocess.run(
        ["bash", "scripts/unity.sh", "unknown"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 64
    assert "usage:" in result.stderr


def test_unity_script_dry_run_prints_editor_command() -> None:
    result = subprocess.run(
        ["bash", "scripts/unity.sh", "test", "editmode"],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "UNITY_DRY_RUN": "1",
            "UNITY_EDITOR_BINARY": "/fake/Unity",
        },
    )

    assert result.returncode == 0
    assert "-testPlatform editmode" in result.stdout
    assert "-quit" not in result.stdout
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```bash
uv run pytest tests/test_unity_script.py -q
```

Expected: two tests pass and the dry-run test fails because the initial adapter checks for an executable editor before exposing its command.

- [ ] **Step 3: Add dry-run inspection without opening the Unity Editor**

```bash
#!/usr/bin/env bash
set -euo pipefail

project_path="clients/unity/PetCompanion"
results_path="${project_path}/TestResults"
mkdir -p "${results_path}"

usage() {
  printf 'usage: scripts/unity.sh test <editmode|playmode>\n' >&2
  exit 64
}

if [[ "${1:-}" != "test" ]]; then
  usage
fi

platform="${2:-}"
if [[ "${platform}" != "editmode" && "${platform}" != "playmode" ]]; then
  usage
fi

editor_binary="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity}"

if [[ "${UNITY_DRY_RUN:-0}" == "1" ]]; then
  printf '%s\n' \
    "${editor_binary} -batchmode -nographics -projectPath ${project_path} -runTests -testPlatform ${platform} -testResults ${results_path}/${platform}.xml -logFile ${results_path}/${platform}.log"
  exit 0
fi

if [[ ! -x "${editor_binary}" ]]; then
  printf 'Unity editor not found: %s\n' "${editor_binary}" >&2
  exit 69
fi

"${editor_binary}" \
  -batchmode \
  -nographics \
  -projectPath "${project_path}" \
  -runTests \
  -testPlatform "${platform}" \
  -testResults "${results_path}/${platform}.xml" \
  -logFile "${results_path}/${platform}.log"
```

The adapter uses Unity CLI for installation in Task 8 and the stable Unity batch-mode interface for verification. It never opens an interactive Editor before a batch test, which avoids project-lock races while the CLI Pipeline package remains experimental.

- [ ] **Step 4: Run adapter and Python tests**

Run:

```bash
uv run pytest tests/test_unity_script.py -q
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Expected: Python adapter test passes and Unity XML reports contain no failed tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/unity.sh tests/test_unity_script.py
git commit -m "build: isolate Unity CLI and batch test execution"
```

### Task 13: Run the bake-off and write the go/no-go report

**Files:**
- Create: `docs/validation/identity-rubric.md`
- Create: `docs/validation/identity-scores.csv`
- Create: `scripts/score_identity_bakeoff.py`
- Create: `tests/test_identity_score.py`
- Create: `docs/validation/risk-validation-report.md`

- [ ] **Step 1: Define the identity rubric and score format**

```markdown
# Identity Bake-off Rubric

Each reviewer compares the source with front, three-quarter, and side outputs.
Score each item 0, 1, or 2:

- Face and eye identity
- Ear shape and unique ear marks
- Coat pattern anchors
- Body proportions
- Collar and explicit accessories
- Cross-view consistency

Maximum score per run is 12. A run passes at 9 or higher, with no zero on
coat pattern anchors or cross-view consistency.
```

```csv
run_id,reviewer,face_eyes,ears,coat_anchors,body,accessories,cross_view,total,pass
```

- [ ] **Step 2: Write a failing score-script test**

Add to `tests/test_identity_score.py`:

```python
from scripts.score_identity_bakeoff import score_row


def test_score_row_requires_identity_anchors() -> None:
    result = score_row([2, 2, 0, 2, 2, 2])

    assert result == {"total": 10, "pass": False}
```

Run:

```bash
uv run pytest tests/test_identity_score.py -q
```

Expected: FAIL because the score script does not exist.

- [ ] **Step 3: Implement the score script**

```python
# scripts/score_identity_bakeoff.py
import csv
from pathlib import Path


def score_row(scores: list[int]) -> dict[str, int | bool]:
    if len(scores) != 6 or any(score not in {0, 1, 2} for score in scores):
        raise ValueError("six scores in the range 0..2 are required")
    total = sum(scores)
    return {
        "total": total,
        "pass": total >= 9 and scores[2] > 0 and scores[5] > 0,
    }


def main() -> None:
    path = Path("docs/validation/identity-scores.csv")
    rows = list(csv.DictReader(path.open()))
    if not rows:
        raise SystemExit("identity-scores.csv has no review rows")
    passes = sum(row["pass"].lower() == "true" for row in rows)
    ratio = passes / len(rows)
    print(f"passes={passes} rows={len(rows)} ratio={ratio:.3f}")
    raise SystemExit(0 if ratio >= 0.8 else 1)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Generate five runs and complete the report**

Run once to create the synthetic source:

```bash
uv run python scripts/generate_identity_fixture.py
```

Run five times:

```bash
uv run python scripts/run_identity_bakeoff.py
```

Have three reviewers score every run, producing 15 CSV rows. Then run:

```bash
uv run python scripts/score_identity_bakeoff.py
uv run pytest -q
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Write `docs/validation/risk-validation-report.md` with these exact gates:

```markdown
# Risk Validation Report

## Gate 1: Sparse-media identity

- Result: PASS only if at least 80% of review rows pass the identity rubric.
- Evidence: `docs/validation/identity-scores.csv`

## Gate 2: Constrained behavior execution

- Result: PASS only if all contract/compiler tests pass, invalid model output
  reaches `idle_observe`, and no invalid ActionPlan reaches Unity playback.
- Evidence: pytest output and Unity Edit Mode XML.

## Gate 3: Living runtime

- Result: PASS only if the Play Mode suite proves offline fallback and the
  autonomous selector emits a valid action without a server.
- Evidence: Unity Play Mode XML and validation-scene screen recording.

## Decision

- Proceed only when all three gates pass.
- If Gate 1 fails, stop production UI work and run a model/prompt/asset-format bake-off.
- If Gate 2 fails, stop LLM integration and tighten the schema/compiler boundary.
- If Gate 3 fails, stop action-library expansion and correct runtime transitions first.
```

Expected: all three gates have evidence and a PASS or explicit stop decision.

- [ ] **Step 5: Commit**

```bash
git add tests/test_identity_score.py scripts/score_identity_bakeoff.py docs/validation tests/fixtures/identity/synthetic-cat-source.png
git commit -m "test: record vertical-slice risk validation"
```

### Task 14: Verify the complete vertical slice

**Files:**
- Modify only files required to fix failures found by the commands below.

- [ ] **Step 1: Run Python verification**

Run:

```bash
uv run ruff check src tests scripts
uv run pytest --cov=pet_companion --cov-report=term-missing
uv run python - <<'PY'
from pathlib import Path

from pet_companion.contracts import load_contract_schema

for schema_path in Path("contracts").glob("*.schema.json"):
    schema = load_contract_schema(schema_path.name)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
PY
```

Expected: no lint errors, all tests pass, and no untested branch in contract validation, compiler fallback, simulation-memory exclusion, or identity sheet splitting.

- [ ] **Step 2: Verify the installed wheel contract boundary**

Run:

```bash
wheel_tmp="$(mktemp -d)"
uv build --wheel --out-dir "$wheel_tmp/dist"
uv run python -m zipfile -l "$wheel_tmp"/dist/*.whl
uv venv "$wheel_tmp/venv"
uv pip install --python "$wheel_tmp/venv/bin/python" jsonschema google-genai
uv pip install --python "$wheel_tmp/venv/bin/python" --no-deps "$wheel_tmp"/dist/*.whl
mkdir "$wheel_tmp/run"
(
  cd "$wheel_tmp/run"
  "$wheel_tmp/venv/bin/python" - <<'PY'
from pathlib import Path

from jsonschema import ValidationError

import pet_companion.behavior.director as director_module
from pet_companion.behavior.director import GeminiIntentModel
from pet_companion.contracts import (
    load_contract_schema,
    load_fixture,
    validate_action_plan,
    validate_behavior_intent,
)

module_path = Path(director_module.__file__).resolve()
assert "site-packages" in module_path.parts
schema = load_contract_schema("behavior-intent.schema.json")
assert schema["type"] == "object"
model = GeminiIntentModel("wheel-smoke-key", "wheel-smoke-model")
assert model._schema["$id"].endswith("/behavior-intent.schema.json")
validate_behavior_intent(load_fixture("behavior-intent.valid.json"))
validate_action_plan(load_fixture("action-plan.valid.json"))
try:
    validate_action_plan(load_fixture("action-plan.invalid.json"))
except ValidationError:
    pass
else:
    raise AssertionError("invalid action fixture was accepted")

for value in (float("nan"), float("inf"), float("-inf")):
    plan = load_fixture("action-plan.valid.json")
    plan["steps"][1]["speed"] = value
    try:
        validate_action_plan(plan)
    except ValidationError:
        pass
    else:
        raise AssertionError(f"non-finite action speed was accepted: {value!r}")
PY
)
```

Expected: the wheel contains both schemas and all fixtures under
`pet_companion/_contracts`; from outside the repository, the isolated
installation validates both valid fixtures and rejects the invalid action plan,
NaN, positive infinity, and negative infinity. The director module resolves
from the installed wheel, and `GeminiIntentModel` constructs from the packaged
behavior schema without invoking the provider.

- [ ] **Step 3: Run Unity verification**

Run:

```bash
./scripts/unity.sh test editmode
./scripts/unity.sh test playmode
```

Expected: both commands exit 0 and both XML reports contain zero failed tests.

- [ ] **Step 4: Run API smoke verification**

Run:

```bash
uv run uvicorn pet_companion.api:app --port 8080
```

In another terminal:

```bash
curl -sS http://127.0.0.1:8080/health
curl -sS -X POST http://127.0.0.1:8080/v1/direct \
  -H 'Content-Type: application/json' \
  -d '{"user_input":"去窝里休息","available_props":["favorite_bed"],"memories":[]}'
```

Expected: health returns `{"status":"ok"}` and direct returns an ActionPlan with `fallback_action` equal to `idle_observe`. Stop the API with `Ctrl-C`.

- [ ] **Step 5: Confirm go/no-go evidence**

Run:

```bash
uv run python scripts/score_identity_bakeoff.py
git diff --check
git status --short
```

Expected: score script exits 0, `git diff --check` prints nothing, and status contains only intentional validation artifacts.

- [ ] **Step 6: Commit final verification fixes**

```bash
git add .
git commit -m "chore: complete risk-validation vertical slice"
```

Do not create an empty commit. If verification required no changes, record the passing command output in the task handoff instead.

## Plan self-review

- Spec coverage for the first three-week gate:
  - sparse-media identity generation: Tasks 7 and 13;
  - BehaviorIntent and ActionPlan boundaries: Tasks 2, 3, 5, 6, and 8;
  - simulation-memory isolation: Task 4;
  - no-video standard behavior and server failure fallback: Tasks 3, 9, 10, and 11;
  - autonomous no-interaction behavior: Task 9;
  - Unity CLI isolation and test fallback: Task 12;
  - quantitative exit gates: Tasks 13 and 14.
- The production identity pipeline, persistent memory, full action library, Web client, accounts, privacy workflows, and release operations are intentionally assigned to the named successor plans.
- Contract names and fields are consistent between JSON fixtures, Python compiler output, API envelopes, and Unity DTOs.
