import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCAN_ROOTS = (
    ROOT / "src",
    ROOT / "tests",
    ROOT / "scripts",
    ROOT / "pyproject.toml",
    ROOT / ".env.example",
    ROOT / "docs" / "validation" / "risk-validation-report.md",
    ROOT / "docs" / "validation" / "identity-rubric.md",
)
BANNED = (
    "google" + "-genai",
    "google" + ".genai",
    "GOOGLE" + "_API_KEY",
    "Gemini" + "IntentModel",
    "Gemini" + "IdentityProvider",
    "gemini" + "-",
)
TEXT_SOURCE_SUFFIXES = frozenset(
    {".json", ".jsonl", ".md", ".py", ".pyi", ".sh", ".toml", ".txt", ".yaml", ".yml"}
)


def _files_under(path: Path) -> tuple[Path, ...]:
    if path.is_file():
        return (path,)
    return tuple(
        candidate
        for candidate in path.rglob("*")
        if candidate.is_file()
        and "__pycache__" not in candidate.parts
        and candidate.suffix.lower() in TEXT_SOURCE_SUFFIXES
    )


def test_directory_scan_skips_non_utf8_identity_fixture(tmp_path: Path) -> None:
    scan_root = tmp_path / "tests"
    fixture = scan_root / "fixtures" / "identity" / "synthetic-cat-source.png"
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x80")
    source = scan_root / "test_candidate.py"
    source.write_text("candidate = 'safe'\n", encoding="utf-8")
    json_fixture = scan_root / "fixtures" / "candidate.json"
    json_fixture.write_text("{}\n", encoding="utf-8")
    jsonl_fixture = scan_root / "fixtures" / "candidate.jsonl"
    jsonl_fixture.write_text("{}\n", encoding="utf-8")

    candidates = _files_under(scan_root)

    assert {source, json_fixture, jsonl_fixture}.issubset(candidates)
    assert fixture not in candidates


def test_directory_scan_still_detects_banned_python_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = tmp_path / "test_candidate.py"
    banned_key = "GOOGLE" + "_API_KEY"
    candidate.write_text(f"legacy_key = {banned_key!r}\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    monkeypatch.setitem(globals(), "SCAN_ROOTS", (tmp_path,))

    with pytest.raises(AssertionError, match="test_candidate.py"):
        test_current_runtime_scripts_and_validation_guidance_have_no_google_residue()


def test_current_runtime_scripts_and_validation_guidance_have_no_google_residue() -> None:
    matches: list[str] = []
    for root in SCAN_ROOTS:
        for path in _files_under(root):
            text = path.read_text(encoding="utf-8")
            for banned in BANNED:
                if banned in text:
                    matches.append(f"{path.relative_to(ROOT)}: {banned}")

    assert matches == []


def test_lock_has_no_google_model_sdk_package_entry() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    package_names = {package.get("name") for package in lock.get("package", [])}

    assert "google" + "-genai" not in package_names
