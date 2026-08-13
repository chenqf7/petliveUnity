import argparse
import asyncio
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from pet_companion.behavior.codex_model import CodexIntentModel
from pet_companion.behavior.director import Director
from pet_companion.codex.runtime import (
    CodexRuntimeProtocol,
    create_codex_runtime,
)
from pet_companion.contracts import validate_action_plan
from pet_companion.settings import Settings

RUN_COUNT = 20
MAX_DEGRADED_RUNS = 2
_CONTEXT = {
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
_AVAILABLE_PROPS = {"favorite_bed"}


def _raise_if_output_exists(output_path: Path | None) -> None:
    if output_path is None:
        return
    try:
        try:
            output_path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("behavior output already exists")

        if output_path.name in {"", ".", ".."}:
            raise ValueError("behavior output path is unsafe")
        canonical = output_path.parent.resolve(strict=False) / output_path.name
        try:
            canonical.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("behavior output already exists")
        ancestor = canonical.parent
        while True:
            try:
                ancestor_stat = ancestor.stat()
            except FileNotFoundError:
                parent = ancestor.parent
                if parent == ancestor:
                    raise ValueError("behavior output path is unsafe")
                ancestor = parent
                continue
            if not stat.S_ISDIR(ancestor_stat.st_mode):
                raise ValueError("behavior output path is unsafe")
            return
    except (FileExistsError, ValueError):
        raise
    except Exception:  # noqa: BLE001 - path errors must stay redacted
        raise ValueError("behavior output path is unsafe") from None


def _canonical_digest(value: dict[str, object]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _publish_json_no_replace(output_path: Path, report: dict[str, object]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(
            prefix=f".{output_path.name}-staging-",
            dir=output_path.parent,
        )
    )
    staging_file = staging_dir / output_path.name
    try:
        serialized = (
            json.dumps(
                report,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        )
        with staging_file.open("x", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        _raise_if_output_exists(output_path)
        try:
            os.link(staging_file, output_path, follow_symlinks=False)
        except FileExistsError:
            _raise_if_output_exists(output_path)
            raise
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


async def run_bakeoff(
    runtime: CodexRuntimeProtocol,
    settings: Settings,
    output_path: Path | None,
) -> int:
    _raise_if_output_exists(output_path)
    director = Director(
        CodexIntentModel(
            runtime,
            model=settings.codex_behavior_model or None,
            timeout_seconds=settings.codex_director_timeout_seconds,
        )
    )
    results: list[dict[str, object]] = []
    try:
        await runtime.start()
        for index in range(1, RUN_COUNT + 1):
            started = time.perf_counter_ns()
            result = await director.direct(_CONTEXT, _AVAILABLE_PROPS)
            elapsed_ms = max(0, (time.perf_counter_ns() - started) // 1_000_000)
            validate_action_plan(result.plan)
            results.append(
                {
                    "index": index,
                    "elapsed_ms": elapsed_ms,
                    "degraded": result.degraded,
                    "reason": result.reason,
                    "plan_sha256": _canonical_digest(result.plan),
                }
            )
    finally:
        await runtime.close()

    degraded_runs = sum(bool(row["degraded"]) for row in results)
    report: dict[str, object] = {
        "requested_runs": RUN_COUNT,
        "completed_runs": len(results),
        "degraded_runs": degraded_runs,
        "results": results,
    }
    if output_path is not None:
        _publish_json_no_replace(output_path, report)

    passed = len(results) == RUN_COUNT and degraded_runs <= MAX_DEGRADED_RUNS
    print(
        json.dumps(
            {
                "completed_runs": len(results),
                "degraded_runs": degraded_runs,
                "requested_runs": RUN_COUNT,
                "status": "passed" if passed else "failed",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0 if passed else 1


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Codex behavior bake-off")
    parser.add_argument("--output", type=Path)
    return parser.parse_args(argv)


async def _run_cli(output_path: Path | None) -> int:
    _raise_if_output_exists(output_path)
    settings = Settings()
    runtime = create_codex_runtime(settings)
    return await run_bakeoff(runtime, settings, output_path)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    try:
        exit_code = asyncio.run(_run_cli(args.output))
    except FileExistsError:
        print('{"category":"unsafe_output","status":"failed"}')
        raise SystemExit(1) from None
    except Exception:  # noqa: BLE001 - CLI output must remain redacted
        print('{"category":"bakeoff_failed","status":"failed"}')
        raise SystemExit(1) from None
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
