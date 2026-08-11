import asyncio
import base64
import binascii
import os
import stat
import tempfile
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image

from pet_companion.codex.runtime import (
    CodexRuntimeProtocol,
    CodexTurnFailed,
)

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 16 * 1024 * 1024

_PUBLIC_ERROR = "Codex image generation failed"
_SOURCE_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
}
_GENERATED_FORMATS = frozenset(_SOURCE_FORMATS.values())
_TaskRootIdentity = tuple[int, int, int, int]


@dataclass(frozen=True)
class _TaskRoot:
    path: Path
    name: str
    parent_fd: int
    directory_fd: int
    identity: _TaskRootIdentity


class CodexImageGenerator:
    def __init__(
        self,
        runtime: CodexRuntimeProtocol,
        *,
        timeout_seconds: float,
        max_bytes: int = MAX_IMAGE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
    ) -> None:
        self._runtime = runtime
        self._timeout_seconds = timeout_seconds
        self._max_bytes = max_bytes
        self._max_pixels = max_pixels

    async def generate(
        self,
        prompt: str,
        *,
        source: bytes | None = None,
        mime_type: str | None = None,
    ) -> bytes:
        result: bytes | None = None
        failed = False
        try:
            normalized_source = self._normalize_source(source, mime_type)
            task_root = self._create_task_directory()
            try:
                local_image: Path | None = None
                if normalized_source is not None:
                    self._write_source(task_root, normalized_source)
                    local_image = task_root.path / "source.png"

                turn = await self._runtime.run_image_turn(
                    prompt=prompt,
                    task_dir=task_root.path,
                    local_image=local_image,
                    timeout_seconds=self._timeout_seconds,
                )
                image_items = [
                    item for item in turn.completed_items if item.get("type") == "imageGeneration"
                ]
                if len(image_items) != 1:
                    raise ValueError("ambiguous image generation result")
                item = image_items[0]
                if item.get("status") != "completed":
                    raise ValueError("image generation did not complete")

                generated = self._read_saved_path(item.get("savedPath"), task_root)
                if generated is None:
                    generated = self._decode_base64(item.get("result"))
                result = self._normalize_image(generated)
            finally:
                self._cleanup_and_close_task_root(task_root)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - public boundary must discard private payloads
            failed = True
        if failed:
            raise CodexTurnFailed(_PUBLIC_ERROR) from None
        assert result is not None
        return result

    def _normalize_source(
        self,
        source: bytes | None,
        mime_type: str | None,
    ) -> bytes | None:
        if (source is None) != (mime_type is None):
            raise ValueError("source and MIME type must be paired")
        if source is None:
            return None
        if not isinstance(source, bytes) or not source or len(source) > self._max_bytes:
            raise ValueError("invalid source image bytes")
        expected_format = _SOURCE_FORMATS.get(mime_type)
        if expected_format is None:
            raise ValueError("unsupported source MIME type")
        return self._normalize_image(source, expected_format=expected_format)

    def _decode_base64(self, value: object) -> bytes:
        if not isinstance(value, str) or not value:
            raise ValueError("invalid image result")
        encoded_limit = 4 * ((self._max_bytes + 2) // 3)
        if len(value) > encoded_limit:
            raise ValueError("image result is too large")
        try:
            encoded = value.encode("ascii")
        except UnicodeEncodeError as error:
            raise ValueError("invalid image result") from error
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError("invalid image result") from error
        if not decoded or len(decoded) > self._max_bytes:
            raise ValueError("invalid image result size")
        return decoded

    def _read_saved_path(
        self,
        value: object,
        task_root: _TaskRoot,
    ) -> bytes | None:
        directory_fd: int | None = None
        file_fd: int | None = None
        try:
            if not self._task_root_matches(task_root, strict_mode=True):
                return None
            if not isinstance(value, str) or not value:
                return None
            candidate = Path(value)
            if not candidate.is_absolute():
                return None
            root_prefix = f"{task_root.path}{os.sep}"
            if not value.startswith(root_prefix):
                return None
            parts = tuple(value[len(root_prefix) :].split(os.sep))
            if not parts or any(part in {"", ".", ".."} for part in parts):
                return None

            directory_fd = os.dup(task_root.directory_fd)
            for part in parts[:-1]:
                candidate_stat = os.stat(
                    part,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                if not self._safe_directory_stat(
                    candidate_stat,
                    device=task_root.identity[0],
                ):
                    return None
                child_fd = os.open(
                    part,
                    self._directory_open_flags(),
                    dir_fd=directory_fd,
                )
                opened_stat = os.fstat(child_fd)
                if not self._same_directory_metadata(candidate_stat, opened_stat):
                    self._close_fd(child_fd)
                    return None
                self._close_fd(directory_fd)
                directory_fd = child_fd

            candidate_stat = os.stat(
                parts[-1],
                dir_fd=directory_fd,
                follow_symlinks=False,
            )
            if not self._safe_file_stat(candidate_stat):
                return None

            file_fd = os.open(
                parts[-1],
                self._file_open_flags(),
                dir_fd=directory_fd,
            )
            opened_stat = os.fstat(file_fd)
            if not self._same_file_metadata(
                candidate_stat, opened_stat
            ) or not self._safe_file_stat(opened_stat):
                return None

            chunks: list[bytes] = []
            consumed = 0
            while consumed <= self._max_bytes:
                chunk = os.read(
                    file_fd,
                    min(64 * 1024, self._max_bytes + 1 - consumed),
                )
                if not chunk:
                    break
                chunks.append(chunk)
                consumed += len(chunk)
            final_stat = os.fstat(file_fd)
            if (
                consumed > self._max_bytes
                or not self._same_file_metadata(opened_stat, final_stat)
                or not self._safe_file_stat(final_stat)
                or consumed != final_stat.st_size
            ):
                return None
            if not self._task_root_matches(task_root, strict_mode=True):
                return None
            return b"".join(chunks)
        except Exception:  # noqa: BLE001 - an unsafe/unreadable path uses Base64
            return None
        finally:
            self._close_fd(file_fd)
            self._close_fd(directory_fd)

    @classmethod
    def _create_task_directory(cls) -> _TaskRoot:
        created = Path(tempfile.mkdtemp(prefix="petlive-codex-image-"))
        parent_fd: int | None = None
        directory_fd: int | None = None
        try:
            task_dir = created.resolve(strict=True)
            parent_fd = os.open(task_dir.parent, cls._directory_open_flags())
            root_stat = os.stat(
                task_dir.name,
                dir_fd=parent_fd,
                follow_symlinks=False,
            )
            if not cls._safe_directory_stat(root_stat, device=root_stat.st_dev):
                raise ValueError("invalid image task directory")
            directory_fd = os.open(
                task_dir.name,
                cls._directory_open_flags(),
                dir_fd=parent_fd,
            )
            opened_stat = os.fstat(directory_fd)
            if not cls._same_directory_metadata(root_stat, opened_stat):
                raise ValueError("invalid image task directory")
            return _TaskRoot(
                path=task_dir,
                name=task_dir.name,
                parent_fd=parent_fd,
                directory_fd=directory_fd,
                identity=cls._task_root_identity(opened_stat),
            )
        except Exception:
            cls._close_fd(directory_fd)
            cls._close_fd(parent_fd)
            try:
                tempfile.TemporaryDirectory._rmtree(
                    created,
                    ignore_errors=True,
                )
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass
            raise

    @staticmethod
    def _task_root_identity(root_stat: os.stat_result) -> _TaskRootIdentity:
        return (
            root_stat.st_dev,
            root_stat.st_ino,
            root_stat.st_uid,
            root_stat.st_mode,
        )

    @classmethod
    def _task_root_matches(
        cls,
        task_root: _TaskRoot,
        *,
        strict_mode: bool,
    ) -> bool:
        try:
            opened = os.fstat(task_root.directory_fd)
            current = os.stat(
                task_root.name,
                dir_fd=task_root.parent_fd,
                follow_symlinks=False,
            )
        except OSError:
            return False
        if not cls._same_directory_metadata(current, opened):
            return False
        current_identity = cls._task_root_identity(opened)
        if strict_mode:
            return current_identity == task_root.identity
        return cls._same_anchored_directory(opened, task_root.identity)

    @classmethod
    def _cleanup_and_close_task_root(
        cls,
        task_root: _TaskRoot,
    ) -> None:
        try:
            try:
                opened = os.fstat(task_root.directory_fd)
                if cls._same_anchored_directory(opened, task_root.identity):
                    cls._clear_directory_fd(
                        task_root.directory_fd,
                        device=task_root.identity[0],
                    )
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass
            try:
                current = os.stat(
                    task_root.name,
                    dir_fd=task_root.parent_fd,
                    follow_symlinks=False,
                )
                if stat.S_ISLNK(current.st_mode):
                    if current.st_uid == os.getuid():
                        os.unlink(task_root.name, dir_fd=task_root.parent_fd)
                elif cls._same_anchored_directory(current, task_root.identity):
                    os.rmdir(task_root.name, dir_fd=task_root.parent_fd)
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass
        finally:
            cls._close_fd(task_root.directory_fd)
            cls._close_fd(task_root.parent_fd)

    @classmethod
    def _clear_directory_fd(cls, directory_fd: int, *, device: int) -> None:
        try:
            opened = os.fstat(directory_fd)
            if not cls._safe_directory_stat(opened, device=device):
                return
            os.fchmod(directory_fd, stat.S_IRWXU)
            names = os.listdir(directory_fd)
        except Exception:  # noqa: BLE001 - cleanup must remain best effort
            return
        for name in names:
            if not isinstance(name, str) or name in {"", ".", ".."}:
                continue
            try:
                entry = os.stat(
                    name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                if stat.S_ISDIR(entry.st_mode):
                    if not cls._safe_directory_stat(entry, device=device):
                        continue
                    os.chmod(
                        name,
                        stat.S_IRWXU,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    reopened_entry = os.stat(
                        name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    if not cls._same_anchored_directory(
                        reopened_entry,
                        cls._task_root_identity(entry),
                    ):
                        continue
                    child_fd = os.open(
                        name,
                        cls._directory_open_flags(),
                        dir_fd=directory_fd,
                    )
                    try:
                        child = os.fstat(child_fd)
                        if not cls._same_directory_metadata(reopened_entry, child):
                            continue
                        cls._clear_directory_fd(child_fd, device=device)
                    finally:
                        cls._close_fd(child_fd)
                    current = os.stat(
                        name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    if cls._same_directory_identity(child, current):
                        os.rmdir(name, dir_fd=directory_fd)
                else:
                    os.unlink(name, dir_fd=directory_fd)
            except Exception:  # noqa: BLE001, S112 - best-effort per entry
                continue

    @staticmethod
    def _write_source(task_root: _TaskRoot, source: bytes) -> None:
        descriptor: int | None = None
        try:
            descriptor = os.open(
                "source.png",
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_CLOEXEC", 0)
                | CodexImageGenerator._nofollow_flag(),
                0o600,
                dir_fd=task_root.directory_fd,
            )
            view = memoryview(source)
            written = 0
            while written < len(view):
                count = os.write(descriptor, view[written:])
                if count <= 0:
                    raise OSError("source image write failed")
                written += count
        finally:
            CodexImageGenerator._close_fd(descriptor)

    @staticmethod
    def _nofollow_flag() -> int:
        value = getattr(os, "O_NOFOLLOW", None)
        if value is None:
            raise OSError("no-follow file access is unavailable")
        return value

    @classmethod
    def _directory_open_flags(cls) -> int:
        directory = getattr(os, "O_DIRECTORY", None)
        if directory is None:
            raise OSError("directory-only file access is unavailable")
        return os.O_RDONLY | directory | cls._nofollow_flag() | getattr(os, "O_CLOEXEC", 0)

    @classmethod
    def _file_open_flags(cls) -> int:
        return (
            os.O_RDONLY
            | cls._nofollow_flag()
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )

    @staticmethod
    def _close_fd(descriptor: int | None) -> None:
        if descriptor is None:
            return
        try:
            os.close(descriptor)
        except Exception:  # noqa: BLE001, S110 - close cannot replace caller outcome
            pass

    @staticmethod
    def _same_anchored_directory(
        current: os.stat_result,
        expected: _TaskRootIdentity,
    ) -> bool:
        return (
            current.st_dev == expected[0]
            and current.st_ino == expected[1]
            and current.st_uid == expected[2] == os.getuid()
            and stat.S_ISDIR(current.st_mode)
            and stat.S_ISDIR(expected[3])
        )

    @staticmethod
    def _safe_directory_stat(
        directory_stat: os.stat_result,
        *,
        device: int,
    ) -> bool:
        return (
            directory_stat.st_dev == device
            and directory_stat.st_uid == os.getuid()
            and stat.S_ISDIR(directory_stat.st_mode)
        )

    @staticmethod
    def _same_directory_metadata(
        first: os.stat_result,
        second: os.stat_result,
    ) -> bool:
        return (
            CodexImageGenerator._same_directory_identity(first, second)
            and first.st_size == second.st_size
        )

    @staticmethod
    def _same_directory_identity(
        first: os.stat_result,
        second: os.stat_result,
    ) -> bool:
        return (
            first.st_dev == second.st_dev
            and first.st_ino == second.st_ino
            and first.st_uid == second.st_uid
            and first.st_mode == second.st_mode
            and stat.S_ISDIR(first.st_mode)
            and stat.S_ISDIR(second.st_mode)
        )

    def _safe_file_stat(self, file_stat: os.stat_result) -> bool:
        return (
            file_stat.st_uid == os.getuid()
            and stat.S_ISREG(file_stat.st_mode)
            and file_stat.st_nlink == 1
            and 0 <= file_stat.st_size <= self._max_bytes
        )

    @staticmethod
    def _same_file_metadata(first: os.stat_result, second: os.stat_result) -> bool:
        return (
            first.st_dev == second.st_dev
            and first.st_ino == second.st_ino
            and first.st_uid == second.st_uid
            and first.st_mode == second.st_mode
            and first.st_size == second.st_size
        )

    def _normalize_image(
        self,
        image_bytes: bytes,
        *,
        expected_format: str | None = None,
    ) -> bytes:
        if not image_bytes or len(image_bytes) > self._max_bytes:
            raise ValueError("invalid image size")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(image_bytes)) as opened:
                if opened.format not in _GENERATED_FORMATS:
                    raise ValueError("unsupported image format")
                if expected_format is not None and opened.format != expected_format:
                    raise ValueError("source MIME type does not match image")
                self._check_pixels(opened.width, opened.height)
                opened.verify()

            with Image.open(BytesIO(image_bytes)) as reopened:
                if reopened.format not in _GENERATED_FORMATS:
                    raise ValueError("unsupported image format")
                if expected_format is not None and reopened.format != expected_format:
                    raise ValueError("source MIME type does not match image")
                self._check_pixels(reopened.width, reopened.height)
                reopened.load()
                with reopened.convert("RGBA") as normalized:
                    output = BytesIO()
                    normalized.save(output, format="PNG")

        result = output.getvalue()
        if not result or len(result) > self._max_bytes:
            raise ValueError("normalized image is too large")
        return result

    def _check_pixels(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0 or width * height > self._max_pixels:
            raise ValueError("image exceeds pixel limit")
