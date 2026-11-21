import pytest


def test_runtime_requires_explicit_postgres_instead_of_local_fallback(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings

    with pytest.raises(SecurityPolicyError, match="PostgreSQL"):
        DocumentRuntime(RuntimeSettings(data_dir=tmp_path))
    assert not list(tmp_path.glob("*.db"))


def test_ledger_rejects_non_postgres_before_connecting():
    from knowledge_docs.runtime.ledger import Ledger

    with pytest.raises(ValueError, match="PostgreSQL"):
        Ledger("mysql://invalid.invalid/unused")


def test_projection_accumulation_uses_session_local_postgres_storage(postgres_engine):
    from sqlalchemy import inspect

    from knowledge_docs.runtime.projections import ProjectionAccumulator

    before = inspect(postgres_engine).get_table_names()
    with ProjectionAccumulator(engine=postgres_engine) as accumulation:
        accumulation.add_rows(
            [
                dict(chunk_id="é", document_id="d", tenant_id="t", text="a", acl_terms=["x"]),
                dict(chunk_id="z", document_id="d", tenant_id="t", text="b", acl_terms=["x"]),
            ]
        )
        first = accumulation.finish()
        assert first["count"] == 2
        assert inspect(postgres_engine).get_table_names() == before
    with ProjectionAccumulator(engine=postgres_engine) as accumulation:
        accumulation.add_rows(
            [
                dict(chunk_id="z", document_id="d", tenant_id="t", text="b", acl_terms=["x"]),
                dict(chunk_id="é", document_id="d", tenant_id="t", text="a", acl_terms=["x"]),
            ]
        )
        assert accumulation.finish() == first


def test_postgres_projection_batches_rows_without_per_item_round_trips(postgres_engine):
    from sqlalchemy import event

    from knowledge_docs.runtime.projections import ProjectionAccumulator

    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    with ProjectionAccumulator(engine=postgres_engine) as accumulation:
        event.listen(postgres_engine, "before_cursor_execute", capture)
        try:
            accumulation.add_rows(
                dict(chunk_id=f"c-{i}", document_id="d", tenant_id="t", text="a", acl_terms=["x"])
                for i in range(1000)
            )
        finally:
            event.remove(postgres_engine, "before_cursor_execute", capture)
        assert len(statements) < 15
        assert accumulation.finish()["count"] == 1000
