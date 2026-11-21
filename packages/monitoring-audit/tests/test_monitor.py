import asyncio

import pytest
from monitoring_audit.config import MonitoringAuditConfig, RuleConfig
from monitoring_audit.monitor import Monitor, current_operation


def test_item_caps_shared_across_child_operations_and_summary():
    events = []
    monitor = Monitor(MonitoringAuditConfig(page_span_limit=2), event_handler=events.append)
    with monitor.operation("pipeline", component="pipeline"):
        for _ in range(3):
            with monitor.operation("parse", component="parser"):
                with monitor.item("page", item_id="page-1"):
                    pass
    summary = [e for e in events if e["event_name"] == "operation.completed"][-1]
    assert summary["attributes"]["page_observed"] == 3
    assert summary["attributes"]["page_emitted"] == 2
    assert summary["attributes"]["page_suppressed"] == 1
    assert current_operation() is None


async def test_async_context_isolation_and_failure_message_not_recorded():
    events = []
    monitor = Monitor(event_handler=events.append)

    async def one(name):
        with monitor.operation("parse", component="parser", context={"run_id": name}):
            await asyncio.sleep(0)
            assert current_operation().context.run_id == name

    await asyncio.gather(one("one"), one("two"))
    with pytest.raises(ValueError), monitor.operation("parse", component="parser"):
        raise ValueError("Bearer super-secret document contents")
    assert "super-secret" not in str(events)
    assert [e for e in events if e["event_name"] == "operation.failed"]
    assert current_operation() is None


def test_rule_findings_without_tracing_and_handler_failure_is_safe():
    events = []
    config = MonitoringAuditConfig(
        tracing=False,
        rules=(
            RuleConfig(
                name="slow-stage",
                measurement="duration_seconds",
                threshold=0,
            ),
        ),
    )
    monitor = Monitor(config, event_handler=events.append)
    with monitor.operation("chunk", component="chunking"):
        pass
    finding = next(e for e in events if e["event_name"] == "diagnostic.finding")
    assert finding["attributes"]["rule_name"] == "slow-stage"
    assert finding["attributes"]["observed_value"] >= 0
    assert finding["attributes"]["threshold"] == 0
    broken = Monitor(event_handler=lambda event: (_ for _ in ()).throw(RuntimeError("secret")))
    with broken.operation("parse", component="parser"):
        pass
    assert broken.health()["emission_failures"] > 0


def test_component_disabled_skips_handler_and_rules():
    events = []
    with Monitor(
        MonitoringAuditConfig(components=("embedding",)), event_handler=events.append
    ).operation("parse", component="parser"):
        pass
    assert events == []


def test_broken_backend_never_replaces_result_or_original_error():
    from contextlib import contextmanager

    class Broken:
        @contextmanager
        def span(self, *args):
            try:
                yield None
            finally:
                raise RuntimeError("export failed")

        def correlation(self, span):
            return {}

        def log(self, event):
            pass

        def measure(self, *args):
            pass

        def end_status(self, *args):
            raise RuntimeError("status failed")

    monitor = Monitor()
    monitor._adapter = Broken()
    monitor._adapter_checked = True
    with monitor.operation("parse", component="parser"):
        result = 42
    assert result == 42
    with pytest.raises(ValueError, match="original"):
        with monitor.operation("parse", component="parser"):
            raise ValueError("original")
    assert current_operation() is None


def test_nested_monitor_cannot_expand_root_item_budget():
    events = []
    root = Monitor(MonitoringAuditConfig(page_span_limit=1), event_handler=events.append)
    inner = Monitor(MonitoringAuditConfig(page_span_limit=10), event_handler=events.append)
    with root.operation("pipeline", component="pipeline"):
        with inner.operation("parse", component="parser"):
            for index in range(3):
                with inner.item("page", ordinal=index):
                    pass
    summary = [e for e in events if e["event_name"] == "operation.completed"][-1]["attributes"]
    assert summary["page_emitted"] == 1
    assert summary["page_suppressed"] == 2


def test_logs_switch_disables_json_destination_without_changing_processing():
    import io

    from monitoring_audit.logging import JSONEventWriter

    output = io.StringIO()
    monitor = Monitor(MonitoringAuditConfig(logs=False), event_handler=JSONEventWriter(output))
    with monitor.operation("parse", component="parser"):
        value = 42
    assert value == 42
    assert output.getvalue() == ""
