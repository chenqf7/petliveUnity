# Risk Validation Report

**Snapshot:** 2026-07-31

**Decision:** **NO-GO — do not proceed to production UI or action-library expansion.**

This report records evidence that exists. It does not substitute synthetic
scores, source images, generated outputs, Unity XML, or a scene recording for
missing validation work.

## Gate 1: Sparse-media identity

**Status: NOT RUN / BLOCKED**

- `GOOGLE_API_KEY` is unset.
- `tests/fixtures/identity/synthetic-cat-source.png` is absent.
- `artifacts/identity-bakeoff/` contains no generated runs: **0/5 runs**.
- `docs/validation/identity-scores.csv` is intentionally header-only:
  **0/15 independent reviews**.
- The score CLI exits non-zero on this header-only file, so no pass ratio
  exists.
- The final machine verifier, `scripts/verify_identity_bakeoff.py`, exits
  non-zero because the required source and five artifact runs are absent.

No conclusion about likeness, coat-anchor preservation, or cross-view identity
can be drawn. Gate 1 is not a failure of the model; it has not been run.
Even a future exit code 0 from the verifier will mean only that the
machine-checkable artifact, manifest, score-matrix, and threshold checks passed.
It cannot establish that the reviewer names belong to real people or that their
reviews were independent and blind.

## Gate 2: Constrained behavior execution

**Status: PARTIAL — PASS in the non-native scope only; the gate is not fully
passed.**

Available evidence:

- The Python suite passed **182 tests** with **92% total coverage** on
  2026-07-31, including contract, compiler, fallback, API, identity-harness,
  evidence-verifier, Unity-project-structure, and adapter coverage.
- Schema-boundary checks, an isolated wheel installation and resource smoke
  test, and a loopback API smoke test all passed.
- The recorded C# 9 compatibility harness result from 2026-07-26 is
  **189 passed, 0 failed**. It exercises pure contract, protocol, buffer,
  generation-gate, selector, and runtime logic using non-Unity stubs.
- The current Unity runtime and Play Mode test sources compile under C# 9
  against the installed Unity 6000.3.20f1 managed assemblies. This is a
  supplementary compatibility check, not a native Unity test run.
- Unity 6000.3.20f1 revision `c9ba695d4f07` is installed. Its bundle passes
  strict `codesign` verification and is signed by Unity Technologies'
  Developer ID team `9QW8UQUTAA`.
- Native loopback test sources now cover valid UTF-8/chunked responses,
  invalid and malformed JSON, declared and streaming oversize responses,
  disconnects, real timeouts, redirects, and overlapping latest-wins
  requests.

Missing evidence:

- The installed Editor has no active Unity license. A batch-mode license probe
  exits `198` before project import or test execution.
- macOS `spctl --assess` reports `Unnotarized Developer ID` for the installed
  bundle. The passing strict code-signature verification is recorded above,
  but this independent platform-assessment caveat remains visible.
- Native Unity Edit Mode XML is absent.
- Native Unity import, `UnityWebRequest`, coroutine, cancellation, and playback
  behavior have not been validated.

The Python and C# harnesses reduce protocol risk but do not prove that an
invalid `ActionPlan` cannot reach native Unity playback.

## Gate 3: Living runtime

**Status: NOT RUN / BLOCKED**

- Native Unity Play Mode XML is absent.
- The Editor-generated `Assets/Scenes/Validation.unity` scene is absent.
- A validation-scene screen recording is absent.
- Offline fallback and autonomous selection have non-native unit coverage, but
  native lifecycle, timing, rendering, and scene behavior have not run.

Gate 3 therefore has no native evidence and is not passed.

## Decision

The vertical slice remains **NO-GO**. Do not treat the current generated-art
pipeline as proof that a pet looks like its source, and do not expand
production UI or the action library until all three gates pass.

## Exact unblock steps

### Gate 1

1. Provide `GOOGLE_API_KEY` through the runtime environment; do not place it in
   the repository.
2. Run `uv run python scripts/generate_identity_fixture.py` and verify that
   `tests/fixtures/identity/synthetic-cat-source.png` is a valid source image.
3. Run `uv run python scripts/run_identity_bakeoff.py` exactly five times and
   retain each complete front/three-quarter/side artifact bundle and manifest.
4. Assign the same three real people to all five runs. Have them review every
   run independently and blind, using
   `docs/validation/identity-rubric.md`.
5. Record exactly 15 rows in `docs/validation/identity-scores.csv`, with no
   repeated run/reviewer pair.
6. Optionally run `uv run python scripts/score_identity_bakeoff.py` for
   row-level score diagnostics. Its exit code cannot bypass or replace the
   final verifier.
7. Run `uv run python scripts/verify_identity_bakeoff.py` as the final machine
   check. Require exit code 0,
   `machine_checkable_evidence=passed`, at least `passes=12 rows=15`, and
   `human_review_provenance=unverified`.
8. Have the project owner record an external confirmation outside the CLI that
   the reviewer identifiers represent the same three real people for every run
   and that all reviews were independent and blind. The CLI cannot technically
   prove this provenance. Do not mark Gate 1 PASS without both this explicit
   confirmation and a successful final verifier run.

### Gate 2

1. Activate a valid license for the installed, signature-verified Unity
   6000.3.20f1 Editor, import the project with its required packages, and
   record or resolve the `spctl` notarization caveat.
2. Generate the validation scene through the Editor:

   ```bash
   UNITY_EDITOR_BINARY="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity}"
   "$UNITY_EDITOR_BINARY" -batchmode -nographics -quit \
     -projectPath clients/unity/PetCompanion \
     -executeMethod PetCompanion.EditorTools.BuildValidationScene.Create \
     -logFile clients/unity/PetCompanion/Logs/build-validation-scene.log
   ```

3. Verify `Assets/Scenes/Validation.unity` imports with the expected hierarchy
   and components.
4. Run `./scripts/unity.sh test editmode`; require exit code 0 and retain
   `clients/unity/PetCompanion/TestResults/editmode.xml` with no failures.
5. Exercise valid, invalid, malformed, oversized, offline, redirect, and
   overlapping-request cases against the native client; confirm invalid plans
   never reach playback.

### Gate 3

1. Run `./scripts/unity.sh test playmode`; require exit code 0 and retain
   `clients/unity/PetCompanion/TestResults/playmode.xml` with no failures.
2. In the generated validation scene, verify offline fallback and that the
   autonomous loop emits a valid action without a server or user interaction.
3. Record the validation scene showing front/three-quarter/side switching,
   fallback, and autonomous behavior; retain the recording with the test
   evidence.
4. Reissue this report as GO only after Gates 1, 2, and 3 all have their
   required evidence and pass.
