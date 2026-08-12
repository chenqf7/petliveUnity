# P0 Local Evidence Session Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the completed local Codex implementation and existing Unity test passes into one fresh, machine-verifiable P0 engineering evidence session, then hand real identity outputs to three human reviewers without fabricating scores or a product GO decision.

**Architecture:** Reuse the strict per-run identity manifests, extract artifact-only verification into a public module, and add an outside-repository session runner. The runner executes a fixed clean Git commit, records command arrays and redacted summaries, stores all retained artifacts beneath one mode-0700 session directory, hashes every retained file, and writes one strict atomic manifest. A separate verifier distrusts the manifest and rechecks paths, hashes, behavior counts, five identity runs and Unity XML. Blind-review utilities prepare and later normalize human-entered scores, but cannot attest reviewer provenance.

**Tech Stack:** Python 3.12, argparse, dataclasses, pathlib, subprocess without shell, jsonschema, Pillow, NUnit XML parsing, Git, uv, Codex CLI/App Server, Unity 6000.3.20f1, pytest, Ruff.

---

## Preconditions and non-automatable boundaries

- Complete `docs/superpowers/plans/2026-08-01-local-codex-model-runtime.md` first and begin this plan from a clean commit.
- The same OS user must already be logged in through `codex login`.
- Unit tests must use fakes. Only Task 10 is allowed to invoke the installed Codex CLI, consume image-generation service, or launch Unity.
- Engineering completion is not Gate 1 PASS. Gate 1 still requires the same three real people to independently score all five runs, exactly 15 canonical rows and at least 12 passing rows.
- The CLI cannot prove a reviewer is a real person or that reviews were independent/blind. The owner records that confirmation outside the CLI.
- Product Gate GO additionally requires an owner-authorized real-cat source, owner review, the same cat's private bundle loaded in Unity, a visible angle/action/source overlay and a retained scene recording. Do not replace those with the synthetic source, a procedural placeholder or automated scoring.
- Do not commit generated cat images, human score files, Unity XML or evidence manifests. They stay under the access-controlled external evidence root.

## Final file map

```text
contracts/
├── p0-evidence.schema.json
├── gate1-review-evidence.schema.json
└── product-proof-evidence.schema.json

src/pet_companion/identity/
└── artifact_evidence.py

src/pet_companion/validation/
├── __init__.py
├── p0_evidence.py
├── gate1_review.py
└── product_proof.py

scripts/
├── precheck_identity_bakeoff.py
├── build_identity_review_packet.py
├── finalize_identity_reviews.py
├── verify_wheel_install.py
├── run_p0_evidence.py
├── verify_p0_evidence.py
├── run_gate1_review.py
├── verify_gate1_review.py
├── build_product_proof.py
└── verify_product_proof.py

tests/
├── test_identity_artifact_precheck.py
├── test_identity_review_packet.py
├── test_p0_evidence.py
├── test_p0_evidence_cli.py
├── test_gate1_review.py
└── test_product_proof.py
```

### Task 1: Extract one artifact-only identity verifier

**Files:**
- Create: `src/pet_companion/identity/artifact_evidence.py`
- Create: `scripts/precheck_identity_bakeoff.py`
- Modify: `scripts/verify_identity_bakeoff.py`
- Create: `tests/test_identity_artifact_precheck.py`
- Modify: `tests/test_verify_identity_bakeoff.py`

- [ ] **Step 1: Write failing public-API and CLI tests**

Build five valid temporary run directories with the existing helpers and require:

```python
evidence = verify_identity_artifacts(source_path, artifacts_path)
assert evidence.run_ids == tuple(sorted(run_ids))
assert evidence.source_sha256 == expected_source_sha256
assert evidence.view_count == 15
```

The precheck CLI prints the verified digest with this exact statement:

```python
print(
    "artifact_evidence=passed runs=5 views=15 "
    f"source_sha256={evidence.source_sha256} gate1=not_evaluated"
)
```

Test all existing strict failures through the new public API: wrong run count, missing/extra manifest fields, wrong view order, unsafe PNG, wrong dimensions/hash/source hash, inconsistent sources and symlinked source/view. Assert the precheck never accepts a score CSV argument and never prints `gate1=passed`.

- [ ] **Step 2: Verify RED**

```bash
uv run pytest tests/test_identity_artifact_precheck.py tests/test_verify_identity_bakeoff.py -q
```

Expected: FAIL because the public artifact verifier and precheck CLI do not exist.

- [ ] **Step 3: Move shared verification without weakening final scoring**

Define frozen `ArtifactEvidence(run_ids: tuple[str, ...], source_sha256: str, view_count: int)` and the exact public signature `verify_identity_artifacts(source_path: Path, artifacts_path: Path, *, expected_runs: int = 5) -> ArtifactEvidence`.

Move `_read_png_size`, manifest/view validation and source binding from `verify_identity_bakeoff.py` into this module. Add `lstat`/resolved-parent checks so neither the source, run directory, manifest nor view can be a symlink. Preserve the exact single-run manifest field set and the 16,777,216-pixel limit.

Refactor final `verify()` to call `verify_identity_artifacts` first, then `read_score_evidence`, compare run IDs and retain the current 12/15 threshold and exit-code meanings. No scoring rule changes.

- [ ] **Step 4: Implement precheck CLI and verify GREEN**

The CLI accepts only `--source` and `--artifacts`; it returns 0 for complete machine artifacts and 2 for malformed/incomplete artifacts.

```bash
uv run pytest tests/test_identity_artifact_precheck.py tests/test_verify_identity_bakeoff.py tests/test_identity_score.py -q
uv run ruff check src/pet_companion/identity/artifact_evidence.py scripts/precheck_identity_bakeoff.py scripts/verify_identity_bakeoff.py tests/test_identity_artifact_precheck.py tests/test_verify_identity_bakeoff.py
git diff --check
git add src/pet_companion/identity/artifact_evidence.py scripts/precheck_identity_bakeoff.py scripts/verify_identity_bakeoff.py tests/test_identity_artifact_precheck.py tests/test_verify_identity_bakeoff.py
git commit -m "feat: add identity artifact precheck"
```

Expected: artifact-only evidence passes independently; final Gate verifier still fails without complete human scores.

### Task 2: Produce blind review packets and canonicalize only human-entered scores

**Files:**
- Create: `scripts/build_identity_review_packet.py`
- Create: `scripts/finalize_identity_reviews.py`
- Create: `tests/test_identity_review_packet.py`
- Modify: `docs/validation/identity-rubric.md`

- [ ] **Step 1: Write failing packet tests**

Require `build_review_packet(source_path, artifacts_path, output_dir, seed)` to:

- run `verify_identity_artifacts` before writing;
- refuse an existing output directory;
- deterministically shuffle five run IDs using the supplied seed and label them `A` through `E`;
- create five PNG contact sheets named `candidate-A.png` through `candidate-E.png`;
- show source, front, three-quarter and side at a common bounded size with only the blind candidate label;
- write a mode-0600 `blind-map.json` mapping each label to a real run ID;
- write three identical blank templates `reviewer-1.csv`, `reviewer-2.csv`, `reviewer-3.csv` with fields `blind_id,face_eyes,ears,coat_anchors,body,accessories,cross_view`;
- avoid run IDs in contact-sheet filenames and rendered labels;
- publish the packet with one staging-directory rename.

Require `finalize_reviews(packet_dir, reviews, output_path)` to:

