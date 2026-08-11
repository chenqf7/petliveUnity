# Risk Validation Report

**Snapshot:** 2026-07-31

**Decision:** **NO-GO — do not proceed to production UI or action-library expansion.**

This report records evidence that exists. It does not substitute synthetic
scores, source images, generated outputs, Unity XML, or a scene recording for
missing validation work.

## Gate 1: Sparse-media identity

**Status: NOT RUN / BLOCKED**

- The engineering model prerequisite is a successful same-user `codex login`;
  no model credential is stored in project configuration.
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

The controlled synthetic-source bake-off is necessary for a repeatable model
comparison, but it is not sufficient for the product specification's week
1–3 exit condition: the three risks must also be demonstrated end to end for
one owner-authorized real cat. The private source and its derived identity
bundle must stay outside version control in an access-controlled validation
location, but the final validation scene must load that same bundle rather
than the procedural placeholder. The owner must review the real-cat output
against the identity rubric, record quality gaps, and retain a reviewable
authorization and evidence record without publishing the source media or a
stable source-image digest.

The five synthetic run directories are also ignored by Git. Before Gate 1 can
pass, those exact artifacts, manifests, and the score CSV must be retained in
an immutable or access-controlled evidence location and bound to one evidence
manifest. A local checksum alone does not prove freshness or provenance.

## Gate 2: Constrained behavior execution

**Status: PARTIAL — the native run passed locally; durable evidence is still
missing.**

Available evidence:

- The Python suite passed **188 tests** on 2026-07-31, including contract,
  compiler, fallback, API, identity-harness, evidence-verifier,
  Unity-project-structure, Unity command, and adapter coverage.
- The recorded schema-boundary checks, isolated wheel installation and
  resource smoke test, and loopback API smoke test all passed. Their raw
  command outputs have not yet been retained as durable evidence.
- The recorded C# 9 compatibility harness result from 2026-07-26 is
  **189 passed, 0 failed**. It exercises pure contract, protocol, buffer,
  generation-gate, selector, and runtime logic using non-Unity stubs, but its
  original harness output is not retained in this worktree.
- Unity 6000.3.20f1 revision `c9ba695d4f07` is installed. Its bundle passes
  strict `codesign` verification and is signed by Unity Technologies'
  Developer ID team `9QW8UQUTAA`.
- The Editor now has an active Unity Personal entitlement and completed a
  native project import. Commit `df4f880` retains the generated validation
  scene, all required asset and directory `.meta` files, the resolved package
  lock, and first-import ProjectSettings. Personal UserSettings, caches, raw
  logs, and test results remain ignored.
- A fresh local native Edit Mode run exited 0 and reported **129/129 passed**,
  with zero failed, skipped, or inconclusive tests. The required validator
  sentinel cases were present and passed.
- A fresh local native Play Mode run exited 0 and reported **99/99 passed**,
  with zero failed, skipped, or inconclusive tests. The same XML contains the
  required valid, invalid, malformed, oversized, disconnect, real-timeout,
  redirect, overlapping-request, offline-fallback, and autonomous-loop cases.
- Native loopback test sources now cover valid UTF-8/chunked responses,
  invalid and malformed JSON, declared and streaming oversize responses,
  disconnects, real timeouts, redirects, and overlapping latest-wins
  requests.

Missing evidence:

- macOS `spctl --assess` reports `Unnotarized Developer ID` for the installed
  bundle. The passing strict code-signature verification is recorded above,
  but this independent platform-assessment caveat remains visible.
- The successful native XML is currently a local ignored file at a fixed
  default name. It establishes the current local result, but it is not yet a
  durable P0 evidence set: a later run can overwrite them, and no manifest
  binds their freshness, process exits, counts, sentinels, digests, Git commit,
  or Unity revision.
- The launcher and strict unique-session verifier are implemented, but they
  have not yet produced the required retained real-macOS Unity session.
- Raw Unity licensing logs can contain machine identifiers. The P0 runner must
  route them through bounded in-memory pipes with `-logFile -`; a `.log` file
  appearing in a session makes that session untrusted and aborts publication.
- Evidence publication treats the anchored source as strictly read-only. An
  exit-1 failure manifest is possible only when the complete source tree is an
  exact safe allowlist; extras or binding changes leave the original mode-0700
  session untouched and abort as exit 2. Each source file's device, inode, mode,
  size, link count, modification time and change time stay bound across reads,
  final snapshotting and the check immediately before exchange; `nlink` must
  remain one throughout. Partial runner-created targets are never recursively
  cleaned, renamed or otherwise mutated after failure: every one keeps the
  neutral `.staging-*` name it received at creation.
- Arbitrary `--session-pointer` paths are unsafe under the namespace threat
  model. The compatibility option is now rejected before session creation; the
  runner prints the fresh absolute `session_path` to stdout instead. This is an
  intentional breaking change.
