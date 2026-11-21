def test_dotenv_is_literal_authoritative_and_has_no_import_side_effects(tmp_path, monkeypatch):
    from knowledge_docs.configuration import read_env
    from knowledge_docs.runtime.client import RuntimeSettings

    monkeypatch.setenv("OPENROUTER_MODEL", "process-value")
    config = tmp_path / ".env"
    config.write_text(
        'OPENROUTER_MODEL="file-value"\nOPENROUTER_API_KEY=private-test\nKDOCS_DATA_DIR="path with spaces"\nMINIO_SECRET_KEY="literal$HOME"\n'
    )
    values = read_env(config)
    assert values["MINIO_SECRET_KEY"] == "literal$HOME"
    settings = RuntimeSettings.from_env(config)
    assert settings.openrouter_model == "file-value"
    assert "private-test" not in repr(settings)
    assert "openrouter_api_key" not in settings.model_dump()


def test_optional_chunkers_are_explicit_dotenv_configuration(tmp_path, monkeypatch):
    import pytest
    from pydantic import ValidationError

    from knowledge_docs.runtime.client import RuntimeSettings

    monkeypatch.setenv("KDOCS_CHUNKER_ADAPTERS", "ignored-process-value")
    config = tmp_path / ".env"
    config.write_text("KDOCS_CHUNKER_ADAPTERS=langchain_recursive, chonkie_fast\n")
    assert RuntimeSettings.from_env(config).chunker_adapters == [
        "langchain_recursive",
        "chonkie_fast",
    ]
    config.write_text("KDOCS_CHUNKER_ADAPTERS=\n")
    assert RuntimeSettings.from_env(config).chunker_adapters == []
    with pytest.raises(ValidationError):
        RuntimeSettings(chunker_adapters=["unrecognized-or-tokenizing-strategy"])


def test_isolated_executor_keeps_selected_chunker_configuration():
    from knowledge_docs.runtime.sandbox import IsolatedDocumentExecutor

    selected = ["langchain_recursive"]
    executor = IsolatedDocumentExecutor(chunker_adapters=selected)
    selected.clear()
    assert executor.chunker_adapters == ["langchain_recursive"]


def test_native_extraction_window_profile_loads_and_validates_dotenv(tmp_path):
    import pytest
    from pydantic import ValidationError

    from knowledge_docs.runtime.client import RuntimeSettings

    config = tmp_path / ".env"
    config.write_text("KDOCS_EXTRACTION_WINDOW_CHARS=1800\nKDOCS_EXTRACTION_MAX_WINDOWS=128\n")
    options = RuntimeSettings.from_env(config).extraction_options
    assert options.window_chars == 1800
    assert options.max_windows == 128
    with pytest.raises(ValidationError):
        RuntimeSettings(extraction_options={"window_chars": 128, "overlap_chars": 256})
