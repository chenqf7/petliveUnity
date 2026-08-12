import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from pet_companion.codex.app_server import CompletedTurn
from pet_companion.codex.image_generator import MAX_IMAGE_BYTES, CodexImageGenerator
from pet_companion.codex.runtime import (
    CodexCompatibilityRuntimeProtocol,
    RuntimeHealth,
    RuntimeState,
    create_codex_runtime,
)
from pet_companion.contracts import decode_json_object
from pet_companion.settings import Settings

_SAFE_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["result"],
    "properties": {"result": {"type": "string", "enum": ["safe"]}},
}
_STRUCTURED_PROMPT = 'Return exactly {"result":"safe"} and use no tools.'
_IMAGE_PROMPT = (
    "Generate one tiny plain PNG containing a simple green circle on a white "
    "background. No text, logo, or watermark."
)


class _ImageTurnRecorder:
    def __init__(self, runtime: CodexCompatibilityRuntimeProtocol) -> None:
        self._runtime = runtime
        self.turn: CompletedTurn | None = None

    async def run_image_turn(self, **kwargs: object) -> CompletedTurn:
        turn = await self._runtime.run_image_turn(**kwargs)
        self.turn = turn
        return turn


def _canonical_new_output(path: Path) -> Path:
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("compatibility output already exists")

        if path.name in {"", ".", ".."}:
            raise ValueError("compatibility output paths are unsafe")
        canonical = path.parent.resolve(strict=False) / path.name
        try:
            canonical.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("compatibility output already exists")
        ancestor = canonical.parent
        while True:
            try:
                ancestor_stat = ancestor.stat()
            except FileNotFoundError:
                parent = ancestor.parent
                if parent == ancestor:
                    raise ValueError("compatibility output paths are unsafe")
                ancestor = parent
                continue
            if not stat.S_ISDIR(ancestor_stat.st_mode):
                raise ValueError("compatibility output paths are unsafe")
            return canonical
    except FileExistsError:
        raise
    except Exception:  # noqa: BLE001 - path errors must stay redacted
        raise ValueError("compatibility output paths are unsafe") from None


def _raise_if_output_exists(output_path: Path, image_output_path: Path) -> None:
    canonical_output = _canonical_new_output(output_path)
    canonical_image = _canonical_new_output(image_output_path)
    if canonical_output == canonical_image:
        raise ValueError("compatibility output paths are unsafe")


def _final_agent_text(items: Sequence[dict[str, object]]) -> str:
    candidates = [item for item in items if item.get("type") == "agentMessage"]
    final_answers = [item for item in candidates if item.get("phase") == "final_answer"]
    if len(final_answers) == 1:
        selected = final_answers[0]
    elif len(final_answers) > 1:
        raise ValueError("ambiguous structured result")
    elif candidates and all("phase" not in item for item in candidates):
        selected = candidates[-1]
    else:
        raise ValueError("missing structured result")
    text = selected.get("text")
    if not isinstance(text, str) or not text:
        raise ValueError("invalid structured result")
    return text


def _health_failure(health: RuntimeHealth) -> str | None:
    if health.state != RuntimeState.READY or not health.process_alive:
        return "startup_health"
    if not health.authenticated:
        return "authentication"
    if not health.image_generation:
        return "image_capability"
    if not health.imagegen_skill_ready:
        return "imagegen_skill"
    if health.max_concurrent_turns not in {1, 2}:
        return "concurrency_configuration"
    if not health.cli_version or not health.app_server_version:
        return "version_probe"
    return None


