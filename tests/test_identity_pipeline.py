import hashlib
import importlib.util
import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from PIL import Image

import pet_companion.identity.gemini_provider as gemini_provider_module
from pet_companion.identity.gemini_provider import GeminiIdentityProvider
from pet_companion.identity.pipeline import generate_avatar_views


def _load_script(name: str) -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generate_identity_fixture = _load_script("generate_identity_fixture")
run_identity_bakeoff = _load_script("run_identity_bakeoff")


PANEL_COLORS = ((210, 30, 20), (20, 190, 40), (30, 60, 220))


def _source_png() -> bytes:
    with Image.new("RGB", (3, 2), color=(100, 100, 100)) as image:
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def _source_jpeg() -> bytes:
    with Image.new("RGB", (3, 2), color=(120, 90, 60)) as image:
        output = BytesIO()
        image.save(output, format="JPEG")
    return output.getvalue()


def _sheet_png(width: int = 12, height: int = 4) -> bytes:
    with Image.new("RGB", (width, height), color=PANEL_COLORS[0]) as image:
        if width % 3 == 0:
            panel_width = width // 3
            for index, color in enumerate(PANEL_COLORS):
                image.paste(
                    color,
                    (index * panel_width, 0, (index + 1) * panel_width, height),
                )
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


class FakeIdentityProvider:
    def __init__(self, sheet: bytes | None = None):
        self.sheet = sheet if sheet is not None else _sheet_png()
        self.calls: list[tuple[bytes, str]] = []

    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        self.calls.append((source, mime_type))
        return self.sheet


def _generate(
    tmp_path: Path,
    *,
    provider: FakeIdentityProvider | None = None,
) -> tuple[dict[str, object], FakeIdentityProvider, Path, bytes]:
    source = _source_png()
    selected_provider = provider or FakeIdentityProvider()
    output_dir = tmp_path / "avatar"
    manifest = generate_avatar_views(
        source=source,
        mime_type="image/png",
        provider=selected_provider,
        output_dir=output_dir,
    )
    return manifest, selected_provider, output_dir, source


def test_pipeline_forwards_source_and_mime_and_records_provenance(
    tmp_path: Path,
) -> None:
    manifest, provider, _, source = _generate(tmp_path)

    assert provider.calls == [(source, "image/png")]
    assert manifest["source_sha256"] == hashlib.sha256(source).hexdigest()
    assert manifest["sheet_sha256"] == hashlib.sha256(provider.sheet).hexdigest()
    assert manifest["mime_type"] == "image/png"


def test_pipeline_splits_three_ordered_equal_views(tmp_path: Path) -> None:
    manifest, _, output_dir, _ = _generate(tmp_path)

    views = manifest["views"]
    assert isinstance(views, list)
    assert [view["name"] for view in views] == ["front", "three_quarter", "side"]
    assert [(view["width"], view["height"]) for view in views] == [(4, 4)] * 3
    for view, expected_color in zip(views, PANEL_COLORS, strict=True):
        with Image.open(output_dir / view["file"]) as image:
            assert image.size == (4, 4)
            with image.convert("RGBA") as rgba:
                assert rgba.getpixel((2, 2)) == (*expected_color, 255)


def test_manifest_on_disk_matches_return_value_and_view_hashes(
    tmp_path: Path,
) -> None:
    manifest, _, output_dir, _ = _generate(tmp_path)

    persisted = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert persisted == manifest
    views = manifest["views"]
    assert isinstance(views, list)
    for view in views:
        image_bytes = (output_dir / view["file"]).read_bytes()
        assert view["sha256"] == hashlib.sha256(image_bytes).hexdigest()


def test_non_divisible_sheet_fails_before_writing_outputs(tmp_path: Path) -> None:
    output_dir = tmp_path / "avatar"

    with pytest.raises(
        ValueError,
        match="^identity sheet width must be divisible by three$",
    ):
        generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(_sheet_png(width=10)),
            output_dir=output_dir,
        )

    assert not output_dir.exists() or list(output_dir.iterdir()) == []


def test_invalid_sheet_fails_before_writing_outputs(tmp_path: Path) -> None:
    output_dir = tmp_path / "avatar"

    with pytest.raises(
        ValueError,
        match="^identity provider returned invalid image$",
    ):
        generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(b"not an image"),
            output_dir=output_dir,
        )

    assert not output_dir.exists() or list(output_dir.iterdir()) == []