- accept exactly three distinct externally supplied reviewer IDs and three completed templates;
- require each reviewer to score A–E exactly once with six integers in 0–2;
- refuse a duplicate reviewer identifier, duplicate blind ID, missing candidate or extra row;
- map blind IDs through `blind-map.json`;
- recompute `total` and `pass` using `score_row`;
- write the canonical ten-column score CSV atomically with exactly 15 rows;
- call `read_score_evidence` on the written byte snapshot before publishing;
- never invent a reviewer ID or any score.

- [ ] **Step 2: Verify RED**

```bash
uv run pytest tests/test_identity_review_packet.py -q
```

Expected: FAIL because packet utilities are absent.

- [ ] **Step 3: Implement packet construction and score normalization**

Both scripts expose pure functions plus argparse wrappers. `build_identity_review_packet.py` accepts `--source`, `--artifacts`, `--output` and an optional `--seed`; unit tests pass a fixed seed, while the live runner omits it and uses `secrets.token_hex(32)` without recording that seed. `finalize_identity_reviews.py` accepts exactly three repeated arguments in `REVIEWER_ID=CSV_PATH` form plus `--packet` and `--output`.

The finalizer is a format/provenance guard only. Its success text must include:

```text
scores=normalized rows=15 reviewers=3 runs=5 human_review_provenance=unverified
```

Update the rubric with the blind packet procedure and explicitly say each reviewer completes their own file without seeing the map or other files.

- [ ] **Step 4: Verify GREEN and commit**

```bash
uv run pytest tests/test_identity_review_packet.py tests/test_identity_score.py -q
uv run ruff check scripts/build_identity_review_packet.py scripts/finalize_identity_reviews.py tests/test_identity_review_packet.py
git diff --check
git add scripts/build_identity_review_packet.py scripts/finalize_identity_reviews.py tests/test_identity_review_packet.py docs/validation/identity-rubric.md
git commit -m "feat: prepare blind identity review packets"
```

Expected: packets reveal no run ID to reviewers; only their entered scores become canonical rows.

### Task 3: Define a strict P0 evidence manifest and safe session primitives

**Files:**
- Create: `contracts/p0-evidence.schema.json`
- Create: `contracts/gate1-review-evidence.schema.json`
- Create: `contracts/product-proof-evidence.schema.json`
- Create: `src/pet_companion/validation/__init__.py`
- Create: `src/pet_companion/validation/p0_evidence.py`
- Create: `tests/test_p0_evidence.py`

- [ ] **Step 1: Write failing contract, path and atomic-write tests**

Require all three new evidence schemas to be loadable through `load_contract_schema` from both source and packaged resources. Implement the Gate 1 and product-proof schema field contracts specified in Tasks 7 and 8 in this same schema commit, so every later wheel smoke has five total packaged schemas. The P0 top level has exactly:

```text
schema_version
session_id
phase_status
started_at_utc
ended_at_utc
repository
codex
unity
commands
behavior
identity
artifacts
caveats
```

Use `additionalProperties: false` at every object boundary. Permit phase values `running`, `failed`, and `engineering_complete_waiting_for_human`; the final verifier accepts only the last value. Require RFC 3339 UTC timestamps, lowercase SHA-256, non-negative byte counts, relative POSIX artifact paths and command arguments as arrays of strings.

Define the nested contract exactly:

- `repository`: required `commit` (40–64 lowercase hex) and `dirty` (must be false).
- `codex`: null before its probe, otherwise exactly `cli_version`, `app_server_version`, `authenticated`, `image_generation`, `imagegen_skill_ready`, `max_concurrent_turns`, `concurrency_smoke_passed`, `security_canary_passed`.
- `unity`: null before verification, otherwise exactly `version`, `revision`, `editmode_artifact`, `playmode_artifact`.
- `behavior`: null before the bake-off, otherwise exactly `requested_runs`, `completed_runs`, `degraded_runs`, `results_artifact`; the first two are 20 and degraded is 0–2 for a successful phase.
- `identity`: null before generation, otherwise exactly `run_ids`, `source_artifact`, `runs_root`, `artifact_precheck_exit_code`, `human_review_status`, `final_verifier_exit_code`; successful engineering evidence requires five unique IDs, precheck 0, status `pending`, final verifier null.
- `artifact`: exactly `path`, `kind`, `bytes`, `sha256`; `kind` is one of `schema`, `wheel_summary`, `compatibility_summary`, `compatibility_image`, `behavior_summary`, `identity_source`, `identity_view`, `identity_manifest`, `identity_precheck`, `review_contact_sheet`, `review_map`, `review_template`, `unity_xml`, `redacted_failure_tail`.
- `command`: exactly `name`, `argv`, `started_at_utc`, `ended_at_utc`, `exit_code`, `status`, `summary`; status is `passed`, `failed` or `timed_out`.

`command.summary` is a discriminated `oneOf` with no arbitrary map:

| `kind` | Exact remaining fields |
| --- | --- |
| `dependency_sync` | `passed` |
| `pytest` | `passed`, `tests` |
| `ruff` | `passed`, `mode` (`check` or `format`) |
| `wheel` | `passed`, `contracts` (must be 5) |
| `codex_compatibility` | `passed`, `cli_version`, `app_server_version`, `max_concurrent_turns`, `authenticated`, `image_generation`, `imagegen_skill_ready`, `concurrency_smoke_passed`, `security_canary_passed` |
| `behavior_bakeoff` | `requested_runs`, `completed_runs`, `degraded_runs`, `max_latency_ms` |
| `identity_fixture` | `bytes`, `sha256` |
| `identity_bakeoff` | `runs`, `views` |
| `identity_precheck` | `runs`, `views`, `source_sha256`, `gate1` (must be `not_evaluated`) |
| `unity` | `mode`, `total`, `passed`, `failed`, `skipped`, `inconclusive` |
| `review_packet` | `candidates`, `templates` |
| `failure` | `category` from `nonzero_exit`, `timeout`, `dirty_repository`, `changed_head`, `unsafe_output`, `invalid_summary` |

The command `name` enum is `sync`, `pytest`, `ruff_check`, `ruff_format`, `wheel`, `codex_compatibility`, `behavior_bakeoff`, `identity_fixture`, `identity_bakeoff`, `identity_precheck`, `unity_editmode`, `unity_playmode`, `review_packet`. Semantic validation requires each successful name exactly once and in the runner order.

Use a top-level schema `oneOf` by phase:

- `running`: `ended_at_utc` is null; codex/unity/behavior/identity may be null; commands/artifacts may be prefixes.
- `failed`: `ended_at_utc` is a UTC string; partial component values are allowed; at least one command is failed/timed_out or caveats is non-empty.
- `engineering_complete_waiting_for_human`: `ended_at_utc` and every component are non-null, every required command passed, behavior/identity exact counts hold, and caveats remains an array of explicit residual risks.

Path tests must reject an evidence root:

- equal to or nested below the current Git worktree;
- equal to the worktree parent when that parent is a Git worktree;
- that is a symlink or has a symlinked existing ancestor below the selected root;
- whose session directory already exists.

Test a mode-0700 fresh session, mode-0600 manifest, temporary-file `flush`/`fsync`, `os.replace`, parent-directory `fsync`, and survival of the previous valid manifest when serialization fails.

- [ ] **Step 2: Verify RED**

```bash
uv run pytest tests/test_p0_evidence.py -q
```

Expected: FAIL because the schema and primitives do not exist.

