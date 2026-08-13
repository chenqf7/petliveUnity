import importlib.util
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image


def _load_script(name: str) -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generate_identity_fixture = _load_script("generate_identity_fixture")
run_identity_bakeoff = _load_script("run_identity_bakeoff")


def _png(width: int = 6, height: int = 2) -> bytes:
    with Image.new("RGB", (width, height), color=(100, 120, 140)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _sheet_png() -> bytes:
    return _png(width=12, height=4)


class FakeImageGenerator:
    def __init__(
        self,
        runtime: object | None = None,
        *,
        timeout_seconds: float | None = None,
        result: bytes | None = None,
    ) -> None:
        self.runtime = runtime
        self.timeout_seconds = timeout_seconds
        self.result = result if result is not None else _png()
        self.calls: list[tuple[str, bytes | None, str | None]] = []

    async def generate(
        self,
        prompt: str,
        *,
        source: bytes | None = None,
        mime_type: str | None = None,
    ) -> bytes:
        self.calls.append((prompt, source, mime_type))
        return self.result


class FakeIdentityProvider:
    def __init__(self, *, fail_on_call: int | None = None) -> None:
        self.fail_on_call = fail_on_call
        self.calls: list[tuple[bytes, str]] = []

    async def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        self.calls.append((source, mime_type))
        if len(self.calls) == self.fail_on_call:
            raise RuntimeError("simulated generation failure")
        return _sheet_png()


@pytest.mark.asyncio
async def test_generate_fixture_uses_codex_generator_and_atomically_publishes(
    tmp_path: Path,
) -> None:
    output = tmp_path / "fixtures" / "source.png"
    generator = FakeImageGenerator()

    result = await generate_identity_fixture.generate_fixture(generator, output)

    assert result == output
    assert output.read_bytes() == generator.result
    assert generator.calls == [(generate_identity_fixture.FIXTURE_PROMPT, None, None)]
    assert list(output.parent.iterdir()) == [output]


@pytest.mark.asyncio
async def test_generate_fixture_refuses_existing_output_before_generation(
    tmp_path: Path,
) -> None:
    output = tmp_path / "source.png"
    output.write_bytes(b"existing")
    generator = FakeImageGenerator()

    with pytest.raises(FileExistsError, match="identity fixture already exists"):
        await generate_identity_fixture.generate_fixture(generator, output)

    assert generator.calls == []
    assert output.read_bytes() == b"existing"


@pytest.mark.asyncio
async def test_run_bakeoff_publishes_exactly_five_timestamped_runs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    source = _png()
    source_path.write_bytes(source)
    artifacts_dir = tmp_path / "artifacts"
    provider = FakeIdentityProvider()
    fixed_time = datetime(2026, 7, 26, 12, 34, 56, 123456, tzinfo=UTC)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "datetime",
        SimpleNamespace(now=lambda timezone: fixed_time),
    )

    result = await run_identity_bakeoff.run_bakeoff(
        provider=provider,
        source_path=source_path,
        artifacts_dir=artifacts_dir,
    )

    expected = tuple(artifacts_dir / f"20260726T123456123456Z-{index:02d}" for index in range(1, 6))
    assert result == expected
    assert provider.calls == [(source, "image/png")] * 5
    assert tuple(sorted(artifacts_dir.iterdir())) == expected
    assert all((run_dir / "manifest.json").is_file() for run_dir in result)
    assert not any(path.name.startswith(".artifacts-staging-") for path in tmp_path.iterdir())