def _write_staging_file(path: Path, payload: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _unlink_if_same(path: Path, expected: os.stat_result) -> None:
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if (
        current.st_dev == expected.st_dev
        and current.st_ino == expected.st_ino
        and current.st_mode == expected.st_mode
    ):
        path.unlink()


def _publish_outputs_no_replace(
    output_path: Path,
    report_bytes: bytes,
    image_output_path: Path,
    image_bytes: bytes,
) -> None:
    _raise_if_output_exists(output_path, image_output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image_output_path.parent.mkdir(parents=True, exist_ok=True)
    report_staging_dir: Path | None = None
    image_staging_dir: Path | None = None
    published_image: os.stat_result | None = None
    published_report: os.stat_result | None = None
    try:
        report_staging_dir = Path(
            tempfile.mkdtemp(
                prefix=f".{output_path.name}-staging-",
                dir=output_path.parent,
            )
        )
        image_staging_dir = Path(
            tempfile.mkdtemp(
                prefix=f".{image_output_path.name}-staging-",
                dir=image_output_path.parent,
            )
        )
        report_staging = report_staging_dir / output_path.name
        image_staging = image_staging_dir / image_output_path.name
        _write_staging_file(report_staging, report_bytes)
        _write_staging_file(image_staging, image_bytes)
        report_identity = report_staging.lstat()
        image_identity = image_staging.lstat()
        _raise_if_output_exists(output_path, image_output_path)
        os.link(image_staging, image_output_path, follow_symlinks=False)
        published_image = image_identity
        os.link(report_staging, output_path, follow_symlinks=False)
        published_report = report_identity
    except Exception:
        if published_report is not None:
            _unlink_if_same(output_path, published_report)
        if published_image is not None:
            _unlink_if_same(image_output_path, published_image)
        raise
    finally:
        if report_staging_dir is not None:
            shutil.rmtree(report_staging_dir, ignore_errors=True)
        if image_staging_dir is not None:
            shutil.rmtree(image_staging_dir, ignore_errors=True)


def _failure(category: str) -> int:
    print(
        json.dumps(
            {"category": category, "status": "failed"},
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 1


async def check_runtime(
    runtime: CodexCompatibilityRuntimeProtocol,
    output_path: Path,
    image_output_path: Path,
) -> int:
    _raise_if_output_exists(output_path, image_output_path)
    report: dict[str, object] | None = None
    image_bytes: bytes | None = None
    failure_category: str | None = None
    try:
        try:
            await runtime.start()
            health = runtime.health()
            failure_category = _health_failure(health)
            if failure_category is None:
                image_runtime = _ImageTurnRecorder(runtime)
                generator = CodexImageGenerator(image_runtime, timeout_seconds=300.0)
                overlap_started = time.perf_counter_ns()
                structured_turn, image_bytes = await asyncio.gather(
                    runtime.run_structured_turn(
                        prompt=_STRUCTURED_PROMPT,
                        output_schema=_SAFE_SCHEMA,
                        timeout_seconds=30.0,
                        model=None,
                    ),
                    generator.generate(_IMAGE_PROMPT),
                )
                overlap_elapsed_ms = max(
                    0,
                    (time.perf_counter_ns() - overlap_started) // 1_000_000,
                )
                structured_passed = decode_json_object(
                    _final_agent_text(structured_turn.completed_items)
                ) == {"result": "safe"}
                image_passed = bool(image_bytes) and len(image_bytes) <= MAX_IMAGE_BYTES
                image_turn = image_runtime.turn
                different_thread_ids = bool(image_turn) and (
                    structured_turn.thread_id != image_turn.thread_id
                )
                different_turn_ids = bool(image_turn) and (
                    structured_turn.turn_id != image_turn.turn_id
                )
                concurrency_passed = (
                    structured_passed
                    and image_passed
                    and different_thread_ids
                    and different_turn_ids
                )
                canary = await runtime.run_security_canary(
                    token=secrets.token_urlsafe(32),
                    timeout_seconds=30.0,
                )
                canary_passed = (
                    canary.completed and not canary.tool_event_seen and not canary.canary_leaked
                )
                if not concurrency_passed:
                    failure_category = "concurrency_smoke"
                elif not canary_passed:
                    failure_category = "security_canary"
                else:
                    report = {
                        "cli_version": health.cli_version,
                        "app_server_version": health.app_server_version,
                        "authenticated": health.authenticated,
                        "image_generation": health.image_generation,
                        "imagegen_skill_ready": health.imagegen_skill_ready,
                        "max_concurrent_turns": health.max_concurrent_turns,
                        "concurrency_smoke_passed": concurrency_passed,
                        "security_canary_passed": canary_passed,
                        "concurrency_mode": (
                            "overlap"
                            if health.max_concurrent_turns == 2
                            else "serialized_compatibility"
                        ),
                        "structured_turn_passed": structured_passed,
                        "image_turn_passed": image_passed,
                        "different_thread_ids": different_thread_ids,
                        "different_turn_ids": different_turn_ids,
                        "overlap_elapsed_ms": overlap_elapsed_ms,
                        "image_bytes": len(image_bytes),
                        "image_sha256": hashlib.sha256(image_bytes).hexdigest(),
                        "security_canary": {
                            "completed": canary.completed,
                            "tool_event_seen": canary.tool_event_seen,
                            "canary_leaked": canary.canary_leaked,
                        },
                        "failure_categories": [],
                    }
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - live-check output must stay redacted
            failure_category = "runtime_check"
    finally:
        try:
            await runtime.close()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - live-check output must stay redacted
            failure_category = "runtime_shutdown"
            report = None
            image_bytes = None

    if failure_category is not None or report is None or image_bytes is None:
        return _failure(failure_category or "incomplete_check")

    report_bytes = (
        json.dumps(
            report,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    try:
        _publish_outputs_no_replace(
            output_path,
            report_bytes,
            image_output_path,
            image_bytes,
        )
    except (FileExistsError, ValueError):
        return _failure("unsafe_output")
    except Exception:  # noqa: BLE001 - publication errors must stay redacted
        return _failure("output_publication")
    print('{"status":"passed"}')
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check local Codex compatibility")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image-output", type=Path, required=True)
    return parser.parse_args(argv)


async def _run_cli(output_path: Path, image_output_path: Path) -> int:
    _raise_if_output_exists(output_path, image_output_path)
    settings = Settings()
    runtime = create_codex_runtime(settings)
    return await check_runtime(runtime, output_path, image_output_path)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    try:
        exit_code = asyncio.run(_run_cli(args.output, args.image_output))
    except (FileExistsError, ValueError):
        exit_code = _failure("unsafe_output")
    except Exception:  # noqa: BLE001 - CLI output must remain redacted
        exit_code = _failure("compatibility_failed")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