- [ ] **Step 3: Implement the evidence values**

Define:

```python
@dataclass(frozen=True)
class ArtifactRecord:
    path: str
    kind: ArtifactKind
    bytes: int
    sha256: str


@dataclass(frozen=True)
class CommandRecord:
    name: CommandName
    argv: tuple[str, ...]
    started_at_utc: str
    ended_at_utc: str
    exit_code: int
    status: CommandStatus
    summary: CommandSummary


class EvidenceError(ValueError):
    pass
```

Define `ArtifactKind`, `CommandName` and `CommandStatus` as `Literal` aliases for the exact schema enums above. Define `CommandSummary` as a union of frozen dataclasses matching the twelve summary rows; do not use a free-form dictionary in production code.

Public signatures are `create_session(evidence_root: Path, repository_root: Path) -> Path`, `record_artifact(session_dir: Path, path: Path, kind: ArtifactKind) -> ArtifactRecord`, `write_manifest_atomic(session_dir: Path, manifest: dict[str, object]) -> Path`, and `validate_manifest(manifest: dict[str, object]) -> None`.

Session IDs use UTC microseconds plus a UUID suffix. Resolve and compare paths before creating anything. Artifact recording uses `os.open` with `O_NOFOLLOW`, verifies via `fstat` that the file is regular and below the resolved session, reads one byte snapshot, then rechecks device/inode/size before deriving both recorded size and hash from that snapshot.

- [ ] **Step 4: Verify GREEN, wheel resources and commit**

```bash
uv run pytest tests/test_p0_evidence.py tests/test_contracts.py -q
uv run ruff check src/pet_companion/validation tests/test_p0_evidence.py
git diff --check
git add contracts/p0-evidence.schema.json contracts/gate1-review-evidence.schema.json contracts/product-proof-evidence.schema.json src/pet_companion/validation tests/test_p0_evidence.py
git commit -m "feat: define strict P0 evidence manifest"
```

Expected: schema rejects unknown fields and unsafe paths; manifest publication is atomic.

### Task 4: Record commands, verify wheel installation and parse native Unity XML

**Files:**
- Modify: `src/pet_companion/validation/p0_evidence.py`
- Create: `scripts/verify_wheel_install.py`
- Modify: `tests/test_p0_evidence.py`
- Create: `tests/test_p0_evidence_cli.py`

- [ ] **Step 1: Write failing command-recorder tests**

Require `run_recorded_command` to use `asyncio.create_subprocess_exec` with an argv list and `shell=False`. It records UTC bounds, exact argv and exit code. stdout and stderr use independent `asyncio.subprocess.PIPE` readers that start draining concurrently as soon as the child starts. Each reader retains at most `MAX_COMMAND_OUTPUT_BYTES`, records overflow deterministically, and continues draining to EOF after overflow so a child writing heavily to both streams cannot deadlock. Child completion and both drains share one deadline; if a descendant inherits a pipe writer past that deadline, bounded cleanup closes the local pipe transports and cancels/awaits the readers without losing cancellation semantics. No raw command output or spool file is ever written to disk. A supplied parser receives bounded bytes only when neither stream overflowed and returns whitelisted scalar fields; an optional synthetic failure-category file may be retained. Manifest summaries and retained failures never contain arbitrary raw logs, account details, prompts, Base64, source bytes or unredacted user/repository paths.

Test:

- nonzero exit is recorded before raising;
- timeout terminates only the exact child and is recorded as failure;
- repository HEAD and dirty state are checked before and after every command;
- a changed HEAD or new tracked/untracked non-ignored file fails the session;
- ignored Unity cache files do not count as dirty;
- environment overrides are explicit and do not replace the full process environment.

- [ ] **Step 2: Write failing wheel and Unity parsers**

`verify_wheel_install.py` accepts `--repository` and `--output-dir`, runs these argv phases without shell, and writes a JSON summary:

```text
uv build --wheel --out-dir OUTPUT/dist
uv venv OUTPUT/venv
uv pip install --python OUTPUT/venv/bin/python --offline OUTPUT/dist/pet_companion-0.1.0-py3-none-any.whl
OUTPUT/venv/bin/python -c PROBE
```

Define `PROBE` as this fixed string and pass it as one argv element:

```python
PROBE = (
    "from pet_companion.contracts import load_contract_schema; "
    "from pet_companion.settings import Settings; "
    "names=('behavior-intent.schema.json','action-plan.schema.json',"
    "'p0-evidence.schema.json','gate1-review-evidence.schema.json',"
    "'product-proof-evidence.schema.json'); "
    "assert all(load_contract_schema(name)['type']=='object' for name in names); "
    "assert Settings(_env_file=None).codex_command=='codex'; "
    "print('wheel_smoke=passed')"
)
```

Add `verify_unity_xml(path, required_tests)` using `xml.etree.ElementTree`. Require NUnit root `result="Passed"`, `total > 0`, `passed == total`, and zero failed, skipped and inconclusive. Match required test names by exact final method component and require each matched test case to be Passed exactly once.

Use these required Edit Mode sentinels:

```python
EDITMODE_SENTINELS = (
    "AcceptsSharedValidFixture",
    "RejectsSharedInvalidFixture",
    "RejectsUnknownAction",
    "RejectsNonFiniteNumbersAtTransportBoundary",
    "RejectsDuplicateProperties",
)
```

Use these required Play Mode sentinels:

```python
PLAYMODE_SENTINELS = (
    "ValidChunkedUtf8ResponsePlaysPlan",
    "InvalidAndMalformedResponsesUseOfflineFallback",
    "OversizedDeclaredAndChunkedResponsesUseOfflineFallback",
    "DisconnectAndTimeoutUseOfflineFallback",
    "RedirectDoesNotReachTrapEndpoint",
    "OverlappingRequestsUseLatestResponseAndFinishesFirstCoroutine",
    "InvalidPlanFallsBackToIdle",
    "AutonomousLoopEmitsAValidActionWithoutServer",
    "AutonomousLoopRoutesSelectionThroughRuntime",
    "MissingServerReplacesActiveActionWithOfflineIdle",
)
```

Tests must reject stale/missing XML, duplicate sentinel cases, zero tests, nonzero skipped/inconclusive, malformed numbers, a Passed root containing a failed child and symlinked XML.
Add launcher tests proving Unity is invoked with `-logFile -`, stdout/stderr remain bounded in memory, and no `.log` file is created anywhere in the session. Any `.log`, stale/tampered result binding, malformed XML, or partial XML from a failed/cancelled run makes the session untrusted; the runner must not unlink through a moved directory. Verified success XML remains retained.

- [ ] **Step 3: Verify RED**

```bash
uv run pytest tests/test_p0_evidence.py tests/test_p0_evidence_cli.py -q
```

Expected: command, wheel and XML cases fail.

- [ ] **Step 4: Implement recording and parsers**

Pass `-logFile -` so Unity sends its log to the same bounded in-memory pipes and cannot fall back to its user-default log. Never create, delete, or sanitize a Unity `.log` inside the evidence tree. Treat any discovered `.log`, invalid/tampered XML, or unsafe output binding as an untrusted-abort condition. Retain only verified XML, controlled JSON/text outputs, command records, parsed counts and an optional synthetic redacted failure category. Redact repository and user-home prefixes in stored summaries.

- [ ] **Step 5: Verify GREEN and commit**

