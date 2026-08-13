from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import uuid4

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

type Runner = Callable[..., subprocess.CompletedProcess[bytes]]
type DirectoryBinding = tuple[int, int]


class WheelVerificationError(ValueError):
    pass


def _directory_binding(metadata: os.stat_result) -> DirectoryBinding:
    return (metadata.st_dev, metadata.st_ino)


def _require_output_binding(output: Path, expected: DirectoryBinding) -> None:
    try:
        metadata = output.lstat()
    except OSError as error:
        raise WheelVerificationError("wheel output directory binding changed") from error
    if not stat.S_ISDIR(metadata.st_mode) or _directory_binding(metadata) != expected:
        raise WheelVerificationError("wheel output directory binding changed")


def _prepare_output_directory(path: Path) -> tuple[Path, int, DirectoryBinding]:
    candidate = path.expanduser().absolute()
    for component in (*reversed(candidate.parent.parents), candidate.parent):
        try:
            metadata = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise WheelVerificationError("cannot inspect output directory") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise WheelVerificationError("output directory is unsafe")
    try:
        candidate.mkdir(mode=0o700, parents=True)
    except FileExistsError as error:
        raise WheelVerificationError("output directory must be fresh") from error
    except OSError as error:
        raise WheelVerificationError("cannot create output directory") from error
    resolved = candidate.resolve(strict=True)
    os.chmod(resolved, 0o700)
    metadata = resolved.lstat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise WheelVerificationError("output directory is unsafe")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(resolved, flags)
        opened = os.fstat(descriptor)
    except OSError as error:
        if descriptor is not None:
            os.close(descriptor)
        raise WheelVerificationError("cannot anchor output directory") from error
    binding = _directory_binding(metadata)
    if not stat.S_ISDIR(opened.st_mode) or _directory_binding(opened) != binding:
        os.close(descriptor)
        raise WheelVerificationError("output directory binding changed")
    return resolved, descriptor, binding


def _remove_temporary_path(parent_descriptor: int, name: str) -> None:
    try:
        metadata = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(metadata.st_mode):
        os.unlink(name, dir_fd=parent_descriptor)
        return

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    child_descriptor = os.open(name, flags, dir_fd=parent_descriptor)
    first_error: OSError | WheelVerificationError | None = None
    try:
        opened = os.fstat(child_descriptor)
        expected = _directory_binding(opened)
        if expected != _directory_binding(metadata):
            raise WheelVerificationError("wheel cleanup entry binding changed")
        for child_name in os.listdir(child_descriptor):
            try:
                _remove_temporary_path(child_descriptor, os.fsdecode(child_name))
            except (OSError, WheelVerificationError) as error:
                first_error = first_error or error
        try:
            current = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
            if not stat.S_ISDIR(current.st_mode) or _directory_binding(current) != expected:
                raise WheelVerificationError("wheel cleanup entry binding changed")
        except (OSError, WheelVerificationError) as error:
            first_error = first_error or error
    finally:
        os.close(child_descriptor)
    if first_error is not None:
        raise first_error
    os.rmdir(name, dir_fd=parent_descriptor)


def _clean_output_directory(output_descriptor: int) -> None:
    cleanup_error: OSError | WheelVerificationError | None = None
    for child_name in os.listdir(output_descriptor):
        try:
            _remove_temporary_path(output_descriptor, os.fsdecode(child_name))
        except (OSError, WheelVerificationError) as error:
            cleanup_error = cleanup_error or error
    try:
        has_remaining_children = bool(os.listdir(output_descriptor))
    except OSError as error:
        cleanup_error = cleanup_error or error
        has_remaining_children = True
    if cleanup_error is not None or has_remaining_children:
        raise WheelVerificationError("cannot clean wheel verification outputs") from cleanup_error


def _fsync_directory(descriptor: int) -> None:
    metadata = os.fstat(descriptor)
    if not stat.S_ISDIR(metadata.st_mode):
        raise WheelVerificationError("wheel output directory binding changed")
    os.fsync(descriptor)


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("write made no progress")
        remaining = remaining[written:]


