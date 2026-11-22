"""Bounded source cycles with atomic capture/event/checkpoint acceptance."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from uuid import uuid4

from .artifacts import MemoryArtifactStore
from .connectors import FilesystemConnector
from .contracts import (
    SourceChangeEvent,
    SourceEntry,
    SourceRegistration,
    SyncCheckpoint,
    SyncContext,
    SyncLimits,
    SyncReport,
    fingerprint,
)
from .stores import FenceLost, MemorySyncStore


class SyncClient:
    def __init__(
        self, *, store=None, artifact_store=None, connectors=None, authorizer=None, monitor=None
    ):
        self.store = store if store is not None else MemorySyncStore()
        self.artifact_store = (
            artifact_store if artifact_store is not None else MemoryArtifactStore()
        )
        self.connectors = dict(connectors or {})
        self.authorizer, self.monitor = authorizer, monitor
        if self.store.durable and not self.artifact_store.durable:
            raise ValueError("Durable synchronization requires durable captured artifacts")

    def _authorize(self, action, source, context):
        if (
            self.authorizer
            and self.authorizer(action=action, target=source, context=context) is not True
        ):
            raise PermissionError("Current host policy denied source synchronization")

    def register(self, registration, *, context):
        registration = SourceRegistration.model_validate(registration)
        context = SyncContext.model_validate(context)
        self._authorize("source.register", registration.id, context)
        with self.store.transaction(context.tenant_id, registration.id) as tx:
            existing = tx.get("registration", "config")
        if registration.kind == "filesystem" and (
            not existing or existing["registration"]["location"] != registration.location
        ):
            # Registration explicitly resolves the host's chosen alias once.
            # Capture never resolves it again after an ancestor is replaced.
            registration = registration.model_copy(
                update={
                    "location": str(Path(registration.location).resolve(strict=True)),
                }
            )
        with self.store.transaction(context.tenant_id, registration.id) as tx:
            old = tx.get("registration", "config")
            value = {
                "registration": registration.model_dump(mode="json"),
                "workspace_id": context.workspace_id,
                "corpus_id": context.corpus_id,
            }
            if old:
                previous = SourceRegistration.model_validate(old["registration"])
                if previous.scope_fingerprint != registration.scope_fingerprint:
                    raise ValueError(
                        "Source location scope is immutable; create a new registration"
                    )
                if any(old[k] != value[k] for k in ("workspace_id", "corpus_id")):
                    raise PermissionError("Source workspace/corpus scope mismatch")
                if previous != registration and previous.revision == registration.revision:
                    raise ValueError("Changed registration requires a new revision")
            tx.put("registration", "config", value)
        return registration

    def registration(self, source_id, *, context):
        self._authorize("source.read", source_id, context)
        with self.store.transaction(context.tenant_id, source_id) as tx:
            value = tx.get("registration", "config")
        if not value:
            raise KeyError(source_id)
        if value["workspace_id"] != context.workspace_id or value["corpus_id"] != context.corpus_id:
            raise PermissionError("Source workspace/corpus scope mismatch")
        return SourceRegistration.model_validate(value["registration"])

    def _connector(self, registration):
        connector = self.connectors.get(registration.id)
        if connector is None and registration.kind == "filesystem":
            connector = FilesystemConnector(registration)
        if connector is None:
            raise ValueError("S3 requires an explicitly injected S3Connector/client")
        if connector.registration != registration:
            raise ValueError("Connector configuration does not match registration")
        return connector

    def _event(self, tx, registration, context, key, current, action, artifact=None):
        state = tx.get("checkpoint", "state")
        sequence = state.get("sequence", 0) + 1
        state["sequence"] = sequence
        tx.put("checkpoint", "state", state)
        previous = current.get("artifact")
        if not current.get("lifecycle_id") or current.get("deleted"):
            lifecycle = uuid4().hex
            document = (
                "doc_" + fingerprint([context.tenant_id, registration.id, key, lifecycle])[:40]
            )
            version = 1
        else:
            lifecycle, document, version = (
                current["lifecycle_id"],
                current["document_id"],
                current["version"] + 1,
            )
        event = SourceChangeEvent(
            id=fingerprint([context.tenant_id, registration.id, sequence]),
            tenant_id=context.tenant_id,
            source_id=registration.id,
            sequence=sequence,
            key=key,
            document_id=document,
            lifecycle_id=lifecycle,
            version=version,
            action=action,
            artifact=artifact,
            previous_artifact=previous,
            content_changed=(not previous or not artifact or previous["sha256"] != artifact.sha256),
            upstream_revision=current.get("upstream_revision"),
            media_type=current.get("media_type"),
            registration_revision=registration.revision,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
            policy_revision=context.policy_revision,
        )
        tx.put(
            "event", f"{sequence:020d}", {"event": event.model_dump(mode="json"), "receipt": None}
        )
        tx.put("pending", f"{sequence:020d}", {"event": event.model_dump(mode="json")})
        if action in ("deleted", "revoked"):
            tx.put("withdrawal", f"{sequence:020d}", {"event": event.model_dump(mode="json")})
        return event

    def sync_once(self, source_id, *, context, limits=None):
        from monitoring_audit.monitor import get_monitor

        monitor = self.monitor or get_monitor()
        with monitor.operation("knowledge_sources.sync", component="sources") as observation:
            report = self._sync_once(source_id, context=context, limits=limits)
            observation.record(count=report.observed, size_bytes=report.captured_bytes)
            return report

    def _sync_once(self, source_id, *, context, limits=None):
        context = SyncContext.model_validate(context)
        limits = SyncLimits.model_validate(limits or {})
        self._authorize("source.sync", source_id, context)
        registration = self.registration(source_id, context=context)
        if not registration.enabled:
            return SyncReport(source_id=source_id, scan_id=None, state="disabled")
        connector = self._connector(registration)
        owner = uuid4().hex
        fence = self.store.claim(context.tenant_id, source_id, owner, seconds=limits.lease_seconds)
        deadline = time.monotonic() + limits.max_seconds
        events, failures, observed, captured = [], [], 0, 0

        def transaction():
            return self.store.fenced(context.tenant_id, source_id, owner, fence)

        def chunks(entry):
            renew_at = time.monotonic() + limits.lease_seconds / 3
            for chunk in connector.capture(entry):
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError("Capture deadline exhausted")
                if now >= renew_at:
                    self.store.renew(
                        context.tenant_id, source_id, owner, fence, seconds=limits.lease_seconds
                    )
                    renew_at = now + limits.lease_seconds / 3
                yield chunk

        try:
            with transaction() as tx:
                state = tx.get("checkpoint", "state") or {"sequence": 0}
                if state.get("phase") in (None, "complete"):
                    state.update(
                        scan_id=uuid4().hex,
                        phase="listing",
                        after="",
                        registration_revision=registration.revision,
                    )
                    tx.put("work", "list:", {"directory": "", "cursor": None})
                if state["registration_revision"] != registration.revision:
                    raise ValueError(
                        "Registration changed during scan; restore pinned configuration"
                    )
                tx.put("checkpoint", "state", state)
            while observed < limits.max_entries and time.monotonic() < deadline:
                self._authorize("source.sync", source_id, context)
                self.store.renew(
                    context.tenant_id, source_id, owner, fence, seconds=limits.lease_seconds
                )
                with transaction() as tx:
                    state = tx.get("checkpoint", "state")
                    tasks = tx.page("work", limit=1)
                if state["phase"] == "listing" and tasks:
                    task_key, task = tasks[0]
                    try:
                        page = connector.list_page(
                            task["cursor"],
                            directory=task["directory"],
                            limit=limits.max_entries - observed,
                        )
                    except Exception:
                        failures.append({"code": "listing_unavailable", "retryable": True})
                        break
                    # Every page is small. Bodies are streamed separately and the page
                    # cursor is committed only with durable retries for every failure.
                    for directory in page.directories:
                        with transaction() as tx:
                            tx.put(
                                "work",
                                "list:" + directory,
                                {"directory": directory, "cursor": None},
                            )
                        observed += 1
                    for entry in page.entries:
                        observed += 1
                        try:
                            if hasattr(connector, "prepare_capture"):
                                entry = connector.prepare_capture(entry)

                            if entry.size_bytes > limits.max_source_bytes:
                                raise ValueError("Source exceeds byte limit")
                            remaining = limits.max_capture_bytes - captured
                            artifact = self.artifact_store.put_stream(
                                chunks(entry),
                                tenant_id=context.tenant_id,
                                max_bytes=min(limits.max_source_bytes, remaining),
                            )
                            captured += artifact.size_bytes
                            self._authorize("source.accept", source_id, context)
                            with transaction() as tx:
                                accepted = self._accept(
                                    tx, entry, artifact, registration, context, state["scan_id"]
                                )
                            if accepted:
                                events.append(accepted)
                        except (FenceLost, PermissionError):
                            raise
                        except Exception:
                            failures.append(
                                {
                                    "code": "capture_unavailable",
                                    "key_ref": fingerprint(entry.key),
                                    "retryable": True,
                                }
                            )
                            with transaction() as tx:
                                current = tx.get("inventory", entry.key)
                                if current:
                                    tx.put(
                                        "inventory",
                                        entry.key,
                                        {**current, "seen_scan": state["scan_id"]},
                                    )
                                tx.put("retry", entry.key, entry.model_dump(mode="json"))
                    with transaction() as tx:
                        if page.complete:
                            tx.delete("work", task_key)
                        else:
                            tx.put("work", task_key, {**task, "cursor": page.cursor})
                    continue
                if state["phase"] == "listing":
                    with transaction() as tx:
                        state = tx.get("checkpoint", "state")
                        state["phase"] = "reconcile"
                        tx.put("checkpoint", "state", state)
                    continue
                if state["phase"] == "reconcile":
                    with transaction() as tx:
                        candidates = tx.page(
                            "inventory", after=state["after"], limit=limits.max_entries - observed
                        )
                    if not candidates:
                        with transaction() as tx:
                            state = tx.get("checkpoint", "state")
                            state["phase"] = "complete"
                            tx.put("checkpoint", "state", state)
                        break
                    for key, current in candidates:
                        observed += 1
                        if current["seen_scan"] != state["scan_id"] and not current.get("deleted"):
                            try:
                                absent = not connector.exists(key)
                            except Exception:
                                failures.append(
                                    {
                                        "code": "absence_unknown",
                                        "key_ref": fingerprint(key),
                                        "retryable": True,
                                    }
                                )
                                return self._report(
                                    source_id,
                                    state,
                                    events,
                                    failures,
                                    observed,
                                    captured,
                                    continuation=True,
                                )
                            if absent:
                                self._authorize("source.withdraw", source_id, context)
                                with transaction() as tx:
                                    event = self._event(
                                        tx, registration, context, key, current, "deleted"
                                    )
                                    tx.put(
                                        "inventory",
                                        key,
                                        {**current, "deleted": True, "version": event.version},
                                    )
                                    tx.delete("retry", key)
                                events.append(event)
                        with transaction() as tx:
                            state = tx.get("checkpoint", "state")
                            state["after"] = key
                            tx.put("checkpoint", "state", state)
                    continue
                break
            # Retry failed captures using fresh metadata; never silently discard them.
            if observed < limits.max_entries and not failures and time.monotonic() < deadline:
                with transaction() as tx:
                    retries = tx.page("retry", limit=limits.max_entries - observed)
                for key, raw in retries:
                    if time.monotonic() >= deadline:
                        break
                    observed += 1
                    try:
                        if not connector.exists(key):
                            with transaction() as tx:
                                tx.put(
                                    "issue",
                                    fingerprint([state["scan_id"], key]),
                                    {
                                        "code": "capture_source_disappeared",
                                        "key_ref": fingerprint(key),
                                    },
                                )
                                tx.delete("retry", key)
                            continue
                        entry = SourceEntry.model_validate(raw)
                        artifact = self.artifact_store.put_stream(
                            chunks(entry),
                            tenant_id=context.tenant_id,
                            max_bytes=min(
                                limits.max_source_bytes, limits.max_capture_bytes - captured
                            ),
                        )
                        captured += artifact.size_bytes
                        self._authorize("source.accept", source_id, context)
                        with transaction() as tx:
                            accepted = self._accept(
                                tx, entry, artifact, registration, context, state["scan_id"]
                            )
                        if accepted:
                            events.append(accepted)
                    except (FenceLost, PermissionError):
                        raise
                    except Exception:
                        failures.append(
                            {
                                "code": "capture_retry_unavailable",
                                "key_ref": fingerprint(key),
                                "retryable": True,
                            }
                        )
            with transaction() as tx:
                state = tx.get("checkpoint", "state")
                pending_retry = bool(tx.page("retry", limit=1))
            return self._report(
                source_id,
                state,
                events,
                failures,
                observed,
                captured,
                continuation=state["phase"] != "complete" or pending_retry,
            )
        finally:
            self.store.release(context.tenant_id, source_id, owner, fence)

    def _accept(self, tx, entry, artifact, registration, context, scan_id):
        current = tx.get("inventory", entry.key) or {}
        event = None
        changed = current.get("artifact", {}).get("sha256") != artifact.sha256
        if (
            not current
            or current.get("deleted")
            or changed
            or current.get("upstream_revision") != entry.revision
            or current.get("captured_revision") != (entry.version_id or entry.revision)
        ):
            event_current = {
                **current,
                "upstream_revision": entry.version_id or entry.revision,
                "media_type": entry.media_type,
            }
            action = "added" if not current or current.get("deleted") else "updated"
            event = self._event(
                tx, registration, context, entry.key, event_current, action, artifact
            )
            current = {**event.model_dump(mode="json"), "deleted": False}
        tx.put(
            "inventory",
            entry.key,
            {
                **current,
                "seen_scan": scan_id,
                "artifact": artifact.model_dump(mode="json"),
                "upstream_revision": entry.revision,
                "captured_revision": entry.version_id or entry.revision,
            },
        )
        tx.delete("retry", entry.key)
        return event

    def _report(self, source_id, state, events, failures, observed, captured, *, continuation):
        return SyncReport(
            source_id=source_id,
            scan_id=state["scan_id"],
            state="partial" if continuation or failures else "complete",
            inventory_complete=state["phase"] == "complete",
            events=tuple(events),
            failures=tuple(failures),
            observed=observed,
            captured_bytes=captured,
            continuation=continuation,
            durability="durable"
            if self.store.durable and self.artifact_store.durable
            else "memory",
        )

    async def async_once(self, source_id, **kwargs):
        # The worker keeps its lease until the underlying capture finishes. Cancelling
        # the awaiting task does not pretend that an in-flight I/O has stopped.
        return await asyncio.to_thread(self.sync_once, source_id, **kwargs)

    def pending(self, source_id, *, context, after=0, limit=100, withdrawals_only=False):
        self.registration(source_id, context=context)
        self._authorize("source.events", source_id, context)
        with self.store.transaction(context.tenant_id, source_id) as tx:
            rows = tx.page(
                "withdrawal" if withdrawals_only else "pending", after=f"{after:020d}", limit=limit
            )
        return tuple(SourceChangeEvent.model_validate(row["event"]) for _, row in rows)

    def checkpoint(self, source_id, *, context):
        self.registration(source_id, context=context)
        with self.store.transaction(context.tenant_id, source_id) as tx:
            value = tx.get("checkpoint", "state")
        if value is None:
            return None
        return SyncCheckpoint(
            source_id=source_id,
            **{
                key: value[key] for key in ("scan_id", "phase", "sequence", "registration_revision")
            },
        )

    def revoke(self, source_id, key, *, context):
        self._authorize("source.revoke", source_id, context)
        registration = self.registration(source_id, context=context)
        owner = uuid4().hex
        fence = self.store.claim(context.tenant_id, source_id, owner)
        try:
            with self.store.fenced(context.tenant_id, source_id, owner, fence) as tx:
                current = tx.get("inventory", key)
                if not current or current.get("deleted"):
                    raise ValueError("Revocation requires an observed live source")
                if current.get("revoked"):
                    return SourceChangeEvent.model_validate(
                        tx.get("event", f"{current['sequence']:020d}")["event"]
                    )
                event = self._event(tx, registration, context, key, current, "revoked")
                tx.put(
                    "inventory",
                    key,
                    {
                        **current,
                        "revoked": True,
                        "version": event.version,
                        "sequence": event.sequence,
                    },
                )
            return event
        finally:
            self.store.release(context.tenant_id, source_id, owner, fence)

    def acknowledge(self, event, *, context, receipt):
        self.registration(event.source_id, context=context)
        self._authorize("source.acknowledge", event.source_id, context)
        if event.tenant_id != context.tenant_id:
            raise PermissionError("Event tenant mismatch")
        with self.store.transaction(context.tenant_id, event.source_id) as tx:
            key = f"{event.sequence:020d}"
            row = tx.get("event", key)
            if not row or row["event"] != event.model_dump(mode="json"):
                raise ValueError("Event does not match captured source change")
            if row["receipt"] is not None and row["receipt"] != receipt:
                raise ValueError("Conflicting event acknowledgement")
            tx.put("event", key, {**row, "receipt": receipt})
            tx.delete("pending", key)
            tx.delete("withdrawal", key)