```bash
uv run pytest tests/test_p0_evidence.py tests/test_p0_evidence_cli.py -q
uv run ruff check src/pet_companion/validation scripts/verify_wheel_install.py tests/test_p0_evidence.py tests/test_p0_evidence_cli.py
git diff --check
git add src/pet_companion/validation/p0_evidence.py scripts/verify_wheel_install.py tests/test_p0_evidence.py tests/test_p0_evidence_cli.py
git commit -m "feat: verify P0 command and Unity evidence"
```

Expected: command evidence binds one clean commit; Unity XML cannot pass through root-only or stale summaries.

### Task 5: Orchestrate one all-or-nothing external evidence session

**Files:**
- Create: `scripts/run_p0_evidence.py`
- Modify: `tests/test_p0_evidence_cli.py`

- [ ] **Step 1: Write failing runner tests with injected command execution**

The CLI accepts:

```text
--evidence-root PATH    required
--repository PATH       default current directory
--unity-editor PATH     default the path used by scripts/unity.sh
--session-pointer PATH  deprecated and rejected with exit 2 before session creation
```

Inject the command runner in tests. Require this fixed order:

1. repository clean/HEAD snapshot;
2. `uv sync --locked`;
3. `uv run pytest -q`;
4. `uv run ruff check .`;
5. `uv run ruff format --check .`;
6. `uv run python scripts/verify_wheel_install.py`;
7. `uv run python scripts/check_codex_compatibility.py`;
8. `uv run python scripts/run_director_bakeoff.py`;
9. `uv run python scripts/generate_identity_fixture.py`;
10. `uv run python scripts/run_identity_bakeoff.py`;
11. `uv run python scripts/precheck_identity_bakeoff.py`;
12. `scripts/unity.sh test editmode`;
13. `scripts/unity.sh test playmode`;
14. `uv run python scripts/build_identity_review_packet.py`;
15. final repository clean/HEAD check and manifest publication.

Command timeouts are assigned centrally by command name: 300 seconds for ordinary
commands, 900 seconds for each Unity test command, and 1,800 seconds for the serial
five-run `identity_bakeoff` aggregate. The aggregate budget covers five unchanged
300-second per-image deadlines plus bounded runtime startup and atomic publication
overhead; it does not alter the per-image timeout or run count.

Use only session-internal output arguments. Expected locations are:

```text
SESSION/
├── manifest.json
├── contracts/
│   ├── action-plan.schema.json
│   ├── behavior-intent.schema.json
│   ├── p0-evidence.schema.json
│   ├── gate1-review-evidence.schema.json
│   └── product-proof-evidence.schema.json
├── commands/
├── python/wheel/summary.json
├── codex/
│   ├── compatibility.json
│   └── concurrency-smoke.png
├── behavior/bakeoff.json
├── identity/
│   ├── source.png
│   ├── runs/
│   ├── precheck.txt
│   └── review-packet/
└── unity/
    ├── editmode.xml
    └── playmode.xml
```

Before commands, copy the five canonical schemas from the clean commit into `SESSION/contracts` using byte reads plus exclusive writes and record them. Define `repo = repository_root` and `session = session_dir`; every subprocess uses `cwd=repo` and these exact argv values:

```python
commands = (
    ["uv", "sync", "--locked"],
    ["uv", "run", "pytest", "-q"],
    ["uv", "run", "ruff", "check", "."],
    ["uv", "run", "ruff", "format", "--check", "."],
    [
        "uv",
        "run",
        "python",
        "scripts/verify_wheel_install.py",
        "--repository",
        str(repo),
        "--output-dir",
        str(session / "python/wheel"),
    ],
    [
        "uv",
        "run",
        "python",
        "scripts/check_codex_compatibility.py",
        "--output",
        str(session / "codex/compatibility.json"),
        "--image-output",
        str(session / "codex/concurrency-smoke.png"),
    ],
    [
        "uv",
        "run",
        "python",
        "scripts/run_director_bakeoff.py",
        "--output",
        str(session / "behavior/bakeoff.json"),
    ],
    [
        "uv",
        "run",
        "python",
        "scripts/generate_identity_fixture.py",
        "--output",
        str(session / "identity/source.png"),
    ],
    [
        "uv",
        "run",
        "python",
        "scripts/run_identity_bakeoff.py",
        "--source",
        str(session / "identity/source.png"),
        "--artifacts",
        str(session / "identity/runs"),
    ],
    [
        "uv",
        "run",
        "python",
        "scripts/precheck_identity_bakeoff.py",
        "--source",
        str(session / "identity/source.png"),
        "--artifacts",
        str(session / "identity/runs"),
    ],
    ["scripts/unity.sh", "test", "editmode"],
    ["scripts/unity.sh", "test", "playmode"],
    [
        "uv",
        "run",
        "python",
        "scripts/build_identity_review_packet.py",
        "--source",
        str(session / "identity/source.png"),
        "--artifacts",
        str(session / "identity/runs"),
        "--output",
        str(session / "identity/review-packet"),
    ],
)
```

For both Unity commands, merge only these overrides into the inherited environment:

```python
{
    "UNITY_REPOSITORY_ROOT": str(repo),
    "UNITY_TEST_RESULTS_DIR": str(session / "unity"),
    "UNITY_EDITOR_BINARY": str(unity_editor),
}
```

The precheck command's captured controlled stdout becomes `identity/precheck.txt`. `verify_wheel_install.py` deletes its temporary venv and built wheel in `finally`, leaving only `python/wheel/summary.json`. `commands/` is empty on success and may contain only registered `redacted_failure_tail` files on failure.

Tests must assert the three terminal states:

- exit 0: a strict success manifest is atomically published;
- exit 1: an ordinary command/validation failure whose privacy closure succeeds publishes a strict `phase_status="failed"` manifest;
- exit 2: unsafe path/binding, unknown directory, concurrent tamper, privacy-closure failure, post-seal tamper, or missing platform atomic exchange reports `untrusted_aborted` and makes no success or ordinary-failure claim. Every runner-created publication target starts and remains under one neutral `.staging-*` name. No pre-swap or post-swap rename is attempted: a pre-swap failure leaves that exact entry untouched, while a post-swap failure may leave the old source tree under the same neutral name. The hidden name is never a trust claim; only the public session plus its verified manifest is trusted. Once a session exists, its absolute path is printed and flushed to stdout for diagnosis.

Integrity failures use typed untrusted exceptions end to end; they are never inferred from error-message substrings. Only explicitly classified ordinary command failures and trusted validation failures may enter privacy closure and exit 1. Unexpected exceptions default to exit 2.

Across these states, assert that the runner:

- stops later commands;
- keeps the session directory; exit 1 writes `phase_status="failed"` with a caveat, while exit 2 leaves no trusted terminal manifest;
- never publishes a success manifest;
- never deletes or overwrites an older session;
- never reuses output from another session;
- never starts model/Unity work after an automatic prerequisite failed.
- creates neither Unity `.log` files nor command raw spools; bounded PIPE readers cover below, exactly-at, and above-limit output, huge concurrent stdout/stderr, nonzero exit, timeout, cancellation, and parser failure without deadlock;
- rejects any unregistered regular file under the session, with `manifest.json` as the sole self-hash exception.
- after a successful manifest write, changes retained regular files to mode 0400 and directories to 0500; trusted failed sessions stay mode 0700 for diagnosis;
- treats the source as read-only: an fd-anchored inventory must exactly equal the safe allowlist of canonical schemas, already verified artifacts and an optional syntactically restricted redacted failure tail, including exact directories, regular-file/single-link requirements, hashes and content. Every source file is bound by device, inode, mode, size, link count, modification time and change time. Each copy checks that binding and `nlink == 1` before and after reading; the complete binding table is revalidated during final snapshotting and immediately before exchange. Any extra hardlink, unknown entry or changed binding exits 2 with the original mode-0700 session untouched and no trusted manifest or public claim;
- creates the publication target once under its final neutral `.staging-*` name from authenticated bytes only, records every runner-created directory/file binding, and rechecks the complete binding table before writes and exchange. Neither pre-swap nor post-swap handling renames or mutates the staging entry. A pre-swap exit 2 leaves the exact target entry as created; after a successful exchange the same hidden name contains the pre-closed old source snapshot, but the name itself does not authenticate it. No second or rollback swap occurs. From the instant exchange returns, the old tree receives no byte, ownership, link, mode, or namespace mutation.

