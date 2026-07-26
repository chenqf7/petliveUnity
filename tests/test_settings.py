from pet_companion.settings import Settings


def test_google_api_key_is_secret() -> None:
    raw_key = "super-secret-test-key"
    settings = Settings(google_api_key=raw_key)

    assert raw_key not in repr(settings)
    assert raw_key not in settings.model_dump_json()
    assert settings.google_api_key.get_secret_value() == raw_key