def test_write_failure_leaves_no_bundle_or_staging_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "avatar"
    original_write_bytes = Path.write_bytes

    def fail_on_second_panel(path: Path, data: bytes) -> int:
        if path.name == "three_quarter.png":
            raise OSError("simulated disk failure")
        return original_write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_on_second_panel)

    with pytest.raises(OSError, match="^simulated disk failure$"):
        generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=FakeIdentityProvider(),
            output_dir=output_dir,
        )

    assert not output_dir.exists()
    assert list(tmp_path.iterdir()) == []


def test_existing_bundle_is_not_overwritten_or_sent_to_provider(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "avatar"
    output_dir.mkdir()
    sentinel = output_dir / "keep.txt"
    sentinel.write_text("existing bundle", encoding="utf-8")
    provider = FakeIdentityProvider()

    with pytest.raises(
        FileExistsError,
        match=r"^identity output directory already exists: .+/avatar$",
    ):
        generate_avatar_views(
            source=_source_png(),
            mime_type="image/png",
            provider=provider,
            output_dir=output_dir,
        )

    assert provider.calls == []
    assert sentinel.read_text(encoding="utf-8") == "existing bundle"
    assert list(output_dir.iterdir()) == [sentinel]


class FakeModels:
    def __init__(self, response: object):
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return self.response


class FakeClient:
    def __init__(self, response: object):
        self.models = FakeModels(response)


def _inline_part(data: bytes, mime_type: str) -> SimpleNamespace:
    return SimpleNamespace(inline_data=SimpleNamespace(data=data, mime_type=mime_type))


def _image_part(data: bytes) -> SimpleNamespace:
    return _inline_part(data, "image/png")


def _response_with_parts(parts: list[object] | None) -> SimpleNamespace:
    content = SimpleNamespace(parts=parts)
    return SimpleNamespace(candidates=[SimpleNamespace(content=content)])


def _install_fake_client(
    monkeypatch: pytest.MonkeyPatch,
    response: object,
) -> tuple[FakeClient, list[str]]:
    client = FakeClient(response)
    api_keys: list[str] = []

    def client_factory(*, api_key: str) -> FakeClient:
        api_keys.append(api_key)
        return client

    monkeypatch.setattr(gemini_provider_module.genai, "Client", client_factory)
    return client, api_keys


@pytest.mark.parametrize("api_key", ["", "  "], ids=["empty", "whitespace"])
def test_gemini_provider_requires_nonempty_api_key(
    monkeypatch: pytest.MonkeyPatch,
    api_key: str,
) -> None:
    monkeypatch.setattr(
        gemini_provider_module.genai,
        "Client",
        lambda **kwargs: pytest.fail("client must not be constructed"),
    )

    with pytest.raises(
        ValueError,
        match="^GOOGLE_API_KEY is required for live identity generation$",
    ):
        GeminiIdentityProvider(api_key, "test-image-model")


def test_gemini_provider_sends_reference_part_and_image_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response_with_parts(
        [
            _inline_part(b"audio-data", "audio/wav"),
            _image_part(b"first-image"),
            _image_part(b"second-image"),
        ]
    )
    client, api_keys = _install_fake_client(monkeypatch, response)
    source = b"source-image"
    provider = GeminiIdentityProvider("test-key", "test-image-model")

    result = provider.generate_sheet(source, "image/png")

    assert result == b"first-image"
    assert api_keys == ["test-key"]
    assert len(client.models.calls) == 1
    call = client.models.calls[0]
    assert call["model"] == "test-image-model"
    contents = call["contents"]
    assert isinstance(contents, list)
    reference_part = contents[0]
    assert reference_part.inline_data.data == source
    assert reference_part.inline_data.mime_type == "image/png"
    assert isinstance(contents[1], str)
    assert "three equal panels" in contents[1]
    config = call["config"]
    assert config.response_modalities == ["IMAGE"]
    assert config.image_config.aspect_ratio == "21:9"
    assert config.image_config.image_size == "1K"


@pytest.mark.parametrize(
    "response",
    [
        SimpleNamespace(candidates=None),
        SimpleNamespace(candidates=[SimpleNamespace(content=None)]),
        _response_with_parts(None),
        _response_with_parts([SimpleNamespace(inline_data=None)]),
        _response_with_parts([_inline_part(b"text-data", "text/plain")]),
    ],
    ids=[
        "no-candidates",
        "no-content",
        "no-parts",
        "no-inline-data",
        "non-image-inline-data",
    ],
)
def test_gemini_provider_reports_missing_image_without_attribute_error(
    monkeypatch: pytest.MonkeyPatch,
    response: object,
) -> None:
    _install_fake_client(monkeypatch, response)
    provider = GeminiIdentityProvider("test-key", "test-image-model")

    with pytest.raises(ValueError, match="^identity provider returned no image$"):
        provider.generate_sheet(b"source-image", "image/png")


def test_fixture_script_extracts_first_image_not_first_inline_data() -> None:
    response = _response_with_parts(
        [
            _inline_part(b"audio-data", "audio/wav"),
            _image_part(b"image-data"),
        ]
    )

    assert generate_identity_fixture._first_image(response) == b"image-data"


def test_fixture_script_normalizes_generated_jpeg_to_png() -> None:
    normalized = generate_identity_fixture._normalize_png(_source_jpeg())

    assert normalized.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(normalized)) as image:
        assert image.format == "PNG"
        assert image.size == (3, 2)