`--session-pointer` is retained only as an explicit breaking-change guard: supplying it exits 2 before the evidence root or a session is created and never mutates the requested path. Arbitrary pointer namespaces cannot be made safe under this threat model. Normal runs print `session_path=<absolute-path>` to stdout as soon as the fresh session is anchored and also return that path on exit 0/1.

The platform publication primitive is mandatory: macOS uses `renameatx_np(..., RENAME_SWAP)` and Linux uses `renameat2(..., RENAME_EXCHANGE)`. If the primitive is missing or fails before exchange, exit 2 without a trusted manifest and leave any created `.staging-*` entry at its original name and binding. Neutral staging entries also remain after successful exchange, including post-swap untrusted aborts; operators must inspect and archive or remove them under an explicit retention policy. Final P0 acceptance still requires one real macOS Unity evidence run rather than only injected/fake-runner coverage.

- [ ] **Step 2: Verify RED**

```bash
uv run pytest tests/test_p0_evidence_cli.py -q
```

Expected: orchestration cases fail because the runner does not exist.

- [ ] **Step 3: Implement exact result parsing**

Parse and store only:

- Git commit and clean boolean;
- Codex CLI version, configured global concurrency (1 or 2), app-server readiness/auth/image/skill booleans, concurrent behavior/image separation result and canary result;
- Unity version `6000.3.20f1` and revision from `ProjectVersion.txt`/the verified editor;
- command argv, UTC bounds, exit code and whitelisted summary;
- behavior requested/completed/degraded counts, per-run latency and plan digest;
- five unique identity run IDs and artifact-precheck exit;
- relative path, byte count and SHA-256 for canonical schemas, wheel summary, compatibility JSON, concurrency-smoke PNG, behavior JSON, source PNG, 15 view PNGs, 5 identity manifests, precheck output, review packet contact sheets/map/templates and both Unity XML files.

Do not record prompts, source/Base64 payloads, tokens, account details, complete app-server items or Unity raw logs. The synthetic source is allowed only inside the access-controlled session and is never committed.

On success, build the actual values from retained outputs and assert all of these before atomic publication:

```python
assert manifest["schema_version"] == "1.0"
assert manifest["phase_status"] == "engineering_complete_waiting_for_human"
assert manifest["behavior"]["requested_runs"] == 20
assert manifest["behavior"]["completed_runs"] == 20
assert 0 <= manifest["behavior"]["degraded_runs"] <= 2
assert len(set(manifest["identity"]["run_ids"])) == 5
assert manifest["identity"]["artifact_precheck_exit_code"] == 0
assert manifest["identity"]["human_review_status"] == "pending"
assert manifest["identity"]["final_verifier_exit_code"] is None
```

The manifest itself is deliberately not listed inside its `artifacts` array, which avoids a recursive self-hash. The actual manifest also contains every strict field from Task 3; no run ID or result count is prefilled. After validating that final byte snapshot, seal the successful engineering tree read-only; all later human evidence goes to Task 7's separate sidecar.

- [ ] **Step 4: Verify GREEN and commit**

```bash
uv run pytest tests/test_p0_evidence_cli.py tests/test_p0_evidence.py -q
uv run ruff check scripts/run_p0_evidence.py tests/test_p0_evidence_cli.py
git diff --check
git add scripts/run_p0_evidence.py tests/test_p0_evidence_cli.py
git commit -m "feat: orchestrate P0 evidence sessions"
```

Expected: fake runs prove order, stop-on-failure and fresh-session isolation without invoking Codex or Unity.

### Task 6: Independently verify a completed session

**Files:**
- Create: `scripts/verify_p0_evidence.py`
- Create: `src/pet_companion/identity/review_packet.py`
- Modify: `scripts/build_identity_review_packet.py`
- Modify: `src/pet_companion/validation/p0_evidence.py`
- Modify: `tests/test_p0_evidence.py`
- Modify: `tests/test_p0_evidence_cli.py`

- [ ] **Step 1: Write failing tamper and semantic tests**

Build a complete fake session, then mutate one fact at a time. The verifier must reject:

- schema/unknown-field violations;
- phase other than `engineering_complete_waiting_for_human`, except a strict B5 `failed`
  public session verified as the enumerated exit-1 outcome;
- absolute, escaping or symlink artifact paths;
- missing files, size drift or hash drift;
- an unregistered regular file anywhere below the engineering session, except `manifest.json` itself;
- a dirty repository claim or multiple commit values;
- any required command with nonzero exit;
- missing compatibility, failed login/capability/imagegen/canary checks;
- behavior counts other than exactly 20 completed runs, more than 2 degraded runs, duplicate/missing indices, non-finite/negative latency, or any run over the 31,000 ms evidence accounting ceiling (the unchanged 30,000 ms model deadline plus up to 1,000 ms for end-to-end exception propagation and fallback accounting);
- identity count other than five unique runs, artifact precheck nonzero, source mismatch or fewer/more than 15 views;
- either Unity XML failing strict counts or a required sentinel;
- `human_review_status` other than pending at engineering handoff;
- any manifest wording that claims Gate 1 PASS or product GO.

Assert the verifier does not trust manifest summaries: it re-runs identity artifact verification and Unity XML parsing against the byte snapshots.

- [ ] **Step 2: Verify RED**

```bash
uv run pytest tests/test_p0_evidence.py tests/test_p0_evidence_cli.py -q
```

Expected: tamper cases fail because the independent verifier is absent.

- [ ] **Step 3: Implement verifier and exact exit contract**

The CLI accepts exactly `--session PATH --repository PATH`. The repository is read-only,
must remain clean at the manifest commit across two state snapshots, and supplies canonical
schema bytes plus `ProjectVersion.txt` bytes from that commit. It returns:

- 0 for a complete engineering session waiting for humans;
- 1 only for a strict B5 public `failed` session: schema-valid, mode-0700/0600,
  single-linked exact inventory, one clean commit, valid command prefix/order, and only
  registered canonical schemas or controlled redacted failure tails plus `manifest.json`;
- 2 for malformed, unsafe or tampered evidence.

Its success output is:

```text
p0_engineering_evidence=passed behavior_runs=20 identity_runs=5 identity_views=15 editmode=passed playmode=passed gate1=waiting_for_human product_gate=no_go
```

The sole exit-1 output is:

```text
p0_engineering_evidence=incomplete gate1=not_evaluated product_gate=no_go
```

Verification records two complete inode/metadata/hash inventories and rejects any binding
change, rebuilds every blind contact sheet from its mapped source/run views, rejects
normalized affirmative Gate 1/product-GO wording, and validates the full timestamp chain.

