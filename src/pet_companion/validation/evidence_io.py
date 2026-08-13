"""Descriptor-anchored, bounded I/O for sealed evidence trees."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

from pet_companion.identity.evidence import EvidenceError

CHUNK_SIZE = 128 * 1024
_RENAME_NOREPLACE = 1
_RENAME_EXCL = 0x00000004


@dataclass(frozen=True)
class FilePolicy:
    maximum: int
    retain_payload: bool = True
    prefix_limit: int = 0


@dataclass(frozen=True)
class FileRecord:
    device: int
    inode: int
    mode: int
    links: int
    size: int
    mtime_ns: int
    ctime_ns: int
    sha256: str
    prefix: bytes
    payload: bytes | None


@dataclass
class DirectoryAnchor:
    path: Path
    descriptor: int
    device: int
    inode: int

    def verify(self) -> None:
        try:
            public = self.path.lstat()
            anchored = os.fstat(self.descriptor)
        except OSError as error:
            raise EvidenceError("anchored directory changed") from error
        if (
            stat.S_ISLNK(public.st_mode)
            or not stat.S_ISDIR(public.st_mode)
            or not stat.S_ISDIR(anchored.st_mode)
            or (public.st_dev, public.st_ino) != (self.device, self.inode)
            or (anchored.st_dev, anchored.st_ino) != (self.device, self.inode)
        ):
            raise EvidenceError("anchored directory changed")

    def close(self) -> None:
        descriptor = self.descriptor
        self.descriptor = -1
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass


@dataclass
class _DirectoryRecord:
    descriptor: int
    device: int
    inode: int
    mode: int
    names: tuple[str, ...]


def _directory_flags() -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise EvidenceError("this platform cannot anchor directories safely")
    return os.O_RDONLY | os.O_CLOEXEC | nofollow | directory


def _components(relative: str) -> tuple[str, ...]:
    pure = PurePosixPath(relative)
    if (
        pure.is_absolute()
        or not pure.parts
        or any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in pure.parts)
    ):
        raise EvidenceError("anchored relative path is unsafe")
    return pure.parts


def open_directory_anchor(path: Path, description: str) -> DirectoryAnchor:
    absolute = Path(os.path.abspath(path.expanduser()))
    descriptor: int | None = None
    try:
        descriptor = os.open(os.path.sep, _directory_flags())
        for component in absolute.parts[1:]:
            public = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISLNK(public.st_mode) or not stat.S_ISDIR(public.st_mode):
                raise EvidenceError(f"{description} must not use symlinked components")
            child = os.open(component, _directory_flags(), dir_fd=descriptor)
            opened = os.fstat(child)
            if (opened.st_dev, opened.st_ino) != (public.st_dev, public.st_ino):
                os.close(child)
                raise EvidenceError(f"{description} changed during traversal")
            os.close(descriptor)
            descriptor = child
        metadata = os.fstat(descriptor)
        anchor = DirectoryAnchor(absolute, descriptor, metadata.st_dev, metadata.st_ino)
        descriptor = None
        anchor.verify()
        return anchor
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot anchor {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def binding_matches(parent_descriptor: int, name: str, anchor: DirectoryAnchor) -> bool:
    try:
        public = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        anchored = os.fstat(anchor.descriptor)
    except OSError:
        return False
    return (
        stat.S_ISDIR(public.st_mode)
        and stat.S_ISDIR(anchored.st_mode)
        and (public.st_dev, public.st_ino)
        == (anchor.device, anchor.inode)
        == (anchored.st_dev, anchored.st_ino)
    )


def create_staging_directory(
    parent: DirectoryAnchor, output_name: str
) -> tuple[DirectoryAnchor, str]:
    parent.verify()
    for _attempt in range(128):
        name = f".{output_name}-staging-{uuid4().hex}"
        try:
            os.mkdir(name, 0o700, dir_fd=parent.descriptor)
        except FileExistsError:
            continue
        descriptor: int | None = None
        anchor: DirectoryAnchor | None = None
        try:
            descriptor = os.open(name, _directory_flags(), dir_fd=parent.descriptor)
            metadata = os.fstat(descriptor)
            anchor = DirectoryAnchor(
                parent.path / name,
                descriptor,
                metadata.st_dev,
                metadata.st_ino,
            )
            descriptor = None
            if not binding_matches(parent.descriptor, name, anchor):
                raise EvidenceError("staging directory binding changed during creation")
            os.fchmod(anchor.descriptor, 0o700)
            os.fsync(anchor.descriptor)
            os.fsync(parent.descriptor)
            return anchor, name
        except BaseException as error:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if anchor is not None:
                try:
                    os.fchmod(anchor.descriptor, 0)
                except OSError:
                    pass
                try:
                    os.fsync(anchor.descriptor)
                except OSError:
                    pass
                anchor.close()
            if isinstance(error, EvidenceError):
                raise
            if isinstance(error, OSError):
                raise EvidenceError("cannot create durable staging directory") from error
            raise
    raise EvidenceError("cannot allocate a fresh staging directory")


def _open_or_create_parent(root: DirectoryAnchor, components: tuple[str, ...]) -> int:
    descriptor = os.dup(root.descriptor)
    try:
        for component in components:
            try:
                os.mkdir(component, 0o700, dir_fd=descriptor)
                created = True
            except FileExistsError:
                created = False
            public = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
            child = os.open(component, _directory_flags(), dir_fd=descriptor)
            opened = os.fstat(child)
            if not stat.S_ISDIR(public.st_mode) or (public.st_dev, public.st_ino) != (
                opened.st_dev,
                opened.st_ino,
            ):
                os.close(child)
                raise EvidenceError("anchored output directory changed")
            if created:
                os.fchmod(child, 0o700)
                os.fsync(child)
                os.fsync(descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _metadata_state(metadata: os.stat_result) -> tuple[int, int, int, int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IFMT(metadata.st_mode),
        stat.S_IMODE(metadata.st_mode),
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _retain_descriptor(descriptor: int, sink: list[int] | None) -> None:
    if sink is None:
        return
    retained = os.dup(descriptor)
    try:
        os.set_inheritable(retained, False)
    except BaseException:
        try:
            os.close(retained)
        except OSError:
            pass
        raise
    sink.append(retained)


def _file_record(
    metadata: os.stat_result,
    digest: str,
    prefix: bytes,
    payload: bytes | None,
) -> FileRecord:
    return FileRecord(
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IMODE(metadata.st_mode),
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
        digest,
        prefix,
        payload,
    )


def _read_open_file(
    descriptor: int,
    maximum: int,
    *,
    retain_payload: bool,
    prefix_limit: int,
    sink: int | None = None,
) -> tuple[int, str, bytes, bytes | None]:
    total = 0
    digest = hashlib.sha256()
    prefix = bytearray()
    payload = bytearray() if retain_payload else None
    while True:
        chunk = os.read(descriptor, min(CHUNK_SIZE, maximum + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > maximum:
            raise EvidenceError("evidence file is too large")
        digest.update(chunk)
        if len(prefix) < prefix_limit:
            prefix.extend(chunk[: prefix_limit - len(prefix)])
        if payload is not None:
            payload.extend(chunk)
        if sink is not None:
            offset = 0
            while offset < len(chunk):
                offset += os.write(sink, chunk[offset:])
    return total, digest.hexdigest(), bytes(prefix), bytes(payload) if payload is not None else None


def read_file_at(
    parent_descriptor: int,
    name: str,
    policy: FilePolicy,
    description: str,
    *,
    relative: str,
    read_hook: Callable[[str, int], None] | None = None,
) -> FileRecord:
    descriptor: int | None = None
    try:
        public_before = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        if not stat.S_ISREG(public_before.st_mode) or public_before.st_nlink != 1:
            raise EvidenceError(f"{description} must be a single-link regular file")
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_descriptor,
        )
        before = os.fstat(descriptor)
        if _metadata_state(before) != _metadata_state(public_before):
            raise EvidenceError(f"{description} changed while opening")
        if read_hook is not None:
            read_hook(relative, descriptor)
        size, digest, prefix, payload = _read_open_file(
            descriptor,
            policy.maximum,
            retain_payload=policy.retain_payload,
            prefix_limit=policy.prefix_limit,
        )
        after = os.fstat(descriptor)
        public_after = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        if (
            _metadata_state(after) != _metadata_state(before)
            or _metadata_state(public_after) != _metadata_state(before)
            or size != after.st_size
        ):
            raise EvidenceError(f"{description} changed while reading")
        return _file_record(after, digest, prefix, payload)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot read {description}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def snapshot_external_file(path: Path, policy: FilePolicy, description: str) -> FileRecord:
    absolute = Path(os.path.abspath(path.expanduser()))
    parent = open_directory_anchor(absolute.parent, f"{description} parent")
    try:
        return read_file_at(
            parent.descriptor,
            absolute.name,
            policy,
            description,
            relative=absolute.name,
        )
    finally:
        parent.close()


def write_bytes(
    root: DirectoryAnchor,
    relative: str,
    payload: bytes,
    *,
    mtime_ns: int | None = None,
    retained_descriptors: list[int] | None = None,
) -> FileRecord:
    components = _components(relative)
    parent = _open_or_create_parent(root, components[:-1])
    descriptor: int | None = None
    try:
        descriptor = os.open(
            components[-1],
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent,
        )
        _retain_descriptor(descriptor, retained_descriptors)
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        if mtime_ns is not None:
            os.utime(descriptor, ns=(mtime_ns, mtime_ns))
        os.fchmod(descriptor, 0o400)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        public = os.stat(components[-1], dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or _metadata_state(metadata) != _metadata_state(public)
        ):
            raise EvidenceError("created evidence file binding changed")
        os.fsync(parent)
        return _file_record(
            metadata,
            hashlib.sha256(payload).hexdigest(),
            payload[:128],
            payload,
        )
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError("cannot write anchored evidence file") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def copy_external_file(
    source: Path,
    root: DirectoryAnchor,
    relative: str,
    policy: FilePolicy,
    expected_source: FileRecord,
    description: str,
    *,
    retained_descriptors: list[int] | None = None,
) -> FileRecord:
    absolute = Path(os.path.abspath(source.expanduser()))
    source_parent = open_directory_anchor(absolute.parent, f"{description} parent")
    components = _components(relative)
    destination_parent = _open_or_create_parent(root, components[:-1])
    source_descriptor: int | None = None
    destination_descriptor: int | None = None
    try:
        public_before = os.stat(
            absolute.name,
            dir_fd=source_parent.descriptor,
            follow_symlinks=False,
        )
        if not stat.S_ISREG(public_before.st_mode) or public_before.st_nlink != 1:
            raise EvidenceError(f"{description} must be a single-link regular file")
        source_descriptor = os.open(
            absolute.name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=source_parent.descriptor,
        )
        source_before = os.fstat(source_descriptor)
        if _metadata_state(source_before) != _metadata_state(public_before):
            raise EvidenceError(f"{description} changed while opening")
        destination_descriptor = os.open(
            components[-1],
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=destination_parent,
        )
        _retain_descriptor(destination_descriptor, retained_descriptors)
        size, digest, prefix, _payload = _read_open_file(
            source_descriptor,
            policy.maximum,
            retain_payload=False,
            prefix_limit=policy.prefix_limit,
            sink=destination_descriptor,
        )
        source_after = os.fstat(source_descriptor)
        public_after = os.stat(
            absolute.name,
            dir_fd=source_parent.descriptor,
            follow_symlinks=False,
        )
        current_source = _file_record(source_after, digest, prefix, None)
        if (
            _metadata_state(source_after) != _metadata_state(source_before)
            or _metadata_state(public_after) != _metadata_state(source_before)
            or size != source_after.st_size
            or current_source != expected_source
        ):
            raise EvidenceError(f"{description} changed while being copied")
        os.fchmod(destination_descriptor, 0o400)
        os.fsync(destination_descriptor)
        destination = os.fstat(destination_descriptor)
        public_destination = os.stat(
            components[-1],
            dir_fd=destination_parent,
            follow_symlinks=False,
        )
        if (
            _metadata_state(destination) != _metadata_state(public_destination)
            or destination.st_size != size
        ):
            raise EvidenceError("copied evidence file binding changed")
        os.fsync(destination_parent)
        return _file_record(destination, digest, prefix, None)
    except EvidenceError:
        raise
    except OSError as error:
        raise EvidenceError(f"cannot copy {description}") from error
    finally:
        if destination_descriptor is not None:
            os.close(destination_descriptor)
        if source_descriptor is not None:
            os.close(source_descriptor)
        os.close(destination_parent)
        source_parent.close()


class TreeLedger:
    """Exact file-tree inventory retained through directory descriptors."""

    def __init__(
        self,
        root: DirectoryAnchor,
        policies: dict[str, FilePolicy],
        directories: dict[str, _DirectoryRecord],
        files: dict[str, FileRecord],
        description: str,
        root_mode: int | None,
        directory_mode: int | None,
        file_mode: int | None,
    ) -> None:
        self.root = root
        self.policies = policies
        self.directories = directories
        self.files = files
        self.description = description
        self.root_mode = root_mode
        self.directory_mode = directory_mode
        self.file_mode = file_mode

    @classmethod
    def capture(
        cls,
        root: DirectoryAnchor,
        policies: dict[str, FilePolicy],
        description: str,
        *,
        root_mode: int | None,
        directory_mode: int | None,
        file_mode: int | None,
        read_hook: Callable[[str, int], None] | None = None,
    ) -> TreeLedger:
        expected_directories = {
            parent.as_posix()
            for relative in policies
            for parent in PurePosixPath(relative).parents
            if parent.as_posix() != "."
        }
        directories: dict[str, _DirectoryRecord] = {}
        files: dict[str, FileRecord] = {}

        def visit(relative: str, descriptor: int) -> None:
            metadata = os.fstat(descriptor)
            mode = stat.S_IMODE(metadata.st_mode)
            expected_mode = root_mode if not relative else directory_mode
            if expected_mode is not None and mode != expected_mode:
                raise EvidenceError(f"{description} directory permissions are invalid")
            names = tuple(sorted(os.listdir(descriptor)))
            directories[relative] = _DirectoryRecord(
                descriptor,
                metadata.st_dev,
                metadata.st_ino,
                mode,
                names,
            )
            for name in names:
                if name in {"", ".", ".."} or "/" in name or "\\" in name:
                    raise EvidenceError(f"{description} contains an unsafe entry")
                child_relative = f"{relative}/{name}" if relative else name
                public = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                if stat.S_ISDIR(public.st_mode):
                    if child_relative not in expected_directories:
                        raise EvidenceError(f"{description} directory inventory is not exact")
                    child = os.open(name, _directory_flags(), dir_fd=descriptor)
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != (public.st_dev, public.st_ino):
                        os.close(child)
                        raise EvidenceError(f"{description} directory changed while opening")
                    try:
                        visit(child_relative, child)
                    except BaseException:
                        os.close(child)
                        raise
                elif stat.S_ISREG(public.st_mode):
                    if public.st_nlink != 1:
                        raise EvidenceError(
                            f"{description} file must be a single-link regular file"
                        )
                    policy = policies.get(child_relative)
                    if policy is None:
                        raise EvidenceError(f"{description} file inventory is not exact")
                    record = read_file_at(
                        descriptor,
                        name,
                        policy,
                        f"{description} file {child_relative}",
                        relative=child_relative,
                        read_hook=read_hook,
                    )
                    if file_mode is not None and record.mode != file_mode:
                        raise EvidenceError(f"{description} file permissions are invalid")
                    files[child_relative] = record
                else:
                    raise EvidenceError(f"{description} contains an unsafe non-regular entry")

        root.verify()
        duplicate = os.dup(root.descriptor)
        try:
            visit("", duplicate)
            if set(files) != set(policies) or set(directories) != {"", *expected_directories}:
                raise EvidenceError(f"{description} inventory is not exact")
        except BaseException:
            for record in directories.values():
                try:
                    os.close(record.descriptor)
                except OSError:
                    pass
            raise
        root.verify()
        return cls(
            root,
            dict(policies),
            directories,
            files,
            description,
            root_mode,
            directory_mode,
            file_mode,
        )

    def payload(self, relative: str) -> bytes:
        try:
            payload = self.files[relative].payload
        except KeyError as error:
            raise EvidenceError("anchored ledger file is missing") from error
        if payload is None:
            raise EvidenceError("anchored ledger file is streaming-only")
        return payload

    def revalidate(self, description: str | None = None) -> None:
        label = description or self.description

        def validate_directories() -> None:
            self.root.verify()
            try:
                for relative, expected_directory in self.directories.items():
                    current = os.fstat(expected_directory.descriptor)
                    if (
                        (current.st_dev, current.st_ino)
                        != (expected_directory.device, expected_directory.inode)
                        or stat.S_IMODE(current.st_mode) != expected_directory.mode
                        or tuple(sorted(os.listdir(expected_directory.descriptor)))
                        != expected_directory.names
                    ):
                        raise EvidenceError(f"{label} anchored directory changed")
                    if relative:
                        parts = _components(relative)
                        parent_relative = "/".join(parts[:-1])
                        parent = self.directories[parent_relative].descriptor
                        public = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                        if not stat.S_ISDIR(public.st_mode) or (
                            public.st_dev,
                            public.st_ino,
                        ) != (
                            expected_directory.device,
                            expected_directory.inode,
                        ):
                            raise EvidenceError(f"{label} directory binding changed")
            except EvidenceError:
                raise
            except OSError as error:
                raise EvidenceError(f"{label} anchored directory changed") from error
            self.root.verify()

        validate_directories()
        for relative, expected_file in self.files.items():
            parts = _components(relative)
            parent_relative = "/".join(parts[:-1])
            parent = self.directories[parent_relative].descriptor
            current = read_file_at(
                parent,
                parts[-1],
                self.policies[relative],
                f"{label} file {relative}",
                relative=relative,
            )
            if current != expected_file:
                raise EvidenceError(f"{label} anchored file changed")
        validate_directories()

    def seal_directories(self) -> None:
        self.revalidate()
        for relative in sorted(
            (name for name in self.directories if name),
            key=lambda name: name.count("/"),
            reverse=True,
        ):
            descriptor = self.directories[relative].descriptor
            os.fchmod(descriptor, 0o500)
            os.fsync(descriptor)
            self.directories[relative].mode = 0o500
        os.fchmod(self.root.descriptor, 0o700)
        os.fsync(self.root.descriptor)
        self.directories[""].mode = 0o700

    def close(self) -> None:
        for record in self.directories.values():
            try:
                os.close(record.descriptor)
            except OSError:
                pass
        self.directories.clear()


def _raise_rename_error(error_number: int, target: str) -> None:
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
    raise OSError(error_number, os.strerror(error_number), target)


def publish_directory_no_replace(
    parent_descriptor: int,
    source_name: str,
    target_name: str,
) -> None:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        rename = libc.renameatx_np
        rename.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename.restype = ctypes.c_int
        ctypes.set_errno(0)
        if (
            rename(
                parent_descriptor,
                os.fsencode(source_name),
                parent_descriptor,
                os.fsencode(target_name),
                _RENAME_EXCL,
            )
            != 0
        ):
            _raise_rename_error(ctypes.get_errno() or errno.EIO, target_name)
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename = libc.renameat2
        except AttributeError as error:
            raise OSError(errno.ENOTSUP, "atomic publication unavailable", target_name) from error
        rename.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename.restype = ctypes.c_int
        ctypes.set_errno(0)
        if (
            rename(
                parent_descriptor,
                os.fsencode(source_name),
                parent_descriptor,
                os.fsencode(target_name),
                _RENAME_NOREPLACE,
            )
            != 0
        ):
            _raise_rename_error(ctypes.get_errno() or errno.EIO, target_name)
        return
    raise OSError(errno.ENOTSUP, "atomic no-replace publication unavailable", target_name)