def _run_phase(
    runner: Runner,
    argv: list[str],
    repository: Path,
) -> tuple[int, bytes]:
    try:
        with (
            tempfile.TemporaryFile(mode="w+b") as stdout_spool,
            tempfile.TemporaryFile(mode="w+b") as stderr_spool,
        ):
            completed = runner(
                argv,
                cwd=repository,
                shell=False,
                check=False,
                stdout=stdout_spool,
                stderr=stderr_spool,
                timeout=300,
            )
            if completed.stdout is not None:
                stdout = completed.stdout
            else:
                stdout_spool.seek(0, os.SEEK_END)
                size = stdout_spool.tell()
                stdout_spool.seek(max(0, size - 4096))
                stdout = stdout_spool.read(4096)
    except (OSError, subprocess.SubprocessError) as error:
        raise WheelVerificationError("wheel verification phase failed") from error
    return completed.returncode, bytes(stdout)


def _write_summary(
    output: Path,
    output_descriptor: int,
    expected: DirectoryBinding,
) -> Path:
    encoded = (
        json.dumps(
            {"passed": True, "contracts": 5},
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )
    temporary_name = f".summary.{uuid4().hex}.tmp"
    final_name = "summary.json"
    final = output / final_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    staging_metadata: os.stat_result | None = None
    final_created = False
    try:
        _require_output_binding(output, expected)
        descriptor = os.open(temporary_name, flags, 0o600, dir_fd=output_descriptor)
        os.fchmod(descriptor, 0o600)
        _write_all(descriptor, encoded)
        os.fsync(descriptor)
        staging_metadata = os.fstat(descriptor)
        os.close(descriptor)
        descriptor = None
        _require_output_binding(output, expected)
        os.link(
            temporary_name,
            final_name,
            src_dir_fd=output_descriptor,
            dst_dir_fd=output_descriptor,
            follow_symlinks=False,
        )
        final_created = True
        os.unlink(temporary_name, dir_fd=output_descriptor)
        _fsync_directory(output_descriptor)
        _require_output_binding(output, expected)
    except (OSError, WheelVerificationError) as error:
        if final_created and staging_metadata is not None:
            try:
                final_metadata = os.stat(
                    final_name,
                    dir_fd=output_descriptor,
                    follow_symlinks=False,
                )
                if (
                    final_metadata.st_dev,
                    final_metadata.st_ino,
                    final_metadata.st_size,
                ) == (
                    staging_metadata.st_dev,
                    staging_metadata.st_ino,
                    staging_metadata.st_size,
                ):
                    os.unlink(final_name, dir_fd=output_descriptor)
                    _fsync_directory(output_descriptor)
            except FileNotFoundError:
                pass
            except (OSError, WheelVerificationError):
                pass
        raise WheelVerificationError("cannot publish wheel summary") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary_name, dir_fd=output_descriptor)
        except FileNotFoundError:
            pass
    return final


def verify_wheel_install(
    repository: Path,
    output_dir: Path,
    *,
    runner: Runner = subprocess.run,
) -> Path:
    repository_root = repository.expanduser().resolve(strict=True)
    if not repository_root.is_dir():
        raise WheelVerificationError("repository must be a directory")
    output, output_descriptor, output_binding = _prepare_output_directory(output_dir)
    dist = output / "dist"
    venv = output / "venv"
    wheel = dist / "pet_companion-0.1.0-py3-none-any.whl"
    python = venv / "bin" / "python"
    phases = (
        ["uv", "build", "--wheel", "--out-dir", os.fspath(dist)],
        ["uv", "venv", os.fspath(venv)],
        [
            "uv",
            "pip",
            "install",
            "--python",
            os.fspath(python),
            "--offline",
            os.fspath(wheel),
        ],
        [os.fspath(python), "-c", PROBE],
    )
    try:
        try:
            for index, phase in enumerate(phases):
                return_code, stdout = _run_phase(runner, phase, repository_root)
                if return_code != 0:
                    raise WheelVerificationError("wheel verification phase returned nonzero")
                if index == len(phases) - 1 and stdout != b"wheel_smoke=passed\n":
                    raise WheelVerificationError("wheel smoke probe returned an invalid summary")
        finally:
            _clean_output_directory(output_descriptor)
        return _write_summary(output, output_descriptor, output_binding)
    finally:
        os.close(output_descriptor)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify the built wheel in an isolated environment"
    )
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = subprocess.run,
) -> int:
    args = _parser().parse_args(argv)
    try:
        verify_wheel_install(args.repository, args.output_dir, runner=runner)
    except (WheelVerificationError, OSError, ValueError):
        print("wheel_verification=failed", file=os.sys.stderr)
        return 1
    print("wheel_verification=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