@pytest.mark.asyncio
async def test_run_bakeoff_refuses_existing_artifact_root_before_generation(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    source_path.write_bytes(_png())
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    sentinel = artifacts_dir / "keep.txt"
    sentinel.write_text("existing", encoding="utf-8")
    provider = FakeIdentityProvider()

    with pytest.raises(FileExistsError, match="identity artifact root already exists"):
        await run_identity_bakeoff.run_bakeoff(
            provider=provider,
            source_path=source_path,
            artifacts_dir=artifacts_dir,
        )

    assert provider.calls == []
    assert list(artifacts_dir.iterdir()) == [sentinel]


@pytest.mark.asyncio
async def test_run_bakeoff_does_not_replace_artifact_root_created_during_publish(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    source_path.write_bytes(_png())
    artifacts_dir = tmp_path / "artifacts"
    provider = FakeIdentityProvider()
    original_check = run_identity_bakeoff._raise_if_artifacts_exist
    checks = 0

    def create_target_after_final_check(path: Path) -> None:
        nonlocal checks
        original_check(path)
        checks += 1
        if checks == 2:
            path.mkdir()

    monkeypatch.setattr(
        run_identity_bakeoff,
        "_raise_if_artifacts_exist",
        create_target_after_final_check,
    )

    with pytest.raises(FileExistsError):
        await run_identity_bakeoff.run_bakeoff(
            provider=provider,
            source_path=source_path,
            artifacts_dir=artifacts_dir,
        )

    assert len(provider.calls) == 5
    assert artifacts_dir.is_dir()
    assert list(artifacts_dir.iterdir()) == []
    assert not any(path.name.startswith(".artifacts-staging-") for path in tmp_path.iterdir())


def _report_stale_small_source_size(
    monkeypatch: pytest.MonkeyPatch,
    source_path: Path,
    reported_size: int,
) -> None:
    original_stat = Path.stat
    original_fstat = run_identity_bakeoff.os.fstat
    fstat_calls = 0

    def stale_stat(path: Path, *args: object, **kwargs: object) -> object:
        result = original_stat(path, *args, **kwargs)
        if path == source_path:
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_size=reported_size,
            )
        return result

    def stale_first_fstat(descriptor: int) -> object:
        nonlocal fstat_calls
        result = original_fstat(descriptor)
        fstat_calls += 1
        if fstat_calls == 1:
            return SimpleNamespace(
                st_dev=result.st_dev,
                st_ino=result.st_ino,
                st_mode=result.st_mode,
                st_size=reported_size,
                st_mtime_ns=result.st_mtime_ns,
                st_ctime_ns=result.st_ctime_ns,
            )
        return result

    monkeypatch.setattr(Path, "stat", stale_stat)
    monkeypatch.setattr(run_identity_bakeoff.os, "fstat", stale_first_fstat)


@pytest.mark.asyncio
async def test_run_bakeoff_rejects_source_that_exceeds_limit_after_stat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    png = _png()
    limit = len(png) + 4
    source_path = tmp_path / "source.png"
    source_path.write_bytes(png + b"trailing-data")
    artifacts_dir = tmp_path / "artifacts"
    provider = FakeIdentityProvider()
    monkeypatch.setattr(run_identity_bakeoff, "MAX_IMAGE_BYTES", limit)
    _report_stale_small_source_size(monkeypatch, source_path, limit)

    with pytest.raises(ValueError, match="maximum byte size"):
        await run_identity_bakeoff.run_bakeoff(
            provider=provider,
            source_path=source_path,
            artifacts_dir=artifacts_dir,
        )

    assert provider.calls == []
    assert not artifacts_dir.exists()


@pytest.mark.asyncio
async def test_run_bakeoff_failure_removes_staging_and_publishes_nothing(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    source_path.write_bytes(_png())
    artifacts_dir = tmp_path / "artifacts"
    provider = FakeIdentityProvider(fail_on_call=3)

    with pytest.raises(RuntimeError, match="^simulated generation failure$"):
        await run_identity_bakeoff.run_bakeoff(
            provider=provider,
            source_path=source_path,
            artifacts_dir=artifacts_dir,
        )

    assert len(provider.calls) == 3
    assert not artifacts_dir.exists()
    assert list(tmp_path.iterdir()) == [source_path]


class FakeRuntime:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def start(self) -> None:
        self.events.append("start")

    async def close(self) -> None:
        self.events.append("close")


def _settings() -> SimpleNamespace:
    return SimpleNamespace(codex_image_timeout_seconds=42.0)


def test_fixture_cli_starts_and_closes_one_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime = FakeRuntime()
    created: list[object] = []
    monkeypatch.setattr(generate_identity_fixture, "Settings", _settings)
    monkeypatch.setattr(
        generate_identity_fixture,
        "create_codex_runtime",
        lambda settings: created.append(settings) or runtime,
    )
    monkeypatch.setattr(generate_identity_fixture, "CodexImageGenerator", FakeImageGenerator)
    output = tmp_path / "fixture.png"

    generate_identity_fixture.main(["--output", str(output)])

    assert len(created) == 1
    assert runtime.events == ["start", "close"]
    assert output.is_file()


def test_bakeoff_cli_validates_source_before_runtime_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(run_identity_bakeoff, "Settings", _settings)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "create_codex_runtime",
        lambda settings: pytest.fail("runtime must not be created"),
    )

    with pytest.raises(SystemExit, match="identity source does not exist"):
        run_identity_bakeoff.main(
            [
                "--source",
                str(tmp_path / "missing.png"),
                "--artifacts",
                str(tmp_path / "artifacts"),
            ]
        )


def test_bakeoff_cli_rejects_grown_source_before_runtime_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    png = _png()
    limit = len(png) + 4
    source_path = tmp_path / "source.png"
    source_path.write_bytes(png + b"trailing-data")
    monkeypatch.setattr(run_identity_bakeoff, "MAX_IMAGE_BYTES", limit)
    _report_stale_small_source_size(monkeypatch, source_path, limit)
    monkeypatch.setattr(run_identity_bakeoff, "Settings", _settings)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "create_codex_runtime",
        lambda settings: pytest.fail("runtime must not be created"),
    )

    with pytest.raises(SystemExit, match="maximum byte size"):
        run_identity_bakeoff.main(
            [
                "--source",
                str(source_path),
                "--artifacts",
                str(tmp_path / "artifacts"),
            ]
        )


def test_bakeoff_cli_reuses_and_closes_one_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime = FakeRuntime()
    created: list[object] = []
    providers: list[object] = []
    monkeypatch.setattr(run_identity_bakeoff, "Settings", _settings)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "create_codex_runtime",
        lambda settings: created.append(settings) or runtime,
    )
    monkeypatch.setattr(run_identity_bakeoff, "CodexImageGenerator", FakeImageGenerator)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "CodexIdentityProvider",
        lambda generator: providers.append(generator) or FakeIdentityProvider(),
    )
    source_path = tmp_path / "source.png"
    source_path.write_bytes(_png())
    artifacts_dir = tmp_path / "artifacts"

    run_identity_bakeoff.main(
        [
            "--source",
            str(source_path),
            "--artifacts",
            str(artifacts_dir),
        ]
    )

    assert len(created) == 1
    assert len(providers) == 1
    assert runtime.events == ["start", "close"]
    assert len(tuple(artifacts_dir.iterdir())) == 5
