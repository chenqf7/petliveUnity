from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from types import ModuleType

import pytest
from PIL import Image

from pet_companion.identity.evidence import SCORE_FIELDS, EvidenceError
from pet_companion.validation import gate1_review
from pet_companion.validation.p0_evidence import RepositoryState

REPOSITORY = Path(__file__).parents[1].resolve()
BLIND_FIELDS = ("blind_id", *SCORE_FIELDS)


def _script(name: str) -> ModuleType:
    path = REPOSITORY / "scripts" / f"{name}.py"
    if not path.is_file():
        pytest.fail(f"scripts/{name}.py does not exist", pytrace=False)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png_bytes() -> bytes:
    with Image.new("RGB", (3, 2), color=(20, 30, 40)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _write_engineering_session(root: Path, commit: str) -> Path:
    session = root / "engineering-session"
    packet = session / "identity/review-packet"
    runs = session / "identity/runs"
    packet.mkdir(parents=True)
    source = _png_bytes()
    (session / "identity/source.png").write_bytes(source)
    source_digest = hashlib.sha256(source).hexdigest()
    run_ids = tuple(f"run-{number}" for number in range(1, 6))
    for run_id in run_ids:
        run = runs / run_id
        run.mkdir(parents=True)
        views: list[dict[str, object]] = []
        for view in ("front", "three_quarter", "side"):
            payload = _png_bytes()
            (run / f"{view}.png").write_bytes(payload)
            views.append(
                {
                    "name": view,
                    "file": f"{view}.png",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "width": 3,
                    "height": 2,
                }
            )
        (run / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "source_sha256": source_digest,
                    "sheet_sha256": hashlib.sha256(run_id.encode()).hexdigest(),
                    "mime_type": "image/png",
                    "views": views,
                }
            ),
            encoding="utf-8",
        )
    (packet / "blind-map.json").write_text(
        json.dumps(dict(zip("ABCDE", run_ids, strict=True))), encoding="utf-8"
    )
    template = (
        ",".join(BLIND_FIELDS)
        + "\n"
        + "".join(f"{label}{',' * len(SCORE_FIELDS)}\n" for label in "ABCDE")
    )
    for number in range(1, 4):
        (packet / f"reviewer-{number}.csv").write_text(template, encoding="utf-8")
    (session / "manifest.json").write_text(
        json.dumps(
            {
                "session_id": session.name,
                "repository": {"commit": commit},
                "identity": {
                    "source_artifact": "identity/source.png",
                    "runs_root": "identity/runs",
                },
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    for directory, _children, files in os.walk(session, topdown=False):
        for name in files:
            os.chmod(Path(directory) / name, 0o400)
        os.chmod(directory, 0o500)
    return session


def _write_reviews(root: Path, scores: tuple[int, ...]) -> list[tuple[str, Path]]:
    reviews: list[tuple[str, Path]] = []
    for number in range(1, 4):
        path = root / f"completed-{number}.csv"
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=BLIND_FIELDS)
            writer.writeheader()
            for label in "ABCDE":
                writer.writerow(
                    {
                        "blind_id": label,
                        **dict(zip(SCORE_FIELDS, map(str, scores), strict=True)),
                    }
                )
        reviews.append((f"stable-human-{number}", path))
    return reviews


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


@pytest.fixture
def fake_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, list[tuple[str, Path]], str]:
    commit = "a" * 40
    engineering = _write_engineering_session(tmp_path, commit)
    reviews = _write_reviews(tmp_path, (2, 2, 1, 2, 1, 1))
    monkeypatch.setattr(
        gate1_review,
        "verify_completed_session_snapshot",
        lambda _session, _repository, _files, _directories: object(),
    )
    monkeypatch.setattr(
        gate1_review,
        "repository_state",
        lambda _repository: RepositoryState(commit=commit, dirty=False),
    )
    monkeypatch.setattr(gate1_review, "_verify_runtime_sources", lambda _repository, _commit: None)
    return engineering, reviews, commit


def test_runner_seals_pass_without_mutating_engineering_or_leaking_raw_ids(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
) -> None:
    engineering, reviews, commit = fake_context
    private = tmp_path / "private"
    private.mkdir()
    output = private / "gate1-review"
    before = _snapshot(engineering)

    assert gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY) == output

    assert _snapshot(engineering) == before
    assert stat.S_IMODE(output.stat().st_mode) == 0o500
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert manifest["phase_status"] == "gate1_passed_provenance_unverified"
    assert manifest["engineering_evidence"] == {
        "session_id": engineering.name,
        "commit": commit,
        "manifest_sha256": hashlib.sha256((engineering / "manifest.json").read_bytes()).hexdigest(),
    }
    assert len(manifest["review_inputs"]) == 3
    assert len(manifest["artifacts"]) == 5
    serialized = json.dumps(manifest)
    assert all(reviewer not in serialized for reviewer, _path in reviews)
    canonical = (output / "identity-scores.csv").read_text(encoding="utf-8")
    assert all(reviewer not in canonical for reviewer, _path in reviews)
    assert all(
        hashlib.sha256(reviewer.encode()).hexdigest() in canonical for reviewer, _ in reviews
    )
    assert gate1_review.verify_gate1_session(output, engineering, REPOSITORY) == "passed"