def _fake_settings(api_key: str) -> SimpleNamespace:
    secret = SimpleNamespace(get_secret_value=lambda: api_key)
    return SimpleNamespace(
        google_api_key=secret,
        identity_model="test-image-model",
    )


def test_fixture_script_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        generate_identity_fixture,
        "Settings",
        lambda: _fake_settings(""),
    )

    with pytest.raises(
        SystemExit,
        match="^Set GOOGLE_API_KEY before generating the synthetic fixture$",
    ):
        generate_identity_fixture.main()


def test_fixture_script_reports_invalid_generated_image(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        generate_identity_fixture,
        "Settings",
        lambda: _fake_settings("test-key"),
    )
    response = _response_with_parts([_image_part(b"not an image")])
    client = FakeClient(response)
    monkeypatch.setattr(
        generate_identity_fixture.genai,
        "Client",
        lambda *, api_key: client,
    )

    with pytest.raises(
        SystemExit,
        match="^Fixture generation returned an invalid image$",
    ):
        generate_identity_fixture.main()

    assert not Path("tests/fixtures/identity/synthetic-cat-source.png").exists()


def test_bakeoff_script_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        run_identity_bakeoff,
        "Settings",
        lambda: _fake_settings(""),
    )

    with pytest.raises(
        SystemExit,
        match="^Set GOOGLE_API_KEY before running the identity bake-off$",
    ):
        run_identity_bakeoff.main()


def test_bakeoff_script_reports_missing_fixture_before_client_creation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "Settings",
        lambda: _fake_settings("test-key"),
    )
    monkeypatch.setattr(
        run_identity_bakeoff,
        "GeminiIdentityProvider",
        lambda *args: pytest.fail("provider must not be constructed"),
    )

    with pytest.raises(
        SystemExit,
        match=r"^Missing fixture: tests/fixtures/identity/synthetic-cat-source\.png$",
    ):
        run_identity_bakeoff.main()


def test_bakeoff_run_id_includes_microseconds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    source_path = Path("tests/fixtures/identity/synthetic-cat-source.png")
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        run_identity_bakeoff,
        "Settings",
        lambda: _fake_settings("test-key"),
    )
    monkeypatch.setattr(
        run_identity_bakeoff,
        "GeminiIdentityProvider",
        lambda *args: object(),
    )
    fixed_time = datetime(2026, 7, 26, 12, 34, 56, 123456, tzinfo=UTC)
    monkeypatch.setattr(
        run_identity_bakeoff,
        "datetime",
        SimpleNamespace(now=lambda timezone: fixed_time),
    )
    captured: dict[str, object] = {}

    def fake_generate_avatar_views(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"schema_version": "1.0", "views": []}

    monkeypatch.setattr(
        run_identity_bakeoff,
        "generate_avatar_views",
        fake_generate_avatar_views,
    )

    run_identity_bakeoff.main()

    assert captured["output_dir"] == Path("artifacts/identity-bakeoff/20260726T123456123456Z")
