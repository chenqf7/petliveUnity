from datetime import UTC, datetime
from pathlib import Path

from pet_companion.identity.gemini_provider import GeminiIdentityProvider
from pet_companion.identity.pipeline import generate_avatar_views
from pet_companion.settings import Settings


def main() -> None:
    settings = Settings()
    api_key = settings.google_api_key.get_secret_value()
    if not api_key.strip():
        raise SystemExit("Set GOOGLE_API_KEY before running the identity bake-off")

    source_path = Path("tests/fixtures/identity/synthetic-cat-source.png")
    if not source_path.exists():
        raise SystemExit(f"Missing fixture: {source_path}")

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    output_dir = Path("artifacts/identity-bakeoff") / run_id
    manifest = generate_avatar_views(
        source=source_path.read_bytes(),
        mime_type="image/png",
        provider=GeminiIdentityProvider(api_key, settings.identity_model),
        output_dir=output_dir,
    )
    print(output_dir / "manifest.json")
    print(manifest)


if __name__ == "__main__":
    main()