def test_runner_seals_below_threshold_and_independent_cli_returns_one(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    engineering, reviews, _commit = fake_context
    _write_reviews(tmp_path, (0, 0, 0, 0, 0, 0))
    output = tmp_path / "gate1-failed"

    assert gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY) == output
    assert json.loads((output / "manifest.json").read_bytes())["final_verifier"]["exit_code"] == 1
    verifier = _script("verify_gate1_review")
    assert (
        verifier.main(
            [
                "--session",
                str(output),
                "--engineering-session",
                str(engineering),
                "--repository",
                str(REPOSITORY),
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert (
        captured.out
        == "gate1_machine_evidence=failed human_review_provenance=unverified product_gate=no_go\n"
    )
    assert captured.err == ""


@pytest.mark.parametrize("target", ["raw", "canonical", "verifier", "engineering"])
def test_independent_verifier_rejects_every_hashed_tamper(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    target: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    paths = {
        "raw": output / "reviews/review-1.csv",
        "canonical": output / "identity-scores.csv",
        "verifier": output / "final-verifier.txt",
        "engineering": engineering / "manifest.json",
    }
    path = paths[target]
    os.chmod(path, 0o600)
    path.write_bytes(path.read_bytes() + b"tamper")

    with pytest.raises(EvidenceError):
        gate1_review.verify_gate1_session(output, engineering, REPOSITORY)


def test_runner_rejects_wrong_count_existing_and_nested_outputs_without_publish(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
) -> None:
    engineering, reviews, _commit = fake_context
    existing = tmp_path / "existing"
    existing.mkdir()
    nested_engineering = engineering / "forbidden"
    nested_repository = REPOSITORY / ".forbidden-gate1-test"
    try:
        for output, supplied in (
            (tmp_path / "too-few", reviews[:2]),
            (existing, reviews),
            (nested_engineering, reviews),
            (nested_repository, reviews),
        ):
            with pytest.raises((EvidenceError, FileExistsError)):
                gate1_review.run_gate1_review(engineering, output, supplied, REPOSITORY)
            assert output == existing or not output.exists()
    finally:
        shutil.rmtree(nested_repository, ignore_errors=True)


def test_runner_failure_does_not_publish_completed_sidecar(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def reject(_session: Path, _repository: Path) -> object:
        raise EvidenceError("untrusted engineering")

    monkeypatch.setattr(
        gate1_review,
        "verify_completed_session_snapshot",
        lambda session, repository, _files, _directories: reject(session, repository),
    )
    with pytest.raises(EvidenceError, match="untrusted engineering"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)

    assert not output.exists()
    assert not list(tmp_path.glob(".gate1-staging-*"))


def test_run_cli_requires_exact_reviews_and_maps_integrity_failure_to_two(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _script("run_gate1_review")
    monkeypatch.setattr(
        runner,
        "run_gate1_review",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(EvidenceError("no")),
    )
    assert (
        runner.main(
            [
                "--engineering-session",
                str(tmp_path / "engineering"),
                "--output-dir",
                str(tmp_path / "output"),
                "--review",
                f"one={tmp_path / 'one.csv'}",
                "--review",
                f"two={tmp_path / 'two.csv'}",
                "--review",
                f"three={tmp_path / 'three.csv'}",
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err


def test_sidecar_verifier_treats_structural_failure_as_exit_two(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    verifier = _script("verify_gate1_review")
    monkeypatch.setattr(
        verifier, "verify_gate1_session", lambda *_args: (_ for _ in ()).throw(EvidenceError("bad"))
    )
    assert (
        verifier.main(
            [
                "--session",
                str(tmp_path / "session"),
                "--engineering-session",
                str(tmp_path / "engineering"),
                "--repository",
                str(REPOSITORY),
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == "gate1_machine_evidence=untrusted human_review_provenance=unverified product_gate=no_go\n"
    )


def test_repository_subdirectory_cannot_hide_output_inside_actual_worktree(
    fake_context: tuple[Path, list[tuple[str, Path]], str],
) -> None:
    engineering, reviews, _commit = fake_context
    repository_subdirectory = REPOSITORY / "src"
    forbidden = REPOSITORY / ".gate1-must-not-be-created"

    with pytest.raises(EvidenceError, match="external"):
        gate1_review.run_gate1_review(
            engineering,
            forbidden,
            reviews,
            repository_subdirectory,
        )

    assert not forbidden.exists()


def test_output_parent_must_already_exist_and_symlink_parent_never_writes_target(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
) -> None:
    engineering, reviews, _commit = fake_context
    missing_parent_output = tmp_path / "missing" / "gate1"
    link = tmp_path / "linked-parent"
    link.symlink_to(engineering, target_is_directory=True)
    before = _snapshot(engineering)

    with pytest.raises(EvidenceError):
        gate1_review.run_gate1_review(engineering, missing_parent_output, reviews, REPOSITORY)
    with pytest.raises(EvidenceError):
        gate1_review.run_gate1_review(engineering, link / "gate1", reviews, REPOSITORY)

    assert not missing_parent_output.parent.exists()
    assert _snapshot(engineering) == before


def test_independent_verifier_rejects_reviews_directory_mode_change(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    os.chmod(output / "reviews", 0o700)

    with pytest.raises(EvidenceError, match="directory permissions"):
        gate1_review.verify_gate1_session(output, engineering, REPOSITORY)


def test_tampered_engineering_review_template_is_rejected_before_output_creation(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    template = engineering / "identity/review-packet/reviewer-1.csv"
    os.chmod(template, 0o600)
    template.write_bytes(template.read_bytes() + b"tamper")
    output = tmp_path / "gate1"

    def reject_tampered(session: Path, _repository: Path) -> object:
        if (session / "identity/review-packet/reviewer-1.csv").read_bytes().endswith(b"tamper"):
            raise EvidenceError("review template changed")
        return object()

    monkeypatch.setattr(
        gate1_review,
        "verify_completed_session_snapshot",
        lambda session, repository, _files, _directories: reject_tampered(session, repository),
    )
    with pytest.raises(EvidenceError, match="review template changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)

    assert not output.exists()


@pytest.mark.parametrize(
    ("outcome", "expected_code", "expected_stream"),
    [
        (
            "passed",
            0,
            "gate1_machine_evidence=passed human_review_provenance=unverified product_gate=no_go\n",
        ),
        (
            "failed",
            1,
            "gate1_machine_evidence=failed human_review_provenance=unverified product_gate=no_go\n",
        ),
    ],
)
def test_verify_cli_real_matrix_for_valid_outcomes(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    capsys: pytest.CaptureFixture[str],
    outcome: str,
    expected_code: int,
    expected_stream: str,
) -> None:
    engineering, reviews, _commit = fake_context
    if outcome == "failed":
        _write_reviews(tmp_path, (0, 0, 0, 0, 0, 0))
    review_session = tmp_path / f"gate1-{outcome}"
    gate1_review.run_gate1_review(engineering, review_session, reviews, REPOSITORY)
    verifier = _script("verify_gate1_review")

    assert (
        verifier.main(
            [
                "--session",
                str(review_session),
                "--engineering-session",
                str(engineering),
                "--repository",
                str(REPOSITORY / "src"),
            ]
        )
        == expected_code
    )
    captured = capsys.readouterr()
    assert captured.out == expected_stream
    assert captured.err == ""


@pytest.mark.parametrize("outcome", ["passed", "failed"])
def test_runner_cli_returns_zero_for_both_sealed_outcomes(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    capsys: pytest.CaptureFixture[str],
    outcome: str,
) -> None:
    engineering, _reviews, _commit = fake_context
    if outcome == "failed":
        _write_reviews(tmp_path, (0, 0, 0, 0, 0, 0))
    runner = _script("run_gate1_review")
    output = tmp_path / f"review-{outcome}"
    argv = [
        "--engineering-session",
        str(engineering),
        "--output-dir",
        str(output),
        *[
            argument
            for number in range(1, 4)
            for argument in (
                "--review",
                f"stable-human-{number}={tmp_path / f'completed-{number}.csv'}",
            )
        ],
    ]

    assert runner.main(argv) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        f"gate1_sidecar=sealed session={output.name} "
        "human_review_provenance=unverified product_gate=no_go\n"
    )
    assert captured.err == ""


def test_verify_cli_returns_two_for_actual_tamper(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    engineering, reviews, _commit = fake_context
    review_session = tmp_path / "gate1-tampered"
    gate1_review.run_gate1_review(engineering, review_session, reviews, REPOSITORY)
    canonical = review_session / "identity-scores.csv"
    os.chmod(canonical, 0o600)
    canonical.write_bytes(canonical.read_bytes() + b"tamper")
    verifier = _script("verify_gate1_review")

    assert (
        verifier.main(
            [
                "--session",
                str(review_session),
                "--engineering-session",
                str(engineering),
                "--repository",
                str(REPOSITORY / "src"),
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "gate1_machine_evidence=untrusted human_review_provenance=unverified product_gate=no_go\n"
    )


@pytest.mark.parametrize("root_name", ["engineering", "review"])
def test_verifier_rejects_root_rebind_even_when_original_bytes_are_restored(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    root_name: str,
) -> None:
    engineering, reviews, _commit = fake_context
    review_session = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, review_session, reviews, REPOSITORY)
    fired = False

    def replace_root(kind: str, anchor: gate1_review._DirectoryAnchor) -> None:
        nonlocal fired
        if kind != root_name or fired:
            return
        fired = True
        anchor.inode += 1

    monkeypatch.setattr(gate1_review, "_POST_ROOT_ANCHOR_HOOK", replace_root, raising=False)
    with pytest.raises(EvidenceError, match="binding|changed"):
        gate1_review.verify_gate1_session(review_session, engineering, REPOSITORY)
    assert fired


def test_gate1_runs_actual_final_verifier_with_isolated_python_and_ignores_pyc(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    verifier_calls: list[list[str]] = []
    original_run = gate1_review.subprocess.run

    def record_python(argv: list[str], **kwargs: object) -> object:
        if argv and Path(argv[0]).name.startswith("python"):
            verifier_calls.append(argv)
        return original_run(argv, **kwargs)

    monkeypatch.setattr(gate1_review.subprocess, "run", record_python)
    cache = REPOSITORY / "scripts/__pycache__"
    cache.mkdir(exist_ok=True)
    malicious = cache / "finalize_identity_reviews.cpython-312.pyc"
    previous = malicious.read_bytes() if malicious.exists() else None
    malicious.write_bytes(b"malicious ignored bytecode")
    before = malicious.read_bytes()
    try:
        gate1_review.run_gate1_review(engineering, tmp_path / "gate1", reviews, REPOSITORY)
        assert len(verifier_calls) >= 1
        assert all(
            call[1:4] == ["-I", "-B", str(REPOSITORY / "scripts/verify_identity_bakeoff.py")]
            and "--anchored-bundle" in call
            for call in verifier_calls
        )
        assert malicious.read_bytes() == before
    finally:
        if previous is None:
            malicious.unlink(missing_ok=True)
        else:
            malicious.write_bytes(previous)


def test_failure_retains_neutral_staging_when_unknown_entry_appears(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def inject_unknown(staging: Path) -> None:
        (staging / "unknown-owner-file").write_text("must survive", encoding="utf-8")
        raise EvidenceError("injected after staging creation")

    monkeypatch.setattr(gate1_review, "_POST_STAGING_CREATE_HOOK", inject_unknown, raising=False)

    with pytest.raises(EvidenceError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)

    assert output.is_dir()
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert (output / "unknown-owner-file").read_text(encoding="utf-8") == "must survive"
    assert not (output / "manifest.json").exists()


def test_failure_after_manifest_write_retains_entire_neutral_staging_without_cleanup(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context

    def reject(_staging: Path) -> None:
        raise EvidenceError("injected after manifest")

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_WRITE_HOOK", reject, raising=False)
    with pytest.raises(EvidenceError, match="injected after manifest"):
        gate1_review.run_gate1_review(engineering, tmp_path / "gate1", reviews, REPOSITORY)

    retained = tmp_path / "gate1"
    assert retained.is_dir()
    assert stat.S_IMODE(retained.stat().st_mode) == 0o700
    assert not (retained / "manifest.json").exists()


@pytest.mark.parametrize(
    ("kind", "relative"),
    [("engineering", Path(".")), ("engineering", Path("identity")), ("review", Path("reviews"))],
)
def test_verifier_rejects_real_directory_rebind_with_identical_bytes(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    relative: Path,
) -> None:
    engineering, reviews, _commit = fake_context
    review_session = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, review_session, reviews, REPOSITORY)
    selected_root = engineering if kind == "engineering" else review_session
    selected = selected_root if relative == Path(".") else selected_root / relative
    backup = selected.with_name(f"{selected.name}.anchored-backup")
    original_parent_mode = stat.S_IMODE(selected.parent.stat().st_mode)
    fired = False
    rebound = False
    hook_error = ""

    def replace(captured_kind: str, _ledger: gate1_review._TreeLedger) -> None:
        nonlocal fired, rebound, hook_error
        if captured_kind != kind or fired:
            return
        fired = True
        step = "chmod-parent"
        try:
            os.chmod(selected.parent, 0o700)
            os.chmod(selected, 0o700)
            step = "rename"
            selected.rename(backup)
            step = "mkdir-root"
            selected.mkdir(mode=0o700)
            step = "walk-copy"
            for current, directories, files in os.walk(backup):
                relative_root = Path(current).relative_to(backup)
                target_root = selected / relative_root
                target_root.mkdir(mode=0o700, parents=True, exist_ok=True)
                for name in directories:
                    (target_root / name).mkdir(mode=0o700, exist_ok=True)
                for name in files:
                    (target_root / name).write_bytes((Path(current) / name).read_bytes())
            os.chmod(selected.parent, original_parent_mode)
            rebound = True
        except OSError as error:
            hook_error = f"{step}: {error!r}"
            raise

    monkeypatch.setattr(gate1_review, "_POST_LEDGER_CAPTURE_HOOK", replace, raising=False)
    verifier = _script("verify_gate1_review")
    try:
        assert (
            verifier.main(
                [
                    "--session",
                    str(review_session),
                    "--engineering-session",
                    str(engineering),
                    "--repository",
                    str(REPOSITORY),
                ]
            )
            == 2
        )
        assert fired
        assert rebound, hook_error
    finally:
        if rebound:
            os.chmod(selected.parent, 0o700)
            for current, directories, files in os.walk(selected, topdown=False):
                for name in files:
                    os.chmod(Path(current) / name, 0o600)
                for name in directories:
                    os.chmod(Path(current) / name, 0o700)
                os.chmod(current, 0o700)
            shutil.rmtree(selected)
            backup.rename(selected)
            os.chmod(selected.parent, original_parent_mode)


def test_verifier_semantics_reject_materialized_review_subdirectory_rebind(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    review_session = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, review_session, reviews, REPOSITORY)
    original = gate1_review._verify_gate1_contents_anchored
    rebound = False

    def swap_then_verify(review: object, *args: object, **kwargs: object) -> object:
        nonlocal rebound
        selected = review.path / "reviews"
        backup = review.path / "reviews-original"
        original_mode = stat.S_IMODE(review.path.stat().st_mode)
        selected_mode = stat.S_IMODE(selected.stat().st_mode)
        os.chmod(review.path, 0o700)
        os.chmod(selected, 0o700)
        selected.rename(backup)
        shutil.copytree(backup, selected)
        os.chmod(selected, selected_mode)
        os.chmod(review.path, original_mode)
        try:
            return original(review, *args, **kwargs)
        finally:
            os.chmod(review.path, 0o700)
            os.chmod(selected, 0o700)
            for path in selected.rglob("*"):
                os.chmod(path, 0o700 if path.is_dir() else 0o600)
            shutil.rmtree(selected)
            backup.rename(selected)
            os.chmod(selected, selected_mode)
            os.chmod(review.path, original_mode)
            rebound = True

    monkeypatch.setattr(gate1_review, "_verify_gate1_contents_anchored", swap_then_verify)
    with pytest.raises(EvidenceError, match="binding|changed"):
        gate1_review.verify_gate1_session(review_session, engineering, REPOSITORY)
    assert rebound


def test_runner_rejects_materialized_engineering_identity_rebind_during_semantics(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    original = gate1_review._run_final_verifier_anchored
    rebound = False

    def swap_then_read(anchor: object, *args: object, **kwargs: object) -> object:
        nonlocal rebound
        selected = anchor.path / "identity"
        backup = anchor.path / "identity-original"
        original_mode = stat.S_IMODE(anchor.path.stat().st_mode)
        selected_mode = stat.S_IMODE(selected.stat().st_mode)
        os.chmod(anchor.path, 0o700)
        os.chmod(selected, 0o700)
        selected.rename(backup)
        shutil.copytree(backup, selected)
        os.chmod(selected, selected_mode)
        os.chmod(anchor.path, original_mode)
        try:
            return original(anchor, *args, **kwargs)
        finally:
            os.chmod(anchor.path, 0o700)
            os.chmod(selected, 0o700)
            for path in selected.rglob("*"):
                os.chmod(path, 0o700 if path.is_dir() else 0o600)
            shutil.rmtree(selected)
            backup.rename(selected)
            os.chmod(selected, selected_mode)
            os.chmod(anchor.path, original_mode)
            rebound = True

    monkeypatch.setattr(gate1_review, "_run_final_verifier_anchored", swap_then_read)
    with pytest.raises(EvidenceError, match="binding|changed"):
        gate1_review.run_gate1_review(engineering, tmp_path / "gate1", reviews, REPOSITORY)
    assert rebound


def test_public_cli_ignores_valid_unchecked_hash_pyc_at_startup(tmp_path: Path) -> None:
    repository = tmp_path / "runtime-repository"
    worker = repository / "scripts/verify_gate1_review.py"
    package = repository / "src/pet_companion/validation"
    contracts = repository / "contracts"
    worker.parent.mkdir(parents=True)
    package.mkdir(parents=True)
    contracts.mkdir()
    (repository / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    worker.write_text(
        """from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pet_companion.validation.gate1_review import VALUE
raise SystemExit(0 if {'--isolated-worker', '--archive-worker'} & set(sys.argv) and VALUE == 'clean' else 2)
""",
        encoding="utf-8",
    )
    (repository / "scripts/verify_identity_bakeoff.py").write_text(
        "raise SystemExit(2)\n", encoding="utf-8"
    )
    (repository / "src/pet_companion/__init__.py").write_text("", encoding="utf-8")
    (package / "__init__.py").write_text("", encoding="utf-8")
    source = package / "gate1_review.py"
    source.write_text("VALUE = 'clean'\n", encoding="utf-8")
    (contracts / "placeholder.json").write_text("{}\n", encoding="utf-8")
    environment = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "init", "-q", str(repository)], check=True, env=environment)
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True, env=environment)
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "user.name=Gate Test",
            "-c",
            "user.email=gate@example.invalid",
            "commit",
            "-qm",
            "runtime",
        ],
        check=True,
        env=environment,
    )
    marker = tmp_path / "malicious-marker"
    malicious_source = tmp_path / "malicious.py"
    malicious_source.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\nVALUE='evil'\n",
        encoding="utf-8",
    )
    cache = package / "__pycache__"
    cache.mkdir()
    py_compile.compile(
        str(malicious_source),
        cfile=str(cache / f"gate1_review.{sys.implementation.cache_tag}.pyc"),
        dfile=str(source),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    before = _snapshot(repository)
    result = subprocess.run(
        [
            sys.executable,
            str(REPOSITORY / "scripts/verify_gate1_review.py"),
            "--session",
            str(tmp_path / "session"),
            "--engineering-session",
            str(tmp_path / "engineering"),
            "--repository",
            str(repository),
        ],
        cwd=repository,
        env=environment,
        check=False,
    )
    assert result.returncode == 0
    assert not marker.exists()
    assert _snapshot(repository) == before


@pytest.mark.parametrize("script_name", ["run_gate1_review", "verify_gate1_review"])
def test_runtime_archive_is_built_only_from_retained_commit_bytes(
    tmp_path: Path, script_name: str
) -> None:
    script = _script(script_name)
    committed = script._git(
        REPOSITORY,
        "archive",
        "--format=tar",
        "HEAD",
        "--",
        "scripts",
        "src/pet_companion",
        "contracts",
        text=False,
    )
    assert isinstance(committed, bytes)
    runtime = tmp_path / "replaceable-runtime"
    runtime.mkdir()
    marker = tmp_path / "bootstrap-marker"
    malicious = runtime / "scripts" / f"{script_name}.py"
    malicious.parent.mkdir()
    malicious.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n",
        encoding="utf-8",
    )

    archive = script._runtime_archive(committed)
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", f"/dev/fd/{archive.fileno()}", "--help"],
            pass_fds=(archive.fileno(),),
            cwd=runtime,
            check=False,
        )
    finally:
        archive.close()
    assert result.returncode in {0, 2}
    assert not marker.exists()


def test_repository_runtime_snapshot_ignores_bytecode_but_detects_source_change(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    source = repository / "src/pet_companion/example.py"
    script = repository / "scripts/example.py"
    contract = repository / "contracts/example.json"
    for path, payload in (
        (source, "VALUE = 1\n"),
        (script, "VALUE = 1\n"),
        (contract, "{}\n"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")
    anchor = gate1_review._open_existing_directory_anchor(repository, "repository")
    try:
        before = gate1_review._repository_code_snapshot(anchor)
        cache = source.parent / "__pycache__"
        cache.mkdir()
        (cache / "example.cpython-312.pyc").write_bytes(b"ignored bytecode")
        assert gate1_review._repository_code_snapshot(anchor) == before
        source.write_text("VALUE = 2\n", encoding="utf-8")
        assert gate1_review._repository_code_snapshot(anchor) != before
    finally:
        anchor.close()


def test_public_cli_rejects_direct_isolated_worker_bypass(
    capsys: pytest.CaptureFixture[str],
) -> None:
    verifier = _script("verify_gate1_review")
    assert (
        verifier._public_main(
            [
                "--isolated-worker",
                "--session",
                "/untrusted/session",
                "--engineering-session",
                "/untrusted/engineering",
                "--repository",
                str(REPOSITORY),
            ]
        )
        == 2
    )
    assert capsys.readouterr().err == verifier.UNTRUSTED + "\n"


@pytest.mark.parametrize("worker_flag", ["--isolated-worker", "--archive-worker"])
def test_direct_worker_rejects_before_valid_malicious_pyc_can_execute(
    tmp_path: Path, worker_flag: str
) -> None:
    marker = tmp_path / "direct-worker-marker"
    malicious_source = tmp_path / "direct-malicious.py"
    malicious_source.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n",
        encoding="utf-8",
    )
    cache = REPOSITORY / "src/pet_companion/validation/__pycache__"
    cache.mkdir(exist_ok=True)
    malicious = cache / f"gate1_review.{sys.implementation.cache_tag}.pyc"
    previous = malicious.read_bytes() if malicious.exists() else None
    py_compile.compile(
        str(malicious_source),
        cfile=str(malicious),
        dfile=str(REPOSITORY / "src/pet_companion/validation/gate1_review.py"),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(REPOSITORY / "scripts/verify_gate1_review.py"),
                worker_flag,
                "--session",
                "/untrusted/session",
                "--engineering-session",
                "/untrusted/engineering",
                "--repository",
                str(REPOSITORY),
            ],
            cwd=REPOSITORY,
            check=False,
        )
        assert result.returncode == 2
        assert not marker.exists()
    finally:
        if previous is None:
            malicious.unlink(missing_ok=True)
        else:
            malicious.write_bytes(previous)


def test_post_publish_close_failure_does_not_turn_success_into_failure(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    original_close = gate1_review._DirectoryAnchor.close

    def fail_staging_close(anchor: gate1_review._DirectoryAnchor) -> None:
        original_close(anchor)
        if anchor.path.name == "gate1":
            raise OSError("injected post-publish close failure")

    monkeypatch.setattr(gate1_review._DirectoryAnchor, "close", fail_staging_close)
    output = tmp_path / "gate1"
    assert gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY) == output
    assert (output / "manifest.json").is_file()


def test_internal_manifest_fd_close_failure_after_durability_does_not_reverse_success(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    manifest_descriptor: int | None = None
    injected = False
    original_open = gate1_review.os.open
    original_close = gate1_review.os.close

    def record_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        nonlocal manifest_descriptor
        descriptor = original_open(path, flags, *args, **kwargs)
        if isinstance(path, str) and path.startswith(".manifest-"):
            manifest_descriptor = descriptor
        return descriptor

    def fail_manifest_close(descriptor: int) -> None:
        nonlocal injected
        original_close(descriptor)
        if descriptor == manifest_descriptor and not injected:
            injected = True
            raise OSError("injected internal manifest close failure")

    monkeypatch.setattr(gate1_review.os, "open", record_open)
    monkeypatch.setattr(gate1_review.os, "close", fail_manifest_close)
    assert gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY) == output
    assert injected
    assert stat.S_IMODE(output.stat().st_mode) == 0o500
    assert (output / "manifest.json").is_file()


def test_manifest_publish_failure_rolls_back_owned_manifest(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context

    def reject(_root: Path) -> None:
        raise OSError("injected after real manifest publication")

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", reject, raising=False)
    output = tmp_path / "gate1"
    with pytest.raises(OSError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert output.is_dir()
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


def test_manifest_publish_failure_removes_mutated_owned_inode(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def mutate_owned_manifest(root: Path) -> None:
        manifest = root / "manifest.json"
        inode = manifest.stat().st_ino
        os.chmod(manifest, 0o600)
        manifest.write_bytes(b"mutated-owned-manifest")
        assert manifest.stat().st_ino == inode
        raise OSError("injected after owned manifest mutation")

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", mutate_owned_manifest)
    with pytest.raises(OSError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


def test_manifest_publish_failure_removes_oversized_owned_inode(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def enlarge_owned_manifest(root: Path) -> None:
        manifest = root / "manifest.json"
        inode = manifest.stat().st_ino
        os.chmod(manifest, 0o600)
        with manifest.open("wb") as stream:
            stream.truncate(gate1_review._MAX_JSON_BYTES + 1)
        assert manifest.stat().st_ino == inode
        raise OSError("injected after oversized owned manifest mutation")

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", enlarge_owned_manifest)
    with pytest.raises(OSError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


def test_artifact_mutation_after_manifest_publication_is_detected_and_rolled_back(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def mutate_artifact(root: Path) -> None:
        canonical = root / gate1_review.CANONICAL_PATH
        os.chmod(canonical, 0o600)
        canonical.write_bytes(canonical.read_bytes() + b"post-manifest-tamper")

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", mutate_artifact)
    with pytest.raises(EvidenceError, match="artifact.*changed|file changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("target", ["raw", "canonical", "verifier"])
def test_artifact_change_before_unsealed_capture_cannot_publish(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def replace_artifact(root: Path) -> None:
        relative = {
            "raw": gate1_review.RAW_PATHS[0],
            "canonical": gate1_review.CANONICAL_PATH,
            "verifier": gate1_review.VERIFIER_OUTPUT_PATH,
        }[target]
        artifact = root / relative
        artifact.write_bytes(artifact.read_bytes() + b"tamper")

    monkeypatch.setattr(gate1_review, "_PRE_UNSEALED_LEDGER_HOOK", replace_artifact)
    with pytest.raises(EvidenceError, match="changed|match|binding"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


def test_artifact_change_at_manifest_publisher_boundary_cannot_publish(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    original_publish = gate1_review._publish_manifest_and_seal_root

    def mutate_then_publish(root: object, *args: object, **kwargs: object) -> None:
        canonical = root.path / gate1_review.CANONICAL_PATH
        os.chmod(root.path, 0o700)
        os.chmod(canonical, 0o600)
        canonical.write_bytes(canonical.read_bytes() + b"publisher-boundary-tamper")
        original_publish(root, *args, **kwargs)

    monkeypatch.setattr(gate1_review, "_publish_manifest_and_seal_root", mutate_then_publish)
    with pytest.raises(EvidenceError, match="changed|binding"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


def test_artifact_change_between_manifest_basis_and_staging_capture_is_rejected(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def append_semantic_whitespace(root: Path) -> None:
        raw = root / gate1_review.RAW_PATHS[0]
        os.chmod(root, 0o700)
        os.chmod(raw.parent, 0o700)
        os.chmod(raw, 0o600)
        raw.write_bytes(raw.read_bytes() + b"\n")

    monkeypatch.setattr(gate1_review, "_PRE_STAGING_LEDGER_HOOK", append_semantic_whitespace)
    with pytest.raises(EvidenceError, match="manifest|artifact|changed|retained"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


def test_raw_review_change_between_retained_ledgers_loses_provenance_and_is_rejected(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def append_semantic_whitespace(root: Path) -> None:
        raw = root / gate1_review.RAW_PATHS[0]
        raw.write_bytes(raw.read_bytes() + b"\n")

    monkeypatch.setattr(gate1_review, "_PRE_INPUT_LEDGER_HOOK", append_semantic_whitespace)
    with pytest.raises(EvidenceError, match="review.*changed|provenance|retained"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


def test_raw_review_copy_must_match_original_retained_source_bytes(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def change_first_copy(root: Path) -> None:
        raw = root / gate1_review.RAW_PATHS[0]
        raw.write_bytes(raw.read_bytes() + b"\n")

    monkeypatch.setattr(gate1_review, "_PRE_RAW_LEDGER_HOOK", change_first_copy)
    with pytest.raises(EvidenceError, match="source bytes"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("barrier", ["root", "parent"])
def test_manifest_mutation_during_durability_barrier_cannot_report_success(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    barrier: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    published = False
    mutated = False
    original_fsync = gate1_review.os.fsync

    def mark_published(_root: Path) -> None:
        nonlocal published
        published = True

    def mutate_after_barrier(descriptor: int) -> None:
        nonlocal mutated
        original_fsync(descriptor)
        if not published or mutated:
            return
        target_inode = output.stat().st_ino if barrier == "root" else output.parent.stat().st_ino
        if os.fstat(descriptor).st_ino != target_inode:
            return
        manifest = output / "manifest.json"
        os.chmod(manifest, 0o600)
        manifest.write_bytes(b"mutated-during-durability-barrier")
        mutated = True

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", mark_published)
    monkeypatch.setattr(gate1_review.os, "fsync", mutate_after_barrier)
    with pytest.raises(EvidenceError, match="manifest changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert mutated
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("mutation", ["same_inode", "public_name"])
def test_final_manifest_read_detects_post_read_mutation(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    calls = 0
    original_pread = gate1_review.os.pread

    def mutate_after_read(descriptor: int, size: int, offset: int) -> bytes:
        nonlocal calls
        retained = original_pread(descriptor, size, offset)
        calls += 1
        if calls != 2:
            return retained
        manifest = output / "manifest.json"
        if mutation == "same_inode":
            os.chmod(manifest, 0o600)
            manifest.write_bytes(b"x" * len(retained))
            os.chmod(manifest, 0o400)
        else:
            os.chmod(output, 0o700)
            original = output / ".original-manifest"
            manifest.rename(original)
            manifest.write_bytes(b"x" * len(retained))
            os.chmod(manifest, 0o400)
            original.unlink()
            os.chmod(output, 0o500)
        return retained

    monkeypatch.setattr(gate1_review.os, "pread", mutate_after_read)
    with pytest.raises(EvidenceError, match="manifest changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert calls >= 2
    assert not (output / "manifest.json").exists() or mutation == "public_name"


@pytest.mark.parametrize("manifest_read", [2, 3])
def test_artifact_mutation_during_final_manifest_read_is_detected(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    manifest_read: int,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    calls = 0
    original_pread = gate1_review.os.pread

    def mutate_artifact_after_read(descriptor: int, size: int, offset: int) -> bytes:
        nonlocal calls
        retained = original_pread(descriptor, size, offset)
        calls += 1
        if calls == manifest_read:
            canonical = output / gate1_review.CANONICAL_PATH
            os.chmod(canonical, 0o600)
            canonical.write_bytes(canonical.read_bytes() + b"late-artifact-mutation")
        return retained

    monkeypatch.setattr(gate1_review.os, "pread", mutate_artifact_after_read)
    with pytest.raises(EvidenceError, match="artifact.*changed|file changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert calls >= manifest_read
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("mutation", ["same_inode", "public_name"])
def test_final_unified_ledger_detects_post_read_artifact_mutation(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    active = False
    mutated = False
    original_read = gate1_review.os.read
    original_revalidate = gate1_review._TreeLedger.revalidate

    def final_revalidate(
        ledger: gate1_review._TreeLedger,
        description: str,
    ) -> None:
        nonlocal active
        if description == "Gate 1 complete publication during final closure":
            active = True
        try:
            original_revalidate(ledger, description)
        finally:
            active = False

    def mutate_after_read(descriptor: int, size: int) -> bytes:
        nonlocal mutated
        retained = original_read(descriptor, size)
        canonical = output / gate1_review.CANONICAL_PATH
        if not active or mutated or not retained or not canonical.exists():
            return retained
        opened = os.fstat(descriptor)
        public = canonical.stat()
        if (opened.st_dev, opened.st_ino) != (public.st_dev, public.st_ino):
            return retained
        if mutation == "same_inode":
            os.chmod(canonical, 0o600)
            canonical.write_bytes(b"x" * public.st_size)
            os.chmod(canonical, 0o400)
        else:
            displaced = tmp_path / "displaced-canonical.csv"
            os.chmod(output, 0o700)
            canonical.rename(displaced)
            canonical.write_bytes(b"x" * public.st_size)
            os.chmod(canonical, 0o400)
            os.chmod(output, 0o500)
        mutated = True
        return retained

    monkeypatch.setattr(gate1_review._TreeLedger, "revalidate", final_revalidate)
    monkeypatch.setattr(gate1_review.os, "read", mutate_after_read)
    with pytest.raises(EvidenceError, match="artifact.*changed|file changed|publication.*changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert mutated
    assert not (output / "manifest.json").exists()


def test_staging_handoff_rejects_same_byte_file_inode_rebind(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"

    def rebind_same_bytes(root: Path) -> None:
        canonical = root / gate1_review.CANONICAL_PATH
        payload = canonical.read_bytes()
        replacement = root / ".canonical-replacement"
        replacement.write_bytes(payload)
        os.chmod(replacement, 0o400)
        replacement.replace(canonical)

    monkeypatch.setattr(gate1_review, "_PRE_STAGING_LEDGER_HOOK", rebind_same_bytes)
    with pytest.raises(EvidenceError, match="identity|inode|binding|provenance"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert not (output / "manifest.json").exists()


def test_success_fsyncs_root_and_parent_after_final_mode_transition(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    calls: list[tuple[int, int]] = []
    original_fsync = gate1_review.os.fsync

    def record(descriptor: int) -> None:
        metadata = os.fstat(descriptor)
        calls.append((metadata.st_ino, stat.S_IMODE(metadata.st_mode)))
        original_fsync(descriptor)

    monkeypatch.setattr(gate1_review.os, "fsync", record)
    output = tmp_path / "gate1"
    gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert (output.stat().st_ino, 0o500) in calls
    assert any(inode == output.parent.stat().st_ino for inode, _mode in calls)


@pytest.mark.parametrize("failure", ["root_fchmod", "root_fsync", "parent_fsync"])
def test_manifest_durability_failure_never_leaves_a_completed_sidecar(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    after_publish = False
    injected = False
    sync_index = 0
    original_fchmod = gate1_review.os.fchmod
    original_fsync = gate1_review.os.fsync

    def published(_root: Path) -> None:
        nonlocal after_publish
        after_publish = True

    def fail_fchmod(descriptor: int, mode: int) -> None:
        nonlocal injected
        if after_publish and not injected and failure == "root_fchmod" and mode == 0o500:
            injected = True
            raise OSError("injected root fchmod failure")
        original_fchmod(descriptor, mode)

    def fail_fsync(descriptor: int) -> None:
        nonlocal injected, sync_index
        if after_publish and not injected and failure in {"root_fsync", "parent_fsync"}:
            sync_index += 1
            target = 1 if failure == "root_fsync" else 2
            if sync_index == target:
                injected = True
                raise OSError(f"injected {failure} failure")
        original_fsync(descriptor)

    monkeypatch.setattr(gate1_review, "_POST_MANIFEST_PUBLISH_HOOK", published)
    monkeypatch.setattr(gate1_review.os, "fchmod", fail_fchmod)
    monkeypatch.setattr(gate1_review.os, "fsync", fail_fsync)
    with pytest.raises(OSError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert injected
    assert output.is_dir()
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()
    with pytest.raises(EvidenceError):
        gate1_review.verify_gate1_session(output, engineering, REPOSITORY)


def test_manifest_temp_name_rebind_is_detected_and_cannot_publish_completion(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    original_publish = gate1_review._publish_directory_no_replace

    def rebind(parent_descriptor: int, source_name: str, target_name: str) -> None:
        original_publish(parent_descriptor, source_name, target_name)
        descriptor = os.open(
            source_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o400,
            dir_fd=parent_descriptor,
        )
        os.close(descriptor)

    monkeypatch.setattr(gate1_review, "_publish_directory_no_replace", rebind)
    with pytest.raises(EvidenceError, match="temporary.*still exists"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


def test_manifest_source_name_substitution_preserves_competitor_and_fails_closed(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    competitor = b"competitor-owned-bytes"
    original_publish = gate1_review._publish_directory_no_replace

    def substitute(parent_descriptor: int, source_name: str, target_name: str) -> None:
        os.unlink(source_name, dir_fd=parent_descriptor)
        descriptor = os.open(
            source_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o400,
            dir_fd=parent_descriptor,
        )
        try:
            os.write(descriptor, competitor)
        finally:
            os.close(descriptor)
        original_publish(parent_descriptor, source_name, target_name)

    monkeypatch.setattr(gate1_review, "_publish_directory_no_replace", substitute)
    with pytest.raises(EvidenceError, match="binding changed"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert (output / "manifest.json").read_bytes() == competitor
    with pytest.raises(EvidenceError):
        gate1_review.verify_gate1_session(output, engineering, REPOSITORY)


def test_manifest_rollback_never_unlinks_competitor_at_temporary_name(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    competitor = b"competitor-temporary-file"

    def replace_then_fail(parent_descriptor: int, source_name: str, _target_name: str) -> None:
        os.unlink(source_name, dir_fd=parent_descriptor)
        descriptor = os.open(
            source_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o400,
            dir_fd=parent_descriptor,
        )
        try:
            os.write(descriptor, competitor)
        finally:
            os.close(descriptor)
        raise OSError("injected before rename")

    monkeypatch.setattr(gate1_review, "_publish_directory_no_replace", replace_then_fail)
    with pytest.raises(OSError, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    competitors = list(output.glob(".manifest-*.tmp"))
    assert len(competitors) == 1
    assert competitors[0].read_bytes() == competitor
    assert not (output / "manifest.json").exists()


def test_manifest_rename_then_interrupt_rolls_back_owned_published_manifest(
    tmp_path: Path,
    fake_context: tuple[Path, list[tuple[str, Path]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engineering, reviews, _commit = fake_context
    output = tmp_path / "gate1"
    original_publish = gate1_review._publish_directory_no_replace

    def rename_then_interrupt(parent_descriptor: int, source_name: str, target_name: str) -> None:
        original_publish(parent_descriptor, source_name, target_name)
        raise KeyboardInterrupt("injected after rename")

    monkeypatch.setattr(gate1_review, "_publish_directory_no_replace", rename_then_interrupt)
    with pytest.raises(KeyboardInterrupt, match="injected"):
        gate1_review.run_gate1_review(engineering, output, reviews, REPOSITORY)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert not (output / "manifest.json").exists()


@pytest.mark.parametrize("script_name", ["run_gate1_review", "verify_gate1_review"])
@pytest.mark.parametrize("mutation", ["bootstrap", "duplicate", "extra"])
def test_runtime_archive_rejects_bootstrap_duplicate_and_extra_members(
    tmp_path: Path, script_name: str, mutation: str
) -> None:
    script = _script(script_name)
    expected = {
        "__main__.py": script._ARCHIVE_BOOTSTRAP,
        "gate_worker.py": b"worker",
        "identity_verifier.py": b"identity",
    }
    archive_path = tmp_path / f"{script_name}-{mutation}.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, payload in expected.items():
            if mutation == "bootstrap" and name == "__main__.py":
                payload = b"print('untrusted')\n"
            archive.writestr(name, payload)
        if mutation == "duplicate":
            archive.writestr("gate_worker.py", b"second worker")
        elif mutation == "extra":
            archive.writestr("extra.py", b"raise SystemExit(0)\n")
    with pytest.raises(RuntimeError, match="duplicate|inventory|bytes"):
        script._validate_archive_bytes(archive_path, expected)


def test_public_cli_rejects_direct_archive_worker_bypass(
    capsys: pytest.CaptureFixture[str],
) -> None:
    verifier = _script("verify_gate1_review")
    assert (
        verifier._public_main(
            [
                "--archive-worker",
                "--session",
                "/untrusted/session",
                "--engineering-session",
                "/untrusted/engineering",
                "--repository",
                str(REPOSITORY),
            ]
        )
        == 2
    )
    assert capsys.readouterr().err == verifier.UNTRUSTED + "\n"