It must never output `gate1=passed` or `product_gate=go` for an engineering-only session.

- [ ] **Step 4: Verify GREEN and commit**

```bash
uv run pytest tests/test_p0_evidence.py tests/test_p0_evidence_cli.py -q
uv run ruff check src/pet_companion/validation src/pet_companion/identity/review_packet.py scripts/build_identity_review_packet.py scripts/verify_p0_evidence.py tests/test_p0_evidence.py tests/test_p0_evidence_cli.py
git diff --check
git add docs/superpowers/plans/2026-08-01-p0-local-evidence-session.md src/pet_companion/identity/review_packet.py src/pet_companion/validation/p0_evidence.py scripts/build_identity_review_packet.py scripts/verify_p0_evidence.py tests/test_p0_evidence.py tests/test_p0_evidence_cli.py
git commit -m "feat: independently verify P0 evidence"
```

Expected: a complete fake session passes; every single-file or semantic mutation fails closed.

### Task 7: Seal human reviews in a separate Gate 1 sidecar

**Files:**
- Modify: `contracts/gate1-review-evidence.schema.json`
- Create: `src/pet_companion/validation/gate1_review.py`
- Create: `scripts/run_gate1_review.py`
- Create: `scripts/verify_gate1_review.py`
- Create: `tests/test_gate1_review.py`
- Modify: `tests/test_contracts.py`

- [ ] **Step 1: Write failing immutability and sidecar tests**

Start from a verified fake engineering session and three completed reviewer-copy CSVs. Require:

- the engineering session remains byte-for-byte unchanged and contains no new files;
- changing a hashed engineering review template causes the P0 verifier and sidecar runner to fail;
- a new sidecar output directory is mode 0700, must not already exist and must not be nested below the engineering session or Git worktree;
- exactly three raw reviewer files are copied as immutable byte snapshots and hashed;
- the canonical score CSV is produced by `finalize_reviews`, not by generated values;
- the existing final identity verifier runs against engineering source/runs plus sidecar canonical scores;
- a below-threshold human outcome is preserved with verifier exit 1 rather than discarded;
- the sidecar runner exits 0 after sealing either a threshold pass or a legitimate below-threshold result, while the independent verifier distinguishes those outcomes;
- the sidecar manifest references the SHA-256 of the unchanged engineering `manifest.json` and its session ID/commit;
- tampering with any raw review, canonical CSV, verifier summary or engineering manifest breaks independent sidecar verification.

- [ ] **Step 2: Define the strict Gate 1 sidecar contract**

`gate1-review-evidence.schema.json` has exactly:

```text
schema_version
review_session_id
phase_status
created_at_utc
engineering_evidence
review_inputs
canonical_scores
final_verifier
artifacts
human_review_provenance
```

Nested objects use `additionalProperties: false`:

- `phase_status` is `gate1_passed_provenance_unverified` when the verifier exits 0, otherwise `gate1_failed`.
- `engineering_evidence` is exactly `session_id`, `commit`, `manifest_sha256`.
- `review_inputs` contains exactly three objects with `reviewer_id_digest`, relative copied `path`, `bytes`, `sha256`; the digest is SHA-256 of the user-supplied stable ID, never the raw ID.
- `canonical_scores` is one artifact record for `identity-scores.csv`.
- `final_verifier` is exactly `argv`, `started_at_utc`, `ended_at_utc`, `exit_code`, `runs`, `reviewers`, `rows`, `passes`, `source_sha256`; `exit_code` is only 0 for threshold pass or 1 for a structurally valid below-threshold result; argv is stored with sidecar/engineering roots replaced by `$REVIEW_SESSION` and `$ENGINEERING_SESSION` tokens.
- `artifacts` contains the three raw snapshots, canonical CSV and controlled verifier output; the sidecar manifest is the sole self-hash exception.
- `human_review_provenance` is always `unverified`; only the owner can confirm it outside the CLI.

- [ ] **Step 3: Verify RED**

```bash
uv run pytest tests/test_gate1_review.py tests/test_contracts.py -q
```

Expected: FAIL because the sidecar schema, runner and verifier do not exist.

- [ ] **Step 4: Implement sidecar runner and independent verifier**

`run_gate1_review.py` accepts:

```text
--engineering-session PATH
--output-dir PATH
--review REVIEWER_ID=CSV_PATH    exactly three occurrences
```

It first runs the engineering verifier with both the engineering session and selected clean repository, snapshots the engineering manifest digest, creates the fresh output, copies raw reviews, canonicalizes scores, invokes `scripts/verify_identity_bakeoff.py` without shell, records its actual exit and writes the sidecar atomically. It seals only underlying verifier exits 0 or 1. `run_gate1_review.py` returns 0 after successfully sealing either phase; usage, unsafe input, integrity failure, verifier crash or any underlying exit outside 0/1 returns 2 and publishes no completed sidecar. It never writes below the engineering session. `verify_gate1_review.py --session PATH --engineering-session PATH --repository PATH` rechecks the clean repository commit, both manifests, all hashes, canonical score semantics and the final verifier result.

Sidecar verifier success output is one of:

```text
gate1_machine_evidence=passed human_review_provenance=unverified product_gate=no_go
gate1_machine_evidence=failed human_review_provenance=unverified product_gate=no_go
```

The first requires verifier exit 0 and at least 12/15 passes; neither line claims real-person provenance or product GO.

The independent verifier exit contract is exact: 0 for a valid threshold pass (first line), 1 for valid but below-threshold human evidence (second line), and 2 for malformed, tampered or unverifiable evidence. Exit 1 is an outcome, not a runner/integrity error. Tests cover all three codes and prove the runner itself returns 0 for both sealed 0 and sealed 1 outcomes.

- [ ] **Step 5: Verify GREEN and commit**

```bash
uv run pytest tests/test_gate1_review.py tests/test_contracts.py -q
uv run ruff check src/pet_companion/validation/gate1_review.py scripts/run_gate1_review.py scripts/verify_gate1_review.py tests/test_gate1_review.py
git diff --check
git add contracts/gate1-review-evidence.schema.json src/pet_companion/validation/gate1_review.py scripts/run_gate1_review.py scripts/verify_gate1_review.py tests/test_gate1_review.py tests/test_contracts.py
git commit -m "feat: seal Gate 1 review evidence"
```

Expected: human files are sealed in a new sidecar; the engineering session remains immutable and independently verifiable.

### Task 8: Define a private product-proof sidecar without claiming GO

**Files:**
- Modify: `contracts/product-proof-evidence.schema.json`
- Create: `src/pet_companion/validation/product_proof.py`
- Create: `scripts/build_product_proof.py`
- Create: `scripts/verify_product_proof.py`
- Create: `tests/test_product_proof.py`
- Modify: `src/pet_companion/identity/artifact_evidence.py`
- Modify: `tests/test_contracts.py`

- [ ] **Step 1: Write failing product-proof boundary tests**

Use private temporary inputs and require:

