import asyncio
import base64
import inspect
import os
import shutil
import stat
import traceback
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import pet_companion.codex.image_generator as image_generator_module
from pet_companion.codex.app_server import CompletedTurn
from pet_companion.codex.image_generator import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    CodexImageGenerator,
)
from pet_companion.codex.runtime import (
    CodexTurnFailed,
    CodexTurnTimeout,
    CodexUnavailable,
)

PUBLIC_ERROR = "Codex image generation failed"


def _image_bytes(
    image_format: str = "PNG",
    *,
    size: tuple[int, int] = (2, 2),
    color: tuple[int, int, int, int] = (17, 34, 51, 255),
) -> bytes:
    buffer = BytesIO()
    with Image.new("RGBA", size, color) as image:
        if image_format == "JPEG":
            image.convert("RGB").save(buffer, format=image_format)
        else:
            image.save(buffer, format=image_format)
    return buffer.getvalue()


def _item(
    image_bytes: bytes,
    *,
    saved_path: object = None,
    status: object = "completed",
    item_id: object = "image-1",
) -> dict[str, Any]:
    return {
        "id": item_id,
        "type": "imageGeneration",
        "status": status,
        "result": base64.b64encode(image_bytes).decode("ascii"),
        "savedPath": saved_path,
    }


class FakeRuntime:
    def __init__(
        self,
        responder: Callable[[Path], tuple[dict[str, Any], ...]] | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self._responder = responder or (lambda _task_dir: (_item(_image_bytes()),))
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.task_dirs: list[Path] = []

    async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
        self.calls.append(kwargs)
        task_dir = kwargs["task_dir"]
        assert isinstance(task_dir, Path)
        assert task_dir.is_absolute()
        assert task_dir.is_dir()
        self.task_dirs.append(task_dir)
        if self._error is not None:
            raise self._error
        return CompletedTurn("thread-1", "turn-1", self._responder(task_dir))


def _assert_rgba_png(data: bytes, *, expected_pixel: tuple[int, int, int, int]) -> None:
    with Image.open(BytesIO(data)) as image:
        assert image.format == "PNG"
        image.load()
        assert image.mode == "RGBA"
        assert image.getpixel((0, 0)) == expected_pixel


def _assert_public_failure(exc_info: pytest.ExceptionInfo[CodexTurnFailed]) -> None:
    assert str(exc_info.value) == PUBLIC_ERROR
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_public_api_and_limits_are_exact() -> None:
    assert MAX_IMAGE_BYTES == 32 * 1024 * 1024
    assert MAX_IMAGE_PIXELS == 16 * 1024 * 1024
    assert str(inspect.signature(CodexImageGenerator.__init__)) == (
        "(self, runtime: pet_companion.codex.runtime.CodexRuntimeProtocol, *, "
        "timeout_seconds: float, max_bytes: int = 33554432, "
        "max_pixels: int = 16777216) -> None"
    )
    assert str(inspect.signature(CodexImageGenerator.generate)) == (
        "(self, prompt: str, *, source: bytes | None = None, mime_type: str | None = None) -> bytes"
    )
    assert inspect.iscoroutinefunction(CodexImageGenerator.generate)


@pytest.mark.asyncio
async def test_text_only_generation_passes_no_local_image_and_cleans_task_dir() -> None:
    runtime = FakeRuntime()
    generator = CodexImageGenerator(runtime, timeout_seconds=12.5)

    generated = await generator.generate("draw one cat")

    _assert_rgba_png(generated, expected_pixel=(17, 34, 51, 255))
    assert len(runtime.calls) == 1
    assert runtime.calls[0]["prompt"] == "draw one cat"
    assert runtime.calls[0]["local_image"] is None
    assert runtime.calls[0]["timeout_seconds"] == 12.5
    assert not runtime.task_dirs[0].exists()


@pytest.mark.parametrize(
    ("image_format", "mime_type"),
    [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")],
)
@pytest.mark.asyncio
async def test_source_is_decoded_normalized_and_passed_as_absolute_png(
    image_format: str,
    mime_type: str,
) -> None:
    observed: list[tuple[Path, bytes]] = []

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        local_image = runtime.calls[-1]["local_image"]
        assert isinstance(local_image, Path)
        assert local_image == task_dir / "source.png"
        assert local_image.is_absolute()
        assert local_image.is_file()
        normalized = local_image.read_bytes()
        with Image.open(BytesIO(normalized)) as image:
            assert image.format == "PNG"
            image.load()
            assert image.mode == "RGBA"
        observed.append((local_image, normalized))
        return (_item(_image_bytes()),)

    runtime = FakeRuntime(respond)
    source = _image_bytes(image_format, color=(91, 82, 73, 255))

    await CodexImageGenerator(runtime, timeout_seconds=2).generate(
        "reference request",
        source=source,
        mime_type=mime_type,
    )

    assert len(observed) == 1
    assert not observed[0][0].exists()
    assert not runtime.task_dirs[0].exists()


@pytest.mark.parametrize(
    ("source", "mime_type"),
    [(b"x", None), (None, "image/png")],
)
@pytest.mark.asyncio
async def test_source_and_mime_type_must_be_supplied_together(
    source: bytes | None,
    mime_type: str | None,
) -> None:
    runtime = FakeRuntime()

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate(
            "pair secret", source=source, mime_type=mime_type
        )

    _assert_public_failure(exc_info)
    assert runtime.calls == []


@pytest.mark.parametrize(
    ("source", "mime_type", "max_bytes", "max_pixels"),
    [
        (b"not an image", "image/png", 1024, 100),
        (_image_bytes("PNG"), "image/jpeg", 1024, 100),
        (_image_bytes("PNG"), "text/plain", 1024, 100),
        (_image_bytes("PNG"), "image/png", 16, 100),
        (_image_bytes("PNG", size=(2, 1)), "image/png", 1024, 1),
    ],
    ids=["invalid-image", "mime-mismatch", "unsupported-mime", "bytes", "pixels"],
)
@pytest.mark.asyncio
async def test_invalid_or_unbounded_source_is_rejected_before_runtime(
    source: bytes,
    mime_type: str,
    max_bytes: int,
    max_pixels: int,
) -> None:
    runtime = FakeRuntime()

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(
            runtime,
            timeout_seconds=1,
            max_bytes=max_bytes,
            max_pixels=max_pixels,
        ).generate("source secret", source=source, mime_type=mime_type)

    _assert_public_failure(exc_info)
    assert runtime.calls == []


@pytest.mark.asyncio
async def test_task_directory_is_cleaned_when_runtime_or_validation_fails() -> None:
    runtime_failure = FakeRuntime(error=RuntimeError("private runtime payload"))
    with pytest.raises(CodexTurnFailed) as runtime_exc:
        await CodexImageGenerator(runtime_failure, timeout_seconds=1).generate("secret")
    _assert_public_failure(runtime_exc)
    assert not runtime_failure.task_dirs[0].exists()

    invalid_result = FakeRuntime(lambda _task_dir: ())
    with pytest.raises(CodexTurnFailed) as result_exc:
        await CodexImageGenerator(invalid_result, timeout_seconds=1).generate("secret")
    _assert_public_failure(result_exc)
    assert not invalid_result.task_dirs[0].exists()


@pytest.mark.parametrize(
    "items",
    [
        (),
        ({"id": "message-1", "type": "agentMessage", "text": "done"},),
        (_item(_image_bytes()), _item(_image_bytes(), item_id="image-2")),
    ],
    ids=["zero-items", "zero-image-items", "multiple-image-items"],
)
@pytest.mark.asyncio
async def test_exactly_one_completed_image_generation_item_is_required(
    items: tuple[dict[str, Any], ...],
) -> None:
    runtime = FakeRuntime(lambda _task_dir: items)

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate("secret prompt")

    _assert_public_failure(exc_info)


@pytest.mark.parametrize("status", [None, "failed", "interrupted", "completed ", 1])
@pytest.mark.asyncio
async def test_image_generation_item_status_must_be_exactly_completed(status: object) -> None:
    runtime = FakeRuntime(lambda _task_dir: (_item(_image_bytes(), status=status),))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate("secret prompt")

    _assert_public_failure(exc_info)


@pytest.mark.asyncio
async def test_safe_in_directory_saved_path_is_read_instead_of_base64() -> None:
    saved = _image_bytes(color=(1, 2, 3, 255))
    fallback = _image_bytes(color=(9, 8, 7, 255))

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "generated.png"
        target.write_bytes(saved)
        return (_item(fallback, saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "safe path"
    )

    _assert_rgba_png(result, expected_pixel=(1, 2, 3, 255))


@pytest.mark.asyncio
async def test_safe_saved_path_uses_nofollow_nonblocking_open_and_short_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = _image_bytes(color=(6, 7, 8, 255))
    target_holder: list[Path] = []
    target_descriptors: set[int] = set()
    observed_flags: list[int] = []
    read_calls = 0
    real_open = image_generator_module.os.open
    real_close = image_generator_module.os.close
    real_read = image_generator_module.os.read

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if target_holder and (
            (dir_fd is None and Path(path) == target_holder[0])
            or (dir_fd is not None and path == target_holder[0].name)
        ):
            target_descriptors.add(descriptor)
            observed_flags.append(flags)
        return descriptor

    def short_read(descriptor: int, count: int) -> bytes:
        nonlocal read_calls
        if descriptor in target_descriptors:
            read_calls += 1
            count = min(count, 3)
        return real_read(descriptor, count)

    def tracking_close(descriptor: int) -> None:
        target_descriptors.discard(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)
    monkeypatch.setattr(image_generator_module.os, "read", short_read)
    monkeypatch.setattr(image_generator_module.os, "close", tracking_close)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "short-read.png"
        target.write_bytes(saved)
        target_holder.append(target)
        return (_item(b"invalid fallback", saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "short reads"
    )

    _assert_rgba_png(result, expected_pixel=(6, 7, 8, 255))
    assert read_calls > 1
    assert len(observed_flags) == 1
    assert observed_flags[0] & os.O_NOFOLLOW
    assert observed_flags[0] & os.O_NONBLOCK
    if hasattr(os, "O_CLOEXEC"):
        assert observed_flags[0] & os.O_CLOEXEC


@pytest.mark.asyncio
async def test_nested_saved_path_closes_every_owned_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = _image_bytes(color=(8, 9, 10, 255))
    owned_descriptors: set[int] = set()
    real_open = image_generator_module.os.open
    real_dup = image_generator_module.os.dup
    real_close = image_generator_module.os.close

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        owned_descriptors.add(descriptor)
        return descriptor

    def tracking_dup(descriptor: int) -> int:
        duplicate = real_dup(descriptor)
        owned_descriptors.add(duplicate)
        return duplicate

    def tracking_close(descriptor: int) -> None:
        owned_descriptors.discard(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)
    monkeypatch.setattr(image_generator_module.os, "dup", tracking_dup)
    monkeypatch.setattr(image_generator_module.os, "close", tracking_close)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        nested = task_dir / "one" / "two"
        nested.mkdir(parents=True)
        target = nested / "generated.png"
        target.write_bytes(saved)
        return (_item(b"invalid fallback", saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "nested safe path"
    )

    _assert_rgba_png(result, expected_pixel=(8, 9, 10, 255))
    assert owned_descriptors == set()


@pytest.mark.asyncio
async def test_safe_saved_path_with_invalid_image_does_not_use_base64_fallback() -> None:
    fallback = _image_bytes(color=(11, 12, 13, 255))

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "invalid-generated.png"
        target.write_bytes(b"safe file but not an image")
        return (_item(fallback, saved_path=str(target)),)

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
            "safe path remains authoritative"
        )

    _assert_public_failure(exc_info)


@pytest.mark.parametrize(
    "kind",
    [
        "null",
        "relative",
        "dot-segment",
        "empty-segment",
        "symlink",
        "nonregular",
        "oversize",
    ],
)
@pytest.mark.asyncio
async def test_unsafe_saved_paths_fall_back_to_result(kind: str) -> None:
    fallback = _image_bytes(color=(21, 22, 23, 255))

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "generated.png"
        if kind == "null":
            saved_path: object = None
        elif kind == "relative":
            target.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
            saved_path = target.name
        elif kind == "dot-segment":
            target.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
            saved_path = f"{task_dir}/./{target.name}"
        elif kind == "empty-segment":
            target.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
            saved_path = f"{task_dir}//{target.name}"
        elif kind == "symlink":
            real = task_dir / "real.png"
            real.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
            target.symlink_to(real)
            saved_path = str(target)
        elif kind == "nonregular":
            target.mkdir()
            saved_path = str(target)
        else:
            target.write_bytes(b"x" * 257)
            saved_path = str(target)
        return (_item(fallback, saved_path=saved_path),)

    result = await CodexImageGenerator(
        FakeRuntime(respond), timeout_seconds=1, max_bytes=256
    ).generate("unsafe path")

    _assert_rgba_png(result, expected_pixel=(21, 22, 23, 255))


@pytest.mark.asyncio
async def test_outside_saved_path_is_never_opened_or_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "do-not-touch.png"
    outside.write_bytes(_image_bytes(color=(101, 102, 103, 255)))
    fallback = _image_bytes(color=(31, 32, 33, 255))
    real_open = image_generator_module.os.open
    opened_outside: list[Path] = []

    def guarded_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if dir_fd is None and Path(path) == outside:
            opened_outside.append(Path(path))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(image_generator_module.os, "open", guarded_open)
    runtime = FakeRuntime(lambda _task_dir: (_item(fallback, saved_path=str(outside)),))

    result = await CodexImageGenerator(runtime, timeout_seconds=1).generate("outside")

    _assert_rgba_png(result, expected_pixel=(31, 32, 33, 255))
    assert opened_outside == []
    assert outside.read_bytes() == _image_bytes(color=(101, 102, 103, 255))


@pytest.mark.asyncio
async def test_replaced_task_root_never_reads_or_deletes_external_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    external_dir = tmp_path / "EXTERNAL_SECRET_ROOT_4812"
    external_dir.mkdir()
    external = external_dir / "EXTERNAL_SECRET_IMAGE_9017.png"
    external_bytes = _image_bytes(color=(111, 112, 113, 255))
    external.write_bytes(external_bytes)
    moved_root = tmp_path / "moved-original-task-root"
    touched: list[tuple[str, Path]] = []
    real_lstat = image_generator_module.os.lstat
    real_open = image_generator_module.os.open
    real_read = image_generator_module.os.read
    external_descriptors: set[int] = set()

    def tracking_lstat(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
    ) -> os.stat_result:
        if dir_fd is None and Path(path) == external:
            touched.append(("lstat", Path(path)))
        return real_lstat(path, dir_fd=dir_fd)

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is None and Path(path) == external:
            touched.append(("open", Path(path)))
            external_descriptors.add(descriptor)
        return descriptor

    def tracking_read(descriptor: int, count: int) -> bytes:
        if descriptor in external_descriptors:
            touched.append(("read", external))
        return real_read(descriptor, count)

    monkeypatch.setattr(image_generator_module.os, "lstat", tracking_lstat)
    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)
    monkeypatch.setattr(image_generator_module.os, "read", tracking_read)

    def replace_root(task_dir: Path) -> tuple[dict[str, Any], ...]:
        task_dir.rename(moved_root)
        task_dir.symlink_to(external_dir, target_is_directory=True)
        return (
            {
                "id": "image-1",
                "type": "imageGeneration",
                "status": "completed",
                "result": "INVALID_BASE64_EXTERNAL_SECRET_5003",
                "savedPath": str(task_dir / external.name),
            },
        )

    runtime = FakeRuntime(replace_root)

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate(
            "PROMPT_SECRET_ROOT_REPLACEMENT_7721"
        )

    _assert_public_failure(exc_info)
    assert touched == []
    assert external.read_bytes() == external_bytes
    assert external_dir.is_dir()
    assert moved_root.is_dir()
    assert not runtime.task_dirs[0].exists()
    assert "EXTERNAL_SECRET" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_cancellation_survives_replaced_root_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    external_dir = tmp_path / "cancel-external-root"
    external_dir.mkdir()
    external = external_dir / "do-not-touch.png"
    external_bytes = _image_bytes(color=(121, 122, 123, 255))
    external.write_bytes(external_bytes)
    moved_root = tmp_path / "cancel-moved-original-root"
    task_root_holder: list[Path] = []
    touched: list[tuple[str, Path]] = []
    external_descriptors: set[int] = set()
    real_lstat = image_generator_module.os.lstat
    real_open = image_generator_module.os.open
    real_read = image_generator_module.os.read
    real_unlink = image_generator_module.os.unlink

    def tracking_lstat(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
    ) -> os.stat_result:
        if dir_fd is None and Path(path) == external:
            touched.append(("lstat", Path(path)))
        return real_lstat(path, dir_fd=dir_fd)

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is None and Path(path) == external:
            touched.append(("open", Path(path)))
            external_descriptors.add(descriptor)
        return descriptor

    def tracking_read(descriptor: int, count: int) -> bytes:
        if descriptor in external_descriptors:
            touched.append(("read", external))
        return real_read(descriptor, count)

    def unlink_then_report_failure(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
    ) -> None:
        real_unlink(path, dir_fd=dir_fd)
        if task_root_holder and (
            (dir_fd is None and Path(path) == task_root_holder[0])
            or (dir_fd is not None and path == task_root_holder[0].name)
        ):
            raise RuntimeError("private cleanup failure")

    monkeypatch.setattr(image_generator_module.os, "lstat", tracking_lstat)
    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)
    monkeypatch.setattr(image_generator_module.os, "read", tracking_read)
    monkeypatch.setattr(image_generator_module.os, "unlink", unlink_then_report_failure)

    class BlockingReplacementRuntime(FakeRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.started = asyncio.Event()

        async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
            task_dir = kwargs["task_dir"]
            self.calls.append(kwargs)
            self.task_dirs.append(task_dir)
            task_root_holder.append(task_dir)
            task_dir.rename(moved_root)
            task_dir.symlink_to(external_dir, target_is_directory=True)
            self.started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    runtime = BlockingReplacementRuntime()
    task = asyncio.create_task(
        CodexImageGenerator(runtime, timeout_seconds=1).generate("cancel secret")
    )
    await runtime.started.wait()
    task.cancel("caller-cancel-secret")

    with pytest.raises(asyncio.CancelledError, match="caller-cancel-secret"):
        await task
    assert touched == []
    assert external.read_bytes() == external_bytes
    assert external_dir.is_dir()
    assert moved_root.is_dir()
    assert not runtime.task_dirs[0].exists()


@pytest.mark.parametrize("outcome", ["runtime-error", "invalid-item", "success"])
@pytest.mark.asyncio
async def test_task_root_permission_changes_do_not_prevent_cleanup(outcome: str) -> None:
    generated = _image_bytes(color=(131, 132, 133, 255))
    nested_dirs: list[Path] = []

    class ChmodRuntime(FakeRuntime):
        async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
            task_dir = kwargs["task_dir"]
            self.calls.append(kwargs)
            self.task_dirs.append(task_dir)
            nested = task_dir / "read-only-directory"
            nested.mkdir()
            locked_file = nested / "read-only-file"
            locked_file.write_bytes(b"locked")
            locked_file.chmod(0)
            nested.chmod(0)
            nested_dirs.append(nested)
            task_dir.chmod(0)
            if outcome == "runtime-error":
                raise RuntimeError("private chmod runtime failure")
            if outcome == "invalid-item":
                return CompletedTurn(
                    "thread-1",
                    "turn-1",
                    (_item(generated, status="failed"),),
                )
            return CompletedTurn("thread-1", "turn-1", (_item(generated),))

    runtime = ChmodRuntime()
    generator = CodexImageGenerator(runtime, timeout_seconds=1)
    try:
        if outcome == "success":
            result = await generator.generate("chmod root")
            _assert_rgba_png(result, expected_pixel=(131, 132, 133, 255))
        else:
            with pytest.raises(CodexTurnFailed) as exc_info:
                await generator.generate("chmod root")
            _assert_public_failure(exc_info)
        assert not runtime.task_dirs[0].exists()
    finally:
        for task_dir in runtime.task_dirs:
            if os.path.lexists(task_dir):
                task_dir.chmod(stat.S_IRWXU)
                for nested in nested_dirs:
                    if os.path.lexists(nested):
                        nested.chmod(stat.S_IRWXU)
                shutil.rmtree(task_dir)


@pytest.mark.asyncio
async def test_cleanup_never_recurses_into_swapped_ordinary_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    external_dir = tmp_path / "ordinary-external-directory"
    external_dir.mkdir()
    sentinel = external_dir / "EXTERNAL_SENTINEL_1774.txt"
    sentinel.write_text("never delete this", encoding="utf-8")
    moved_root = tmp_path / "moved-anchored-root"
    task_root_holder: list[Path] = []
    swapped = False
    real_lstat = image_generator_module.os.lstat
    real_stat = image_generator_module.os.stat

    def swap_entries() -> None:
        nonlocal swapped
        if swapped:
            return
        swapped = True
        task_root = task_root_holder[0]
        task_root.rename(moved_root)
        external_dir.rename(task_root)

    def racing_lstat(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
    ) -> os.stat_result:
        result = real_lstat(path, dir_fd=dir_fd)
        if (
            task_root_holder
            and not swapped
            and dir_fd is None
            and Path(path) == task_root_holder[0]
        ):
            swap_entries()
        return result

    def racing_stat(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> os.stat_result:
        result = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        if (
            task_root_holder
            and not swapped
            and dir_fd is not None
            and path == task_root_holder[0].name
            and not follow_symlinks
        ):
            swap_entries()
        return result

    monkeypatch.setattr(image_generator_module.os, "lstat", racing_lstat)
    monkeypatch.setattr(image_generator_module.os, "stat", racing_stat)

    class InvalidRuntime(FakeRuntime):
        async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
            task_dir = kwargs["task_dir"]
            self.calls.append(kwargs)
            self.task_dirs.append(task_dir)
            task_root_holder.append(task_dir)
            return CompletedTurn("thread-1", "turn-1", ())

    runtime = InvalidRuntime()
    try:
        with pytest.raises(CodexTurnFailed) as exc_info:
            await CodexImageGenerator(runtime, timeout_seconds=1).generate("swap root")

        _assert_public_failure(exc_info)
        assert swapped
        replaced_entry = runtime.task_dirs[0]
        assert (replaced_entry / sentinel.name).read_text(encoding="utf-8") == ("never delete this")
        assert moved_root.is_dir()
        assert list(moved_root.iterdir()) == []
    finally:
        if task_root_holder and os.path.lexists(task_root_holder[0]):
            shutil.rmtree(task_root_holder[0])


@pytest.mark.asyncio
async def test_parent_directory_swap_cannot_redirect_saved_path_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    external_parent = tmp_path / "external-generated-parent"
    external_parent.mkdir()
    external_file = external_parent / "EXTERNAL_IMAGE_6119.png"
    external_bytes = _image_bytes(color=(141, 142, 143, 255))
    external_file.write_bytes(external_bytes)
    fallback = _image_bytes(color=(151, 152, 153, 255))
    candidate_holder: list[Path] = []
    swapped = False
    external_descriptors: set[int] = set()
    external_reads = 0
    real_open = image_generator_module.os.open
    real_read = image_generator_module.os.read

    def swap_parent(candidate: Path) -> None:
        nonlocal swapped
        if swapped:
            return
        swapped = True
        inside_parent = candidate.parent
        inside_parent.rename(external_parent)
        inside_parent.symlink_to(external_parent, target_is_directory=True)

    def racing_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if candidate_holder and not swapped:
            candidate = candidate_holder[0]
            if (dir_fd is None and Path(path) == candidate) or (
                dir_fd is not None and path == candidate.parent.name
            ):
                swap_parent(candidate)
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if swapped and (dir_fd is None and Path(path) == candidate_holder[0]):
            external_descriptors.add(descriptor)
        return descriptor

    def tracking_read(descriptor: int, count: int) -> bytes:
        nonlocal external_reads
        if descriptor in external_descriptors:
            external_reads += 1
        return real_read(descriptor, count)

    monkeypatch.setattr(image_generator_module.os, "open", racing_open)
    monkeypatch.setattr(image_generator_module.os, "read", tracking_read)

    def stage_external_parent(task_dir: Path) -> tuple[dict[str, Any], ...]:
        inside_parent = task_dir / "generated"
        external_parent.rename(inside_parent)
        candidate = inside_parent / external_file.name
        candidate_holder.append(candidate)
        return (_item(fallback, saved_path=str(candidate)),)

    result = await CodexImageGenerator(
        FakeRuntime(stage_external_parent), timeout_seconds=1
    ).generate("parent swap")

    assert swapped
    assert external_reads == 0
    _assert_rgba_png(result, expected_pixel=(151, 152, 153, 255))
    assert external_file.read_bytes() == external_bytes


@pytest.mark.asyncio
async def test_wrong_owner_saved_path_is_never_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback = _image_bytes(color=(41, 42, 43, 255))
    target_holder: list[Path] = []
    real_stat = image_generator_module.os.stat
    real_open = image_generator_module.os.open
    opened: list[Path] = []

    def wrong_owner_stat(
        path: os.PathLike[str] | str,
        *,
        dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> os.stat_result:
        result = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        if target_holder and (
            (dir_fd is None and Path(path) == target_holder[0])
            or (dir_fd is not None and path == target_holder[0].name)
        ):
            values = list(result)
            values[4] = os.getuid() + 1
            return os.stat_result(values)
        return result

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if target_holder and (
            (dir_fd is None and Path(path) == target_holder[0])
            or (dir_fd is not None and path == target_holder[0].name)
        ):
            opened.append(target_holder[0])
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(image_generator_module.os, "stat", wrong_owner_stat)
    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "wrong-owner.png"
        target.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
        target_holder.append(target)
        return (_item(fallback, saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate("owner")

    _assert_rgba_png(result, expected_pixel=(41, 42, 43, 255))
    assert opened == []


@pytest.mark.asyncio
async def test_changed_inode_after_lstat_falls_back_to_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback = _image_bytes(color=(51, 52, 53, 255))
    target_holder: list[Path] = []
    real_open = image_generator_module.os.open
    replaced = False

    def replacing_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal replaced
        target = target_holder[0] if target_holder else None
        targets_saved_file = target is not None and (
            (dir_fd is None and Path(path) == target)
            or (dir_fd is not None and path == target.name)
        )
        if targets_saved_file and not replaced:
            replaced = True
            assert target is not None
            old = target.with_suffix(".old")
            target.rename(old)
            target.write_bytes(_image_bytes(color=(99, 99, 99, 255)))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(image_generator_module.os, "open", replacing_open)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "changed.png"
        target.write_bytes(_image_bytes(color=(1, 1, 1, 255)))
        target_holder.append(target)
        return (_item(fallback, saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "changed inode"
    )

    assert replaced
    _assert_rgba_png(result, expected_pixel=(51, 52, 53, 255))


@pytest.mark.asyncio
async def test_file_metadata_is_rechecked_after_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback = _image_bytes(color=(56, 57, 58, 255))
    target_holder: list[Path] = []
    target_descriptors: set[int] = set()
    fstat_calls = 0
    real_open = image_generator_module.os.open
    real_close = image_generator_module.os.close
    real_fstat = image_generator_module.os.fstat

    def tracking_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if target_holder and (
            (dir_fd is None and Path(path) == target_holder[0])
            or (dir_fd is not None and path == target_holder[0].name)
        ):
            target_descriptors.add(descriptor)
        return descriptor

    def changing_fstat(descriptor: int) -> os.stat_result:
        nonlocal fstat_calls
        result = real_fstat(descriptor)
        if descriptor in target_descriptors:
            fstat_calls += 1
            if fstat_calls == 2:
                values = list(result)
                values[6] = result.st_size + 1
                return os.stat_result(values)
        return result

    def tracking_close(descriptor: int) -> None:
        target_descriptors.discard(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(image_generator_module.os, "open", tracking_open)
    monkeypatch.setattr(image_generator_module.os, "fstat", changing_fstat)
    monkeypatch.setattr(image_generator_module.os, "close", tracking_close)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "changes-after-open.png"
        target.write_bytes(_image_bytes(color=(1, 1, 1, 255)))
        target_holder.append(target)
        return (_item(fallback, saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "post-read metadata"
    )

    assert fstat_calls == 2
    _assert_rgba_png(result, expected_pixel=(56, 57, 58, 255))


@pytest.mark.asyncio
async def test_unreadable_saved_path_falls_back_to_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback = _image_bytes(color=(61, 62, 63, 255))
    target_holder: list[Path] = []
    real_open = image_generator_module.os.open
    attempts = 0

    def denied_open(
        path: os.PathLike[str] | str,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal attempts
        if target_holder and (
            (dir_fd is None and Path(path) == target_holder[0])
            or (dir_fd is not None and path == target_holder[0].name)
        ):
            attempts += 1
            raise PermissionError("private denied path")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(image_generator_module.os, "open", denied_open)

    def respond(task_dir: Path) -> tuple[dict[str, Any], ...]:
        target = task_dir / "unreadable.png"
        target.write_bytes(_image_bytes(color=(1, 1, 1, 255)))
        target_holder.append(target)
        return (_item(fallback, saved_path=str(target)),)

    result = await CodexImageGenerator(FakeRuntime(respond), timeout_seconds=1).generate(
        "unreadable"
    )

    assert attempts == 1
    _assert_rgba_png(result, expected_pixel=(61, 62, 63, 255))


@pytest.mark.asyncio
async def test_base64_encoded_length_is_bounded_before_decoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    max_bytes = 80
    limit = 4 * ((max_bytes + 2) // 3)
    encoded = False
    decoded = False

    class TrackingAscii(str):
        def encode(self, *args: object, **kwargs: object) -> bytes:
            nonlocal encoded
            encoded = True
            return super().encode(*args, **kwargs)

    result_text = TrackingAscii("A" * (limit + 1))
    real_decode = image_generator_module.base64.b64decode

    def tracking_decode(*args: object, **kwargs: object) -> bytes:
        nonlocal decoded
        decoded = True
        return real_decode(*args, **kwargs)

    monkeypatch.setattr(image_generator_module.base64, "b64decode", tracking_decode)
    runtime = FakeRuntime(
        lambda _task_dir: (
            {
                "id": "image-1",
                "type": "imageGeneration",
                "status": "completed",
                "result": result_text,
                "savedPath": None,
            },
        )
    )

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1, max_bytes=max_bytes).generate(
            "long Base64"
        )

    _assert_public_failure(exc_info)
    assert not encoded
    assert not decoded


@pytest.mark.parametrize(
    "result_value",
    ["not%base64", "", "é", None, 17],
    ids=["invalid", "empty", "non-ascii", "null", "non-string"],
)
@pytest.mark.asyncio
async def test_invalid_base64_result_is_rejected(result_value: object) -> None:
    item = {
        "id": "image-1",
        "type": "imageGeneration",
        "status": "completed",
        "result": result_value,
        "savedPath": None,
    }
    runtime = FakeRuntime(lambda _task_dir: (item,))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate("base64 secret")

    _assert_public_failure(exc_info)


@pytest.mark.asyncio
async def test_decoded_base64_size_is_rechecked() -> None:
    decoded = b"x" * 65
    runtime = FakeRuntime(
        lambda _task_dir: (
            {
                "id": "image-1",
                "type": "imageGeneration",
                "status": "completed",
                "result": base64.b64encode(decoded).decode("ascii"),
                "savedPath": None,
            },
        )
    )

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1, max_bytes=64).generate("decoded size")

    _assert_public_failure(exc_info)


@pytest.mark.asyncio
async def test_non_image_result_is_rejected() -> None:
    runtime = FakeRuntime(lambda _task_dir: (_item(b"not an image"),))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate("invalid image")

    _assert_public_failure(exc_info)


@pytest.mark.asyncio
async def test_pillow_decompression_bomb_warning_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1)
    runtime = FakeRuntime(lambda _task_dir: (_item(_image_bytes(size=(2, 1))),))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1, max_pixels=100).generate("bomb")

    _assert_public_failure(exc_info)


@pytest.mark.asyncio
async def test_explicit_decoded_pixel_limit_is_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", None)
    runtime = FakeRuntime(lambda _task_dir: (_item(_image_bytes(size=(2, 1))),))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1, max_pixels=1).generate("pixels")

    _assert_public_failure(exc_info)


@pytest.mark.parametrize("image_format", ["JPEG", "WEBP"])
@pytest.mark.asyncio
async def test_generated_jpeg_and_webp_are_returned_as_rgba_png(image_format: str) -> None:
    generated = _image_bytes(image_format, color=(71, 72, 73, 255))
    runtime = FakeRuntime(lambda _task_dir: (_item(generated),))

    result = await CodexImageGenerator(runtime, timeout_seconds=1).generate("normalize")

    expected = (71, 72, 73, 255)
    if image_format in {"JPEG", "WEBP"}:
        with Image.open(BytesIO(generated)) as source:
            expected = source.convert("RGBA").getpixel((0, 0))
    _assert_rgba_png(result, expected_pixel=expected)


@pytest.mark.asyncio
async def test_normalized_png_output_must_remain_bounded() -> None:
    generated = _image_bytes("WEBP", size=(1, 1))
    assert len(generated) < 64
    runtime = FakeRuntime(lambda _task_dir: (_item(generated),))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1, max_bytes=64).generate("output bound")

    _assert_public_failure(exc_info)


@pytest.mark.parametrize(
    "runtime_error",
    [
        CodexTurnFailed("failed with image item result=TOP_SECRET"),
        CodexTurnFailed("interrupted with image item result=TOP_SECRET"),
        CodexTurnTimeout("timeout with image item result=TOP_SECRET"),
        CodexUnavailable("unavailable with image item result=TOP_SECRET"),
    ],
    ids=["failed", "interrupted", "timeout", "unavailable"],
)
@pytest.mark.asyncio
async def test_unsuccessful_runtime_turn_fails_with_fixed_redaction(
    runtime_error: BaseException,
) -> None:
    runtime = FakeRuntime(error=runtime_error)

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate("PROMPT_SECRET")

    _assert_public_failure(exc_info)
    assert "TOP_SECRET" not in str(exc_info.value)
    assert not runtime.task_dirs[0].exists()


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_cleans_task_directory() -> None:
    class BlockingRuntime(FakeRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.started = asyncio.Event()

        async def run_image_turn(self, **kwargs: Any) -> CompletedTurn:
            self.calls.append(kwargs)
            task_dir = kwargs["task_dir"]
            self.task_dirs.append(task_dir)
            self.started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    runtime = BlockingRuntime()
    task = asyncio.create_task(CodexImageGenerator(runtime, timeout_seconds=1).generate("cancel"))
    await runtime.started.wait()
    task.cancel("caller")

    with pytest.raises(asyncio.CancelledError, match="caller"):
        await task
    assert not runtime.task_dirs[0].exists()


@pytest.mark.asyncio
async def test_public_error_never_exposes_any_untrusted_payload(tmp_path: Path) -> None:
    prompt = "PROMPT_SECRET_d924"
    base64_secret = "BASE64_SECRET_7251"
    external = tmp_path / "EXTERNAL_SECRET_4002.png"
    source = _image_bytes(color=(81, 82, 83, 255))
    complete_item = {
        "id": "ITEM_SECRET_8801",
        "type": "imageGeneration",
        "status": "failed",
        "result": base64_secret,
        "savedPath": str(external),
        "extra": {"SOURCE_SECRET": source.hex()},
    }
    runtime = FakeRuntime(lambda _task_dir: (complete_item,))

    with pytest.raises(CodexTurnFailed) as exc_info:
        await CodexImageGenerator(runtime, timeout_seconds=1).generate(
            prompt, source=source, mime_type="image/png"
        )

    message = str(exc_info.value)
    assert message == PUBLIC_ERROR
    for secret in (
        prompt,
        base64_secret,
        str(external),
        "ITEM_SECRET_8801",
        repr(complete_item),
        source.hex(),
    ):
        assert secret not in message
    rendered = "".join(
        traceback.format_exception(
            type(exc_info.value), exc_info.value, exc_info.value.__traceback__
        )
    )
    for secret in (prompt, base64_secret, str(external), source.hex()):
        assert secret not in rendered


def test_test_fixture_nonregular_mode_is_actually_nonregular(tmp_path: Path) -> None:
    directory = tmp_path / "directory"
    directory.mkdir()
    assert not stat.S_ISREG(directory.lstat().st_mode)
