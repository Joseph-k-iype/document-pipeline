import json
from datetime import datetime

import pytest
from monitoring_audit.config import MonitoringAuditConfig
from monitoring_audit.contracts import AuditContext, AuditRecord
from monitoring_audit.metadata import sanitize_metadata
from pydantic import ValidationError


def test_metadata_drops_sensitive_keys_values_and_bounds_nested_data():
    result = sanitize_metadata(
        {
            "count": 4,
            "prompt": "private",
            "location": "/private/path",
            "safe": {"url": "https://example.com/?token=secret", "count": 3},
            "nested": list(range(200)),
            "text": "hello",
        }
    )
    assert result["count"] == 4
    assert result["safe"] == {"count": 3, "redacted_fields": 1}
    assert len(result["nested"]) == 128
    assert "prompt" not in result and "location" not in result and "text" not in result
    assert result["redacted_fields"] >= 3
    assert (
        len(json.dumps(sanitize_metadata({"a": "a" * 10000}), ensure_ascii=False).encode()) <= 8192
    )


def test_metadata_allowlist_does_not_override_security_and_handles_cycles():
    cyclic = {}
    cyclic["cycle"] = cyclic
    assert "password" not in sanitize_metadata({"password": "x"}, allowed_keys={"password"})
    result = sanitize_metadata({"cycle": cyclic, "count": 2}, max_depth=2)
    assert result["count"] == 2
    assert sanitize_metadata({"count": 1, "other": 2}, allowed_keys={"count"}) == {
        "count": 1,
        "redacted_fields": 1,
    }


def test_audit_record_is_deeply_immutable_and_serializes_stably():
    source = {"count": 2, "nested": {"values": [1, 2]}}
    record = AuditRecord(
        event_name="processing.completed",
        action="process",
        context=AuditContext(tenant_id="tenant-a"),
        attributes=source,
    )
    source["count"] = 8
    assert record.attributes["count"] == 2
    with pytest.raises(TypeError):
        record.attributes["count"] = 3
    with pytest.raises(TypeError):
        record.attributes["nested"]["values"] = []
    with pytest.raises(ValidationError):
        record.action = "changed"
    assert record.model_dump(mode="json")["attributes"]["nested"]["values"] == [1, 2]
    assert record.model_dump_json() == record.model_dump_json()
    with pytest.raises(ValidationError):
        AuditContext(tenant_id="https://host/?password=secret")
    with pytest.raises(ValidationError):
        AuditRecord(event_name="x", action="x", occurred_at=datetime(2026, 1, 1))


def test_configuration_layers_explicit_file_environment_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("MA_TRACING", "false")
    monkeypatch.setenv("MA_PAGE_SPAN_LIMIT", "12")
    path = tmp_path / "monitoring.json"
    path.write_text(json.dumps({"tracing": True, "service_name": "from-file"}))
    config = MonitoringAuditConfig.from_file(path, service_name="explicit")
    assert config.tracing is True
    assert config.page_span_limit == 12
    assert config.service_name == "explicit"
    assert MonitoringAuditConfig.from_env().tracing is False
    with pytest.raises(ValidationError):
        MonitoringAuditConfig(page_span_limit=-1)
    with pytest.raises(ValidationError):
        MonitoringAuditConfig(unknown=True)


def test_redaction_is_idempotent_and_token_measurements_are_numeric():
    sanitized = sanitize_metadata(
        {"prompt": "private", "input_tokens": 5, "usage_input_tokens": "secret"}
    )
    assert sanitized["input_tokens"] == 5
    assert "usage_input_tokens" not in sanitized
    assert sanitize_metadata(sanitized) == sanitized
    record = AuditRecord(event_name="x", action="x")
    with pytest.raises(TypeError):
        record.attributes["extra"] = True


def test_model_identifier_allows_provider_namespace_without_arbitrary_paths():
    assert sanitize_metadata({"model": "openai/text-embedding-3-small"}) == {
        "model": "openai/text-embedding-3-small",
    }
    assert "model" not in sanitize_metadata({"model": "/private/model"})
    assert "model" not in sanitize_metadata({"model": "https://example.com/model?token=secret"})


def test_file_exporter_config_has_no_plaintext_credentials_and_rejects_unsafe_endpoint(tmp_path):
    path = tmp_path / "monitoring.json"
    path.write_text(
        json.dumps(
            {
                "otlp": {
                    "endpoint": "https://collector.example:4318",
                    "headers_env": "OTEL_AUTH_HEADERS",
                },
                "metrics_transport": "prometheus",
            }
        )
    )
    config = MonitoringAuditConfig.from_file(path)
    assert config.otlp.endpoint == "https://collector.example:4318"
    assert config.metrics_transport == "prometheus"
    with pytest.raises(ValidationError):
        MonitoringAuditConfig(otlp={"endpoint": "https://user:secret@collector/?token=secret"})
    with pytest.raises(ValidationError):
        MonitoringAuditConfig(otlp={"headers": {"Authorization": "Bearer secret"}})


def test_basic_credentials_and_assignments_never_survive_metadata_filtering():
    result = sanitize_metadata(
        {
            "reason_code": "Basic dXNlcjpwYXNz",
            "detail": "password=supersecret",
            "note": "api-key: private",
            "count": 1,
        }
    )
    assert result == {"count": 1, "redacted_fields": 3}
