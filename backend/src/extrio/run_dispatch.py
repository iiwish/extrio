"""Shared run creation for interactive requests and autonomous workers."""

import copy
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from extrio import access_profiles as profiles
from extrio import network_controls as network
from extrio.bounded_recovery import lock_control, tick
from extrio.collection_workflows import lock_collector
from extrio.collector_lifecycle import LifecycleError, source_execution_digest
from extrio.contracts import ContractBundle
from extrio.integrity import IntegrityError, verify_rule_attestation
from extrio.store import Store, payload_hash, stable_id, utc_now
from extrio.store_dialect import DialectConnection

logger = logging.getLogger(__name__)


def run_slot(spec):
    if "browser" in (spec["sourceContext"].get("transport"), (spec["collect"].get("detail") or {}).get("transport")):
        return "browser"
    return "http"


class RunStartError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass
class RunDispatcher:
    store: Store
    contracts: ContractBundle
    tenant_id: str

    def dispatch_schedules(self) -> None:
        self.store.claim_due_schedules()
        for occurrence in self.store.pending_schedule_occurrences():
            try:
                self.dispatch_schedule_occurrence(occurrence)
            except Exception:
                logger.exception("Schedule occurrence dispatch failed: %s", occurrence["occurrenceKey"])

    def dispatch_recovery(self) -> None:
        tick(self.store, self.create_run_operation)

    def dispatch_schedule_occurrence(self, occurrence: dict[str, Any]) -> None:
        store = self.store

        with store.transaction() as connection:
            # Match recovery tick lock order. A concurrent tick must not cause a
            # spurious SOURCE_RECOVERY_ACTIVE skip in guard_source_work.
            lock_control(store, connection)
            blocker = None
            try:
                lock_collector(store, connection, occurrence["collectorId"])
            except LifecycleError as exc:
                blocker = exc
            row = connection.execute(
                "SELECT status FROM schedule_occurrences WHERE occurrence_key=?"
                + (" FOR UPDATE" if store.dialect.name == "postgresql" else ""),
                (occurrence["occurrenceKey"],),
            ).fetchone()
            if not row or row["status"] != "claimed":
                return
            try:
                if blocker:
                    raise blocker
                schedule = store._decode(
                    connection.execute(
                        "SELECT data FROM collector_schedules WHERE id=? AND collector_id=?",
                        (occurrence["scheduleId"], occurrence["collectorId"]),
                    ).fetchone()
                )
                if not schedule or not schedule["enabled"]:
                    raise RunStartError("SCHEDULE_DISABLED", "Schedule is disabled")
                seed = f"{schedule['id']}\n{schedule['revision']}\n{occurrence['scheduledAt']}"
                if occurrence["occurrenceKey"] != f"occurrence_{payload_hash(seed)[:32]}":
                    raise RunStartError("SCHEDULE_CHANGED", "Schedule revision changed")
                operation = self.create_run_operation(occurrence["collectorId"], connection)
            except (RunStartError, LifecycleError) as exc:
                store.finish_schedule_occurrence(
                    occurrence["occurrenceKey"],
                    status="skipped",
                    run_id=None,
                    reason=exc.code,
                    connection=connection,
                )
            else:
                # The job and its receipt commit together; an interrupted dispatch remains pending.
                store.finish_schedule_occurrence(
                    occurrence["occurrenceKey"],
                    status="dispatched",
                    run_id=operation["resourceId"],
                    reason=None,
                    connection=connection,
                )

    def verified_run_integrity(self, collector: dict[str, Any], connection: DialectConnection | None = None) -> dict[str, Any]:
        store = self.store
        rule_version_id = collector.get("activeRuleVersion")
        rule_version = store.get_rule_version(rule_version_id, connection) if rule_version_id else None
        attestation = store.latest_rule_attestation(rule_version_id, connection) if rule_version_id else None
        signing_key = store.get_signing_key(attestation["keyId"], connection) if attestation else None
        if not rule_version or not attestation or not signing_key:
            raise IntegrityError("published rule does not have a complete integrity bundle")
        verified = verify_rule_attestation(
            spec=rule_version["gatherSpec"],
            attestation=attestation,
            signing_key=signing_key,
            contracts=self.contracts,
            expected_rule_version_id=rule_version_id,
            expected_tenant_id=self.tenant_id,
        )
        if ref := rule_version["gatherSpec"]["sourceContext"].get("accessProfileRef"):
            try:
                if connection is not None:
                    profiles.resolve(store, connection, ref, collector["sourceUrl"])
                else:
                    with store.connect() as conn:
                        profiles.resolve(store, conn, ref, collector["sourceUrl"])
            except profiles.ProfileError as exc:
                raise RunStartError(exc.code, "来源凭据不可用，请管理员更新凭据或检查规则版本。") from exc
            verified["accessProfileRef"] = ref
        return {**verified, "ruleVersionId": rule_version_id}

    def create_run_operation(
        self,
        collector_id: str,
        connection: DialectConnection | None = None,
        *,
        audit: dict | None = None,
        retry_rejected: bool = False,
        retry_item: dict | None = None,
        recovery_batch_id: str | None = None,
        request_limit: int | None = None,
    ) -> dict[str, Any]:
        store = self.store
        collector = store.get_collector(collector_id, connection)
        if not collector:
            raise RunStartError("COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        if collector.get("lifecycle", "active") == "archived":
            raise RunStartError("COLLECTOR_ARCHIVED", "请先恢复采集来源")
        if collector.get("pendingCollectionVersion"):
            raise RunStartError("MIGRATION_ALREADY_ACTIVE", "请完成字段迁移审核并发布规则，或放弃迁移")
        if collector["status"] != "published" or not collector["activeRuleVersion"]:
            raise RunStartError("RULE_NOT_PUBLISHED", "Collector 没有可执行的已发布规则")
        try:
            integrity = self.verified_run_integrity(collector, connection)
        except IntegrityError as exc:
            raise RunStartError(exc.code, str(exc)) from exc
        try:
            config, endpoints = network.plan(
                store, collector_id, bool(integrity.get("accessProfileRef") or profiles.collector_ref(collector)), connection
            )
        except network.NetworkError as exc:
            raise RunStartError(exc.code, "请检查来源出口策略及代理可用性。") from None
        if store.has_active_run(collector_id, connection):
            raise RunStartError("RUN_ALREADY_ACTIVE", "Collector 已有进行中的 Run")
        collector = store.ensure_collection_policy(collector_id, connection)
        policy = collector["collectionPolicy"]
        from extrio.coverage import valid_progress

        observed = policy.get("checkpointMode") == "observed"
        progress = collector.get("coverageProgress")
        if not observed or not valid_progress(progress, integrity["ruleDigest"], policy["id"]):
            progress = None
        retry_records = None
        if retry_rejected:
            if retry_item is not None:
                if retry_item["decision"] != "rejected":
                    raise RunStartError("ITEM_NOT_REJECTED", "仅拒收记录可以重抓")
                rejected = [retry_item]
            else:
                _, rejected = store.rejected_entities(
                    collector_id,
                    connection,
                    limit=min(policy["maxItems"], collector["candidate"]["gatherSpec"]["collect"]["budget"]["maxItems"]),
                )
            if not rejected:
                raise RunStartError("NO_REJECTED_ITEMS", "没有待重新处理的拒收项")
            retry_records = [
                item["lineage"].get("listRecord")
                or {
                    "detailUrl": (item.get("extractedData") or {}).get("detailUrl") or item.get("sourceUrl"),
                    "listTitle": item["listTitle"],
                }
                for item in rejected
            ]
            if retry_item is not None:
                for url in (retry_item.get("sourceUrl"), retry_records[0].get("detailUrl")):
                    try:
                        if not isinstance(url, str):
                            raise ValueError
                        parts = urlsplit(url)
                        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                                or parts.port == 0 or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url)):
                            raise ValueError
                    except ValueError as exc:
                        raise RunStartError("INVALID_SOURCE_URL", "拒收记录缺少有效的来源 URL", 422) from exc
        checkpoint = store.get_checkpoint(collector_id, connection)
        if observed and checkpoint and checkpoint.get("ruleDigest") != integrity["ruleDigest"]:
            checkpoint = None
        if checkpoint and checkpoint.get("policyVersionId") == policy["id"]:
            execution_mode = "incremental"
            checkpoint_before = copy.deepcopy(checkpoint)
            window_start = datetime.fromisoformat(checkpoint["watermark"]).date() - timedelta(days=policy["lookbackDays"])
        else:
            execution_mode = "initial"
            checkpoint_before = None
            local_today = datetime.now(ZoneInfo(policy["timezone"])).date()
            window_start = local_today - timedelta(days=policy["initialWindowDays"])
        if progress and not retry_rejected:
            window_start = date.fromisoformat(progress["windowStart"])
        run_id = stable_id("run", uuid.uuid4().hex)
        run = {
            "id": run_id,
            "operationId": None,
            "collectorId": collector_id,
            "collectorName": collector["name"],
            "collectionMode": collector["candidate"]["mode"],
            "egressSummary": network.summary(config["egressPolicy"]["mode"], endpoints[0] if endpoints else None),
            "status": "queued",
            "startedAt": utc_now(),
            "duration": "—",
            "acceptedCount": 0,
            "rejectedCount": 0,
            "pagesFetched": 0,
            "listPagesFetched": 0,
            "detailUrlsDiscovered": 0,
            "detailPagesFetched": 0,
            "recordsOutsideWindow": 0,
            "duplicateDetailUrls": 0,
            "newItems": 0,
            "updatedItems": 0,
            "unchangedItems": 0,
            "paginationStopReason": "not_applicable",
            "ruleVersion": collector["activeRuleVersion"],
            "ruleDigest": integrity["ruleDigest"],
            **({"accessProfileRef": integrity["accessProfileRef"]} if "accessProfileRef" in integrity else {}),
            "ruleAttestationId": integrity["attestationId"],
            "signingKeyId": integrity["keyId"],
            "trustRevision": integrity["trustRevision"],
            "integrityStatus": "verified",
            "policyContextStatus": "fixed",
            "policyVersion": policy["id"],
            "policyDigest": policy["digest"],
            "executionMode": execution_mode,
            "windowStart": window_start.isoformat(),
            "checkpointBefore": checkpoint_before,
            "checkpointAfter": None,
            "artifactMode": "sampled",
            "summary": "等待 Crawlee Worker 执行。",
            "recoveryAction": "无需操作。",
            "items": [],
            **(
                {
                    "coverageMode": "observed",
                    "coverageProgressBefore": progress,
                    "coverageProgressAfter": None,
                    "pendingQualityCount": store.rejected_entities(collector_id, connection, limit=1)[0],
                }
                if observed
                else {}
            ),
            **({"runPurpose": "retry_rejected"} if retry_rejected else {}),
            **({"recoveryBatchId": recovery_batch_id, "sourceRequestLimit": request_limit} if recovery_batch_id else {}),
        }
        operation = store.create_async_command(
            kind="run",
            audit=audit,
            collector_id=collector_id,
            expected_source_digest=source_execution_digest(collector),
            resource_type="run",
            resource_id=run_id,
            job_payload={
                "collectorId": collector_id,
                "runId": run_id,
                "integrity": integrity,
                "slot": run_slot(collector["candidate"]["gatherSpec"]),
                "policyVersionId": policy["id"],
                "policyDigest": policy["digest"],
                "checkpointBefore": checkpoint_before,
                **({"retryRecords": retry_records} if retry_records is not None else {}),
                **({"recoveryBatchId": recovery_batch_id, "maxJobAttempts": 1} if recovery_batch_id else {}),
            },
            run=run,
            connection=connection,
        )
        return operation