- A completed P0 claim still needs one real macOS Unity session. Every completed
  atomic exchange retains the pre-closed old source snapshot under the same
  neutral `.staging-*` name, including an exit 2 detected only after exchange.
  The hidden name makes no trust claim; only a public session with a verified
  manifest does. Staging entries accumulate until an operator inspects and
  archives or removes them under an explicit retention plan.

The native run now demonstrates locally that invalid plans fall back without
reaching normal playback. Gate 2 remains partial because that result has not
yet been sealed as fresh, immutable, machine-verifiable evidence.

## Gate 3: Living runtime

**Status: PARTIAL — native behavior passed; final visual proof is missing.**

- The generated `Assets/Scenes/Validation.unity` scene now exists and retains
  the expected camera, pet, three views, runtime, client, autonomous loop,
  presenter, placeholder, and validation controller wiring.
- The fresh local Play Mode run passed **99/99**. Its autonomous-loop,
  offline-fallback, action-presentation, and three-angle cases passed natively,
  but the XML is not yet retained as durable evidence.
- A validation-scene screen recording is absent.
- The current scene generator is wired to a procedural validation placeholder;
  it does not yet load the identity bundle produced for the same real cat.
- No retained recording location or checksum manifest is defined.
- The runtime does not currently retain the `ActionPlan.source`, and the scene
  has no visible validation status overlay. A recording therefore cannot yet
  prove whether an action came from the server path, offline fallback, or the
  autonomous loop.
- Native lifecycle, transport, fallback, autonomous selection, and angle
  presentation now have a passing local run. The current evidence still does
  not prove the final same-real-cat visual demonstration.

Gate 3 therefore has meaningful native progress but is not passed.

## Decision

The vertical slice remains **NO-GO**. Do not treat the current generated-art
pipeline as proof that a pet looks like its source, and do not expand
production UI or the action library until all three gates pass and the same
owner-authorized real cat has been demonstrated across the identity output and
the Unity validation scene.

## Exact unblock steps

### Gate 1

1. As the same local user who will run validation, complete `codex login`, then
   run `uv run python scripts/check_codex_compatibility.py` with fresh
   `--output` and `--image-output` paths. Require exit code 0 before generation.
2. Run `uv run python scripts/generate_identity_fixture.py` and verify that
   `tests/fixtures/identity/synthetic-cat-source.png` is a valid source image.
3. Run `uv run python scripts/run_identity_bakeoff.py` once and confirm that it
   publishes exactly five complete front/three-quarter/side run directories.
   Retain every view and manifest in the access-controlled evidence set.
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
9. Separately run the accepted pipeline on one owner-authorized real-cat source
   for the cross-gate demonstration. Keep the private source and generated
   bundle outside version control in an access-controlled validation location.
   Have the owner compare the generated views with the source using the same
   identity criteria and record the authorization, result, and quality gaps in
   the retained evidence manifest. Do not publish the media or a stable
   source-image digest.

### Gate 2

1. Record or resolve the remaining `spctl` notarization caveat for the
   installed, licensed, signature-verified Unity 6000.3.20f1 Editor.
2. Implement a unique-session native evidence runner and verifier. Require an
   access-controlled evidence root outside the repository, exclusive creation
   of a fresh run directory, one unchanged clean Git commit for the full run,
   and an atomic manifest containing the Unity version and revision, commands,
   UTC bounds, process exits, test summaries, sentinel results, artifact paths,
   sizes, and SHA-256 digests.
3. Run Edit Mode through that evidence runner; require process exit code 0 and a
   new, uniquely identified XML result for this run. Require the NUnit root to
   report `result="Passed"`, `total > 0`, `passed = total`, and zero failed,
   skipped, or inconclusive tests. Verify the required validator sentinel tests
   are present and passed. Retain the XML and a manifest binding it to the Git
   commit, Unity revision, exact command, UTC start/end, process exit code,
   test counts, required test names, artifact location, and digest.
4. Run Play Mode in the same evidence session. Exercise valid, invalid,
   malformed, oversized, offline, redirect, and
   overlapping-request cases, including disconnect and real timeout, against
   the native client in Play Mode. Require the same process, unique-run XML,
   NUnit-result, required-test, and evidence-manifest checks for
   `playmode.xml`, and confirm invalid plans never reach playback.

### Gate 3

1. Use the same fresh, retained, fully validated Play Mode run required by
   Gate 2. Map its transport and invalid-playback tests to Gate 2, and its
   offline-fallback and autonomous-loop tests to Gate 3; do not substitute a
   second run with weaker checks.
2. In the generated validation scene, verify offline fallback and that the
   autonomous loop emits a valid action without a server or user interaction.
3. Replace the procedural placeholder for the final demonstration with the
   private three-view bundle generated from the same owner-authorized real cat
   used above.
4. Implement and test a validation-only visible status overlay that identifies
   the current angle, action, and action source. Record the validation scene
   showing front/three-quarter/side switching, fallback, and autonomous
   behavior; retain the recording and evidence manifest with the test evidence.
5. Reissue this report as GO only after Gates 1, 2, and 3 all have their
   required evidence and pass.
