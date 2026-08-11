import tomllib
from pathlib import Path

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


def _files_under(path: Path) -> tuple[Path, ...]:
    if path.is_file():
        return (path,)
    return tuple(
        candidate
        for candidate in path.rglob("*")
        if candidate.is_file() and "__pycache__" not in candidate.parts
    )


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
