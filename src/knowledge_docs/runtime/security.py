from typing import Any

from pydantic import Field
from sqlalchemy import insert, select, update

from ..contracts import Contract
from ..errors import ConflictError, SecurityPolicyError
from .ledger import Ledger, acls, records


class Principal(Contract):
    tenant_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    roles: list[str] = Field(default_factory=lambda: ["viewer"])
    groups: list[str] = Field(default_factory=list)

    def require_role(self, *roles: str):
        if not set(self.roles).intersection(roles):
            raise SecurityPolicyError("Required role is missing")

    @property
    def security_terms(self):
        return [self.actor_id, "*", *[f"group:{g}" for g in self.groups]]


class Authorization:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def epoch(self, tenant: str) -> int:
        record = self.ledger.get("authorization", "epoch", tenant=tenant)
        return record["revision"] if record else 0

    def set_acl(self, document_id: str, *, tenant: str, readers: list[str], deleted: bool = False):
        # Permission epoch and ACL row commit in the same operational transaction.
        with self.ledger.engine.connect() as conn:
            conn.begin()
            try:
                old = (
                    conn.execute(
                        select(records)
                        .where(
                            records.c.tenant == tenant,
                            records.c.kind == "authorization",
                            records.c.id == "epoch",
                        )
                        .with_for_update()
                    )
                    .mappings()
                    .first()
                )
                epoch = old["revision"] + 1 if old else 1
                values: dict[str, Any] = {
                    "tenant": tenant,
                    "kind": "authorization",
                    "id": "epoch",
                    "revision": epoch,
                    "payload": {},
                    "updated_at": str(epoch),
                }
                if old:
                    conn.execute(
                        update(records)
                        .where(
                            records.c.tenant == tenant,
                            records.c.kind == "authorization",
                            records.c.id == "epoch",
                        )
                        .values(**values)
                    )
                else:
                    conn.execute(insert(records).values(**values))
                existing = conn.execute(
                    select(acls).where(acls.c.tenant == tenant, acls.c.document_id == document_id)
                ).first()
                row = {
                    "tenant": tenant,
                    "document_id": document_id,
                    "readers": sorted(set(readers)),
                    "deleted": deleted,
                    "epoch": epoch,
                }
                if existing:
                    conn.execute(
                        update(acls)
                        .where(acls.c.tenant == tenant, acls.c.document_id == document_id)
                        .values(**row)
                    )
                else:
                    conn.execute(insert(acls).values(**row))
                conn.commit()
                return epoch
            except BaseException:
                conn.rollback()
                raise

    def acl(self, tenant: str, document_id: str):
        with self.ledger.engine.connect() as conn:
            row = (
                conn.execute(
                    select(acls).where(acls.c.tenant == tenant, acls.c.document_id == document_id)
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def require_document(self, principal: Principal, document_id: str):
        acl = self.acl(principal.tenant_id, document_id)
        if (
            not acl
            or acl["deleted"]
            or not set(acl["readers"]).intersection(principal.security_terms)
        ):
            raise SecurityPolicyError("Document access denied")

    def authorized_document_ids(self, principal: Principal, *, max_ids=20000):
        """Current allow-list for bounded graph prefilters; never a historical ACL."""
        result = []
        with self.ledger.engine.connect() as conn:
            rows = (
                conn.execution_options(stream_results=True)
                .execute(
                    select(acls.c.document_id, acls.c.readers)
                    .where(acls.c.tenant == principal.tenant_id, acls.c.deleted.is_(False))
                    .order_by(acls.c.document_id)
                )
                .mappings()
            )
            for row in rows:
                if set(row["readers"]).intersection(principal.security_terms):
                    result.append(row["document_id"])
                    if len(result) > max_ids:
                        raise SecurityPolicyError(
                            "Graph authorization prefilter exceeds the supported partition budget"
                        )
        return result

    def check_epoch(self, tenant: str, expected: int):
        if self.epoch(tenant) != expected:
            raise ConflictError(
                "Authorization changed during the request; retry with fresh permissions"
            )

    def search_filter(self, principal: Principal, release_epoch: int, *, max_dirty: int = 10000):
        with self.ledger.engine.connect() as conn:
            rows = (
                conn.execute(
                    select(acls)
                    .where(acls.c.tenant == principal.tenant_id, acls.c.epoch > release_epoch)
                    .limit(max_dirty + 1)
                )
                .mappings()
                .all()
            )
        if len(rows) > max_dirty:
            raise SecurityPolicyError(
                "Permission delta exceeds safe query budget; publish a fresh authorization baseline"
            )
        dirty = [r["document_id"] for r in rows]
        allowed = [
            r["document_id"]
            for r in rows
            if not r["deleted"] and set(r["readers"]).intersection(principal.security_terms)
        ]
        baseline = {
            "bool": {
                "filter": [{"terms": {"acl_terms": principal.security_terms}}],
                "must_not": [{"terms": {"document_id": dirty}}] if dirty else [],
            }
        }
        choices = [baseline]
        if allowed:
            choices.append({"terms": {"document_id": allowed}})
        return {
            "bool": {
                "filter": [
                    {"term": {"tenant_id": principal.tenant_id}},
                    {"bool": {"should": choices, "minimum_should_match": 1}},
                ]
            }
        }