- references to the unchanged engineering manifest and, when Gate 1 passed, the Gate 1 sidecar manifest by session ID and SHA-256;
- one owner-authorization record, one owner likeness-review record, one real-cat source and one three-view identity bundle, all outside Git and hashed only inside the private sidecar;
- the bundle's source hash, three view hashes/dimensions and manifest fields verify against the private source;
- a fresh Unity Play Mode XML contains passed sentinels `LoadsExternalIdentityBundle`, `ValidationOverlayShowsAngleActionAndSource`, `OfflineFallbackSourceIsVisible`, and `AutonomousSourceIsVisible`;
- one recording is a regular non-symlink file with bounded positive size, hash and ISO-BMFF/QuickTime `ftyp` magic;
- a recording checklist has explicit true booleans for front, three-quarter, side, server/offline/autonomous source, current action and source authorization;
- no source image, bundle, recording or stable real-source digest is written to Git/current report;
- missing media or a false checklist field yields `waiting_for_owner_media`, never a fabricated pass.

- [ ] **Step 2: Define the strict product-proof contract**

Top-level exact fields are:

```text
schema_version
proof_session_id
phase_status
created_at_utc
engineering_evidence
gate1_evidence
authorization
owner_review
private_identity
unity
recording
artifacts
owner_final_confirmation
```

All nested objects forbid extra fields. `phase_status` is `waiting_for_owner_media` or `complete_waiting_for_owner_confirmation`; `owner_final_confirmation` remains false because the CLI cannot make that decision. `gate1_evidence` may be null only when Gate 1 did not pass. Artifacts use relative paths below a fresh mode-0700 private sidecar; its manifest is the self-hash exception.

Every top-level field above is required. `engineering_evidence` is always an object; `gate1_evidence`, `authorization`, `owner_review`, `private_identity`, `unity` and `recording` are each an exact object or JSON null. Their non-null shapes are:

- `engineering_evidence`: `session_id` (non-empty string), `commit` (40 lowercase hex), `manifest_sha256` (64 lowercase hex).
- `gate1_evidence`: `review_session_id` (non-empty string), `manifest_sha256` (64 lowercase hex), `machine_outcome` (constant `passed`). A supplied sidecar is independently reverified at exit 0; a failed/invalid Gate 1 sidecar is rejected rather than referenced.
- `authorization`: `record_artifact` (relative artifact path), `recorded_at_utc` (RFC 3339 UTC string), `source_use_authorized` (boolean).
- `owner_review`: `record_artifact` (relative artifact path), `reviewed_at_utc` (RFC 3339 UTC string), `likeness_accepted` (boolean).
- `private_identity`: `source_artifact`, `bundle_manifest_artifact`, `source_sha256` (64 lowercase hex), and `views`. `views` has exactly three entries in `front`, `three_quarter`, `side` order; each is exactly `view`, `artifact`, `width`, `height`, `sha256`, with positive integer dimensions and a 64-lowercase-hex digest.
- `unity`: `playmode_xml_artifact`, `unity_version` (non-empty string), `tests` (positive integer), `failures`, `skipped`, `inconclusive` (non-negative integers), and unique `sentinels`. Sentinel values are limited to `LoadsExternalIdentityBundle`, `ValidationOverlayShowsAngleActionAndSource`, `OfflineFallbackSourceIsVisible`, `AutonomousSourceIsVisible`.
- `recording`: `video_artifact`, `checklist_artifact`, `container` (constant `iso-bmff-or-quicktime`), `bytes` (positive integer), `sha256` (64 lowercase hex), and `checklist`. The checklist has exactly eight booleans: `front`, `three_quarter`, `side`, `server_source`, `offline_source`, `autonomous_source`, `current_action`, `source_authorization`.

Each `artifacts` entry is exactly `path`, `kind`, `bytes`, `sha256`; paths are normalized non-empty relative POSIX paths, bytes are positive integers, digests are 64 lowercase hex, paths are unique, and kind is one of `authorization_record`, `owner_review_record`, `real_cat_source`, `identity_manifest`, `identity_front`, `identity_three_quarter`, `identity_side`, `unity_playmode_xml`, `recording`, `recording_checklist`. Every path named by a component must resolve to the matching artifact kind and identical size/hash metadata. The manifest itself is the only regular sidecar file not listed in `artifacts`, avoiding an impossible self-hash.

Implement the phase rule as a top-level `oneOf`:

1. `waiting_for_owner_media`: `owner_final_confirmation` is false; nullable components may be null; non-null components must already satisfy their full shape; supplied booleans may be false and sentinels may be an allowed unique subset. This branch contains `not` of the complete-readiness predicate so a complete package cannot be mislabeled waiting.
2. `complete_waiting_for_owner_confirmation`: `owner_final_confirmation` is false; Gate 1 and all five product components are non-null; authorization and likeness booleans are true; the private bundle verifies against the source; Unity has zero failures/skips/inconclusive and exactly the four sentinels; all eight recording checklist booleans are true; all ten artifact kinds occur exactly once.

The copied authorization JSON has exactly `recorded_at_utc`, `source_use_authorized`; the owner-review JSON has exactly `reviewed_at_utc`, `likeness_accepted`; the checklist JSON has exactly the eight booleans above. A missing optional input can produce the waiting phase; a supplied malformed input is an integrity error, not “waiting.”

Expose `verify_identity_bundle(source_path, bundle_dir)` from `artifact_evidence.py`; it reuses the single-run manifest/view rules without requiring five runs.

- [ ] **Step 3: Verify RED**

```bash
uv run pytest tests/test_product_proof.py tests/test_contracts.py -q
```

Expected: FAIL because the product-proof contract and verifier do not exist.

- [ ] **Step 4: Implement builder and independent verifier**

`build_product_proof.py` has this exact CLI:

```text
--engineering-session PATH     required
--gate1-session PATH           optional; must independently pass when supplied
--authorization-record PATH    optional
--owner-review-record PATH     optional
--source PATH                  optional
--bundle-dir PATH              optional
--playmode-xml PATH            optional
--recording PATH               optional
--checklist PATH               optional
--output-dir PATH              required, fresh and outside Git/engineering/Gate 1 roots
```

It copies immutable snapshots of every supplied input into the private sidecar, validates each before publication and never edits source locations. It exits 0 after sealing either valid phase. Usage, unsafe path, malformed supplied input, cross-reference mismatch or publication failure exits 2 and leaves no completed manifest; the builder does not use exit 1.

`verify_product_proof.py` re-hashes references/artifacts, re-runs identity-bundle and Unity XML verification, checks recording magic/checklist and prints only:

```text
product_proof=complete owner_confirmation=required product_gate=no_go
product_proof=waiting owner_confirmation=not_ready product_gate=no_go
```

Its exit contract is 0 for the first line, 1 for a structurally valid waiting package (second line), and 2 for malformed, tampered or inconsistent evidence. This result means a complete package is ready for the owner to decide; it is deliberately not a GO decision. Tests cover both phases, every nullable boundary, all exact nested fields, artifact-kind/cardinality checks and all three verifier exits.

- [ ] **Step 5: Verify GREEN and commit**

```bash
uv run pytest tests/test_product_proof.py tests/test_contracts.py -q
uv run ruff check src/pet_companion/validation/product_proof.py src/pet_companion/identity/artifact_evidence.py scripts/build_product_proof.py scripts/verify_product_proof.py tests/test_product_proof.py
git diff --check
git add contracts/product-proof-evidence.schema.json src/pet_companion/validation/product_proof.py src/pet_companion/identity/artifact_evidence.py scripts/build_product_proof.py scripts/verify_product_proof.py tests/test_product_proof.py tests/test_contracts.py
git commit -m "feat: define private product proof evidence"
```

Expected: the sidecar mechanism is ready before private media exists and cannot report product GO by itself.

### Task 9: Complete automatic verification and freeze the implementation commit

**Files:**
- Modify only files required by failures found here.

- [ ] **Step 1: Run all automatic checks**

```bash
uv sync --locked
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
git diff --check
```

Expected: all tests pass and quality checks are clean.

- [ ] **Step 2: Run the evidence CLIs only in fake/unit mode**

```bash
uv run pytest tests/test_identity_artifact_precheck.py tests/test_identity_review_packet.py tests/test_p0_evidence.py tests/test_p0_evidence_cli.py tests/test_gate1_review.py tests/test_product_proof.py -q
git status --short
```

Expected: focused tests pass. No real Codex/Unity invocation occurs. If fixes were required, commit them:

```bash
git add contracts src scripts tests docs/validation
git commit -m "test: harden P0 evidence workflow"
```

If no file changed, do not create an empty commit.

- [ ] **Step 3: Require a clean fixed commit**

```bash
test -z "$(git status --porcelain)"
git rev-parse HEAD
```

Expected: the worktree is clean. Record this commit as the only commit allowed in the live session.

### Task 10: Run the real local Codex and Unity evidence session

**Files:**
- Generate outside Git: `/Users/bytedance/Documents/PetLiveEvidence/SESSION_ID/`
- Modify after successful verification: `docs/validation/risk-validation-report.md`

- [ ] **Step 1: Reconfirm live prerequisites without exposing credentials**

```bash
codex --version
codex login status
test -x /Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity
test -z "$(git status --porcelain)"
```

Expected: Codex reports version, login status is authenticated, Unity is executable and Git is clean. Do not print tokens or inspect Codex auth files.

- [ ] **Step 2: Start one fresh external session**

```bash
set -o pipefail
mkdir -p /Users/bytedance/Documents/PetLiveEvidence
chmod 700 /Users/bytedance/Documents/PetLiveEvidence
session_log="$(mktemp -t petlive-p0-session)"
uv run python scripts/run_p0_evidence.py \
  --evidence-root /Users/bytedance/Documents/PetLiveEvidence \
  --repository "$(pwd -P)" \
  --unity-editor /Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity \
  | tee "$session_log"
session_path="$(sed -n 's/^session_path=//p' "$session_log" | head -1)"
test -n "$session_path"
```

Expected: the runner reports one new `session_path`, 20 behavior runs with no more than 2 degraded, one synthetic source, five identity runs/15 views, passing artifact precheck and passing Unity Edit/Play XML. The command can take several minutes; send concise progress updates between phases.

If a live command fails, stop. Retain the failed session, diagnose from redacted command categories, fix through a new commit, then create a brand-new session. Never edit a failed session into success.

If the only failure is unreliable simultaneous behavior/image turns, set `CODEX_MAX_CONCURRENT_TURNS=1` in the environment and create a brand-new session. The compatibility check must then prove correct serialized separation and the manifest must record concurrency 1. Do not mutate the failed concurrency-2 session.

- [ ] **Step 3: Verify the session independently**

```bash
session_path="$(sed -n 's/^session_path=//p' "$session_log" | head -1)"
test -d "$session_path"
uv run python scripts/verify_p0_evidence.py --session "$session_path" --repository "$PWD"
```

Expected output:

```text
p0_engineering_evidence=passed behavior_runs=20 identity_runs=5 identity_views=15 editmode=passed playmode=passed gate1=waiting_for_human product_gate=no_go
```

- [ ] **Step 4: Update the report without overstating the result**

Record the evidence session ID, implementation commit, Codex/Unity versions, automatic test counts, behavior degradation count, five-run artifact precheck, Unity counts and verifier result. Set the engineering status to `COMPLETE — WAITING FOR HUMAN EVIDENCE`. Keep:

- Gate 1 at waiting for exactly 15 real review rows;
- product decision at NO-GO pending the authorized real cat and final Unity recording;
- the read-only sandbox residual-risk statement;
- the Codex-managed image-cache caveat;
- no absolute private evidence path, source digest or generated image in Git.

- [ ] **Step 5: Verify and commit only the report**

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
git diff --check
git add docs/validation/risk-validation-report.md
git commit -m "docs: record P0 engineering evidence"
```

Expected: report commit succeeds and does not change the evidence-bound implementation commit inside the completed session.

### Task 11: Hand off the human and product-only gates

**Files:**
- Immutable engineering input: `ENGINEERING_SESSION/identity/review-packet/`
- Human working copies outside the engineering session: `/Users/bytedance/Documents/PetLiveReviews/REVIEW_INBOX/`
- New Gate 1 sidecar outside Git: `/Users/bytedance/Documents/PetLiveGate1Evidence/REVIEW_SESSION_ID/`
- No automatic code edit is authorized by this task.

- [ ] **Step 1: Give the same five blind candidates to three real reviewers**

The owner keeps the immutable `blind-map.json` private. Copy contact sheets and one blank template per reviewer into a separate review inbox; nobody edits any file below the sealed engineering session. Each reviewer receives the source/contact sheets, rubric and exactly one working-copy CSV. Reviewers work independently and do not receive other reviewers' files or scores.

- [ ] **Step 2: Normalize only after all three files are returned**

The owner supplies three real stable reviewer identifiers and the three returned working-copy paths to `run_gate1_review.py`, with a fresh output directory outside the engineering session. That runner copies raw inputs, invokes `finalize_identity_reviews.py`, runs the final identity verifier and seals the Gate 1 sidecar. Do not substitute model agents, fake names or generated scores.

Expected: exactly 15 canonical rows, a complete sidecar and `human_review_provenance=unverified`.

- [ ] **Step 3: Verify the new Gate 1 sidecar**

Run `verify_gate1_review.py` with the immutable engineering session and the newly created sidecar paths printed by the sidecar runner. Expected for a machine-checkable Gate 1 pass: exit 0, exactly 5 runs, 3 reviewers, 15 rows and at least 12 passes. Exit 1 means a valid below-threshold outcome and must not be rewritten; exit 2 means invalid evidence and blocks handoff. Re-run `verify_p0_evidence.py` afterward to prove the engineering session still verifies unchanged.

- [ ] **Step 4: Require owner provenance confirmation**

Outside the CLI, the owner confirms the identifiers are the same three real people for all five runs and that reviews were independent and blind. Without that confirmation, keep Gate 1 pending even if the verifier exits 0.

- [ ] **Step 5: Keep product GO blocked until real-cat proof exists**

The next product-only implementation must add the external private-bundle loader and validation overlay tests named in Task 8, then use one owner-authorized real cat, the accepted identity pipeline, owner likeness review, the same private bundle in Unity instead of the procedural placeholder, and a retained scene recording. Seal those inputs through `build_product_proof.py` and run `verify_product_proof.py`. Until that verifier passes and the owner separately confirms the final result, report `product_gate=no_go`.

## Plan B completion criteria

- One external session is bound to one unchanged clean implementation commit.
- Automatic Python/package, live Codex compatibility/canary, 20-run behavior, five-run identity artifact precheck and native Unity Edit/Play checks all verify from retained byte snapshots.
- The independent P0 verifier reports engineering evidence passed while Gate 1 waits for humans and product remains NO-GO.
- Five blind contact sheets and three empty reviewer templates are ready; no score or reviewer identity has been invented.
- Human reviews, when supplied, are sealed in a separate Gate 1 sidecar that references the unchanged engineering-manifest hash.
- The report distinguishes engineering completion, Gate 1 human completion and product GO.
- Any live failure remains preserved as a failed session and is never edited into success.
