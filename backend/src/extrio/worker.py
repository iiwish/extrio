import asyncio
import copy
import hashlib
import logging
import signal
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from extrio import access_profiles as profiles
from extrio import alert_queue, network_controls, ops_alerts, proxy_pools, run_failure_messages, sites
from extrio.collector_lifecycle import LifecycleError, require_active
from extrio.config import get_settings
from extrio.contracts import ContractBundle
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.delivery import OUTCOME_DELIVERED, WebhookDispatcher
from extrio.egress import Egress
from extrio.explorer import SourceExplorer
from extrio.instance_guard import instance_lock
from extrio.integrity import IntegrityError, canonical_bytes, verify_rule_attestation
from extrio.job_control import JobCancelled, JobLeaseLost, JobTimedOut, finish_resources, owned_transaction, renew_job
from extrio.model_budget import BudgetError
from extrio.model_gateway import CompilationContextError, ModelRepairNotApplicableError, ModelRuleCompiler
from extrio.run_dispatch import RunDispatcher
from extrio.runtime import CrawleeRuntime
from extrio.runtime_health import HEARTBEAT_SECONDS, WorkerHeartbeat, deployment_digest
from extrio.source_network import SourceNetworkError
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, Store, utc_now
from extrio.worker_slots import WorkerSlots

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("extrio.worker")
NORMAL_STOP_REASONS = {"not_applicable", "next_link_exhausted", "time_window_reached", "checkpoint_reached", "max_pages"}
REVISION_FIELDS = ("title", "publishedAt", "content", "buyer", "budget", "region")
DELIVERABLE_CHANGE_TYPES = frozenset({"new", "updated"})
CONSECUTIVE_FAILURE_PAUSE_THRESHOLD = 3


async def _in_thread[T](func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run blocking store work in a thread without stalling the event loop.

    Cancellation still waits for the thread to finish, so a transaction never
    keeps running behind a caller that already moved on (for example to
    ``fail``); ownership races stay resolved by the job row lock and fence.
    """

    work = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.gather(work, return_exceptions=True)
        raise


def _revision_values(item: dict[str, Any], fingerprint_fields: list[str] | None = None) -> dict[str, Any]:
    extracted = item.get("extractedData")
    if isinstance(extracted, dict) and extracted:
        if fingerprint_fields:
            return {field: extracted.get(field) for field in fingerprint_fields}
        return extracted
    return {field: item.get(field) for field in REVISION_FIELDS}


def _change_value(value: Any) -> str:
    text = value if isinstance(value, str) else canonical_bytes(value).decode("utf-8")
    if len(text) <= 300:
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"{text[:160]}… [{len(text)} · sha256:{digest}]"


def classify_items(
    items: list[dict[str, Any]],
    previous_items: list[dict[str, Any]],
    collector_id: str,
    fingerprint_fields: list[str] | None = None,
) -> dict[str, int]:
    latest_by_entity: dict[str, dict[str, Any]] = {}
    for previous in previous_items:
        if (
            previous.get("collectorId") == collector_id
            and previous.get("decision") == "accepted"
            and previous.get("entityKey") not in latest_by_entity
        ):
            latest_by_entity[previous["entityKey"]] = previous

    metrics = {"newItems": 0, "updatedItems": 0, "unchangedItems": 0}
    for item in items:
        if item.get("decision") != "accepted":
            item["changeType"] = None
            continue
        previous = latest_by_entity.get(item["entityKey"])
        if previous is None:
            item["changeType"] = "new"
            item["revision"] = 1
            metrics["newItems"] += 1
            continue

        previous_values = _revision_values(previous, fingerprint_fields)
        current_values = _revision_values(item, fingerprint_fields)
        changes = [
            {"field": field, "before": _change_value(previous_values.get(field)), "after": _change_value(current_values.get(field))}
            for field in sorted({*previous_values, *current_values})
            if canonical_bytes(previous_values.get(field)) != canonical_bytes(current_values.get(field))
        ]
        item["changeSummary"] = changes
        item["observationHistory"] = [*previous.get("observationHistory", []), *item.get("observationHistory", [])][-50:]
        if changes:
            item["changeType"] = "updated"
            item["revision"] = int(previous.get("revision") or 0) + 1
            metrics["updatedItems"] += 1
        else:
            item["changeType"] = "unchanged"
            item["revision"] = int(previous.get("revision") or 1)
            metrics["unchangedItems"] += 1
    return metrics


def final_run_status(*, accepted: int, rejected: int, stop_reason: str) -> str:
    if stop_reason not in NORMAL_STOP_REASONS:
        return "partially_succeeded" if accepted else "failed"
    if rejected:
        return "partially_succeeded" if accepted else "failed"
    return "succeeded"


class AnalyticsPublisher:
    """Queue at most one follow-up per collection while the current snapshot is being written."""

    def __init__(self, store, executor):
        self.store = store
        self.executor = executor
        self.pending: set[str] = set()
        self.lock = threading.Lock()

    def enqueue(self, collection_id):
        with self.lock:
            if collection_id in self.pending:
                return
            self.pending.add(collection_id)
            try:
                self.executor.submit(self._consume, collection_id)
            except Exception:
                self.pending.discard(collection_id)
                raise

    def _consume(self, collection_id):
        from extrio.analytics import publish

        # Clear before starting the snapshot so a commit during publication schedules another pass.
        with self.lock:
            self.pending.remove(collection_id)
        publish(self.store, collection_id)


class Worker:
    _publisher: AnalyticsPublisher | None = None

    def publish_analytics(self, run_id: str) -> None:
        try:
            from extrio.analytics import publish, run_collection

            if collection_id := run_collection(self.store, run_id):
                if self._publisher:
                    self._publisher.enqueue(collection_id)
                else:
                    publish(self.store, collection_id)
        except Exception:
            logger.warning("Failed to schedule analytics for %s; retry analytics rebuild", run_id, exc_info=True)

    def __init__(self) -> None:
        self.settings = get_settings()
        self.settings.site_adapters()
        self.store = Store(self.settings.database_path, database_url=self.settings.database_url or "")
        self.contracts = ContractBundle(self.settings.contracts_path)
        self.cipher = CredentialCipher(self.settings.credential_encryption_key_path)
        compiler = ModelRuleCompiler(self.store, self.cipher)
        self.model_compiler = compiler
        self.explorer = SourceExplorer(
            self.contracts, self.settings.artifact_path, compiler, allow_http=self.store.effective_allow_http_public
        )
        self.runtime = CrawleeRuntime(self.settings.artifact_path, allow_http=self.store.effective_allow_http_public)
        self.dispatcher = WebhookDispatcher(self.store, self.cipher)
        self.stop_event = asyncio.Event()
        self.heartbeat = WorkerHeartbeat(self.store, deployment_digest(self.settings))

    def _network_settings(self):
        value = network_controls.settings_for(self.store, self.settings)
        if self.store.dialect.name == "postgresql":
            self.settings.validate_worker_pool(value)
        return value

    def _egress(self, collector, run=None):
        slots = getattr(self, "slots", None)
        with self.store.connect() as conn:
            config, nodes = network_controls.plan(self.store, collector["id"], bool(profiles.collector_ref(collector)), conn)
            settings = slots.settings if slots else network_controls.settings_for(self.store, connection=conn)
            host = sites.normalize(collector["sourceHost"])
            config["hostLimits"] = {host: sites.effective_rate_limit(self.store, conn, host, settings)}
        if run and nodes:
            preferred = run.get("egressSummary", {}).get("endpointId")
            nodes.sort(key=lambda node: node["id"] != preferred)
        return Egress(self.store, getattr(self, "cipher", None), config, nodes, lambda: slots.settings if slots else settings)

    def _progress(
        self,
        operation_id: str,
        phase: str,
        progress: int,
        metrics: dict[str, int],
        ai_run_id: str | None = None,
        connection=None,
    ) -> None:
        if ai_run_id:
            self.store.update_ai_activity(
                operation_id,
                ai_run_id,
                status="running",
                phase=phase,
                progress=progress,
                metrics=metrics,
                error=None,
                connection=connection,
            )
            return
        self.store.update_operation(
            operation_id, status="running", phase=phase, progress=progress, metrics=metrics, error=None, connection=connection
        )

    def _complete_ai_run(self, ai_run_id: str, connection=None, **changes: Any) -> dict[str, Any]:
        ai_run = self.store.get_ai_run(ai_run_id, connection)
        if ai_run is None:
            raise RuntimeError(f"AI run {ai_run_id} not found")
        finished_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        started_at = ai_run.get("startedAt") or ai_run["createdAt"]
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        finished = datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
        return self.store.update_ai_run(
            ai_run_id,
            connection=connection,
            finishedAt=finished_at,
            durationMs=max(0, int((finished - started).total_seconds() * 1000)),
            **changes,
        )

    async def process(self, job: dict[str, Any]) -> None:
        if job["kind"] == "field_suggestion":
            from extrio.field_suggestions import finish_suggestion, release_suggestion

            if self.stop_event.is_set():
                await _in_thread(release_suggestion, self.store, job, unstarted=True)
                return
            suggestion = asyncio.create_task(
                self.model_compiler.suggest_fields(job["payload"]["snapshot"], job["id"], job["payload"]["attempt"])
            )
            stop = asyncio.create_task(self.stop_event.wait())
            try:
                async with asyncio.timeout(95):
                    await asyncio.wait({suggestion, stop}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (suggestion, stop):
                    task.cancel()
                await asyncio.gather(suggestion, stop, return_exceptions=True)
            if suggestion.cancelled() and self.stop_event.is_set():
                await _in_thread(release_suggestion, self.store, job)
                return
            await _in_thread(finish_suggestion, self.store, job, fields=suggestion.result())
            return
        await _in_thread(renew_job, self.store, job)
        finalizing = threading.Event()
        task = asyncio.create_task(self._process_owned(job, finalizing))
        interval = min(0.5, job["leaseSeconds"] / 3)
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=interval)
                if task.done() or finalizing.is_set():
                    break
                if getattr(self, "stop_event", None) and self.stop_event.is_set():
                    raise JobLeaseLost("worker stopped; leave lease for recovery")
                try:
                    await _in_thread(renew_job, self.store, job)
                except JobLeaseLost:
                    # A renewal can queue behind our own final transaction.
                    # Once it owns the row lock, that transaction decides the outcome.
                    if not finalizing.is_set():
                        raise
                    break
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _process_owned(self, job: dict[str, Any], finalizing: threading.Event) -> None:
        operation_id = job["operationId"]
        collector_id = job["payload"]["collectorId"]
        collector = await _in_thread(self.store.get_collector, collector_id)
        if collector is None:
            raise RuntimeError(f"Collector {collector_id} not found")
        require_active(collector)
        if job["payload"].get("managementRevision", 0) != collector.get("managementRevision", 0):
            raise LifecycleError("COLLECTOR_CONFLICT")

        ai_run_id = job["payload"].get("aiRunId")

        def record_progress(phase, value, metrics):
            with owned_transaction(self.store, job) as connection:
                self._progress(operation_id, phase, value, metrics, ai_run_id, connection)

        async def progress(phase: str, value: int, metrics: dict[str, int]) -> None:
            await _in_thread(record_progress, phase, value, metrics)

        if job["kind"] == "explore":
            if not ai_run_id:
                raise RuntimeError("exploration job is missing its AI run")
            compilation_context = await _in_thread(self.store.collector_compilation_context, collector)
            # Repairs reuse the exploration pipeline end to end; the old
            # GatherSpec is read at processing time so the frozen contract
            # always comes from the collector's current published/candidate rule.
            repair_spec = None
            if job["payload"].get("repair"):
                repair_spec = (collector.get("candidate") or {}).get("gatherSpec")
                if not isinstance(repair_spec, dict) or not repair_spec:
                    raise ModelRepairNotApplicableError("Collector 没有可修复的已发布规则或候选规则。")
            attempt = await _in_thread(self.store.start_ai_attempt, ai_run_id)
            job["payload"]["aiAttemptId"] = attempt["id"]

            def record_diagnostic(summary):
                with owned_transaction(self.store, job) as connection:
                    self.store.update_ai_run(ai_run_id, connection, evidence=summary)

            async def diagnostic(summary):
                await _in_thread(record_diagnostic, summary)

            evidence_options = (
                {"diagnostic": diagnostic, "prior_evidence": (await _in_thread(self.store.get_ai_run, ai_run_id)).get("evidence")}
                if isinstance(self.explorer, SourceExplorer)
                else {}
            )
            if isinstance(self.explorer, SourceExplorer):
                evidence_options["egress"] = await _in_thread(self._egress, collector)
            if ref := profiles.collector_ref(collector):
                compilation_context["accessProfileRef"] = ref
                evidence_options["credentials"] = await _in_thread(
                    profiles.provider, self.store, self.cipher, ref, collector["sourceUrl"], ai=True
                )
            result = await asyncio.wait_for(
                self.explorer.explore(
                    compilation_context,
                    operation_id,
                    progress,
                    ai_run_id,
                    attempt["id"],
                    repair_spec=repair_spec,
                    guidance=job["payload"].get("guidance"),
                    **evidence_options,
                ),
                timeout=300,
            )
            await _in_thread(self._commit_exploration, job, collector, attempt, result, finalizing)
            return

        if job["kind"] == "run":
            collector, run, budget = await _in_thread(self._prepare_run, job, collector)
            try:
                runtime_run = {**run, **({'retryRecords': job['payload']['retryRecords']} if 'retryRecords' in job['payload'] else {})}
                options = {}
                if isinstance(self.runtime, CrawleeRuntime):
                    options["egress"] = await _in_thread(self._egress, collector, run)
                if ref := run.get("accessProfileRef"):
                    options["credentials"] = await _in_thread(profiles.provider, self.store, self.cipher, ref, collector["sourceUrl"])
                result = await asyncio.wait_for(self.runtime.run(collector, runtime_run, progress, **options),
                                                timeout=budget.get("maxDurationSeconds", 300))
            except TimeoutError as exc:
                raise JobTimedOut("run duration budget exhausted") from exc
            if "egress" in options:
                run["egressSummary"] = options["egress"].summary()
            if "credentials" in options and options["credentials"].redacted:
                run["redacted"] = True
            await _in_thread(self._commit_run, job, collector, run, result, finalizing)
            return
        raise RuntimeError(f"Unknown job kind: {job['kind']}")

    def _commit_exploration(self, job, collector, attempt, result, finalizing) -> None:
        operation_id = job["operationId"]
        collector_id = job["payload"]["collectorId"]
        ai_run_id = job["payload"]["aiRunId"]
        collector.update(
            status="ready_review",
            activeOperationId=None,
            candidate=result.candidate,
            previewItems=result.preview_items,
            reviewDecisions=None,
            updatedAt=utc_now(),
        )
        if collector.get("collectionMigration"):
            collector["collectionMigration"] = {**collector["collectionMigration"], "status": "ready_review"}
        accepted_samples = sum(item.get("decision") == "accepted" for item in result.preview_items)
        rejected_samples = sum(item.get("decision") == "rejected" for item in result.preview_items)
        with owned_transaction(self.store, job) as connection:
            from extrio.collection_workflows import lock_collector

            finalizing.set()
            lock_collector(self.store, connection, collector_id)
            current = self.store.get_collector(collector_id, connection)
            fields = ("status", "activeOperationId", "candidate", "previewItems", "reviewDecisions", "updatedAt")
            current.update({key: collector[key] for key in fields})
            if collector.get("collectionMigration"):
                current["collectionMigration"] = collector["collectionMigration"]
            self.store.save_collector(current, connection)
            self.store.update_ai_activity(
                operation_id,
                ai_run_id,
                status="succeeded",
                phase="completed",
                progress=100,
                metrics=result.metrics,
                error=None,
                connection=connection,
            )
            self.store.finish_ai_attempt(attempt["id"], status="succeeded", error=None, connection=connection)
            self._complete_ai_run(
                ai_run_id,
                connection=connection,
                status="succeeded",
                phase="completed",
                progress=100,
                resultStatus="candidate_ready",
                reviewStatus="ready_review",
                candidateRuleDigest=result.candidate.get("digest"),
                validationSummary={
                    "acceptedSamples": accepted_samples,
                    "rejectedSamples": rejected_samples,
                    "warningCount": int(result.metrics.get("warningCount", 0)),
                },
                error=None,
            )
            self.store.finish_job(job["id"], connection)

    def _prepare_run(self, job, collector):
        run_id = job["payload"]["runId"]
        run = self.store.get_run(run_id)
        if run is None:
            raise RuntimeError(f"Run {run_id} not found")
        integrity = job["payload"].get("integrity")
        if not integrity:
            raise IntegrityError("run job is missing its fixed integrity context")
        rule_version = self.store.get_rule_version(integrity["ruleVersionId"])
        attestation = self.store.get_rule_attestation(integrity["attestationId"])
        signing_key = self.store.get_signing_key(integrity["keyId"])
        if not rule_version or not attestation or not signing_key:
            raise IntegrityError("run integrity references cannot be resolved")
        verified = verify_rule_attestation(
            spec=rule_version["gatherSpec"],
            attestation=attestation,
            signing_key=signing_key,
            contracts=self.contracts,
            expected_rule_version_id=integrity["ruleVersionId"],
            expected_tenant_id=rule_version["tenantId"],
        )
        if any(verified[key] != integrity[key] for key in ("attestationId", "ruleDigest", "keyId", "trustRevision")):
            raise IntegrityError("run integrity context changed after command acceptance")
        if run.get("accessProfileRef") != rule_version["gatherSpec"]["sourceContext"].get("accessProfileRef"):
            raise IntegrityError("access profile binding changed")
        policy = self.store.get_collection_policy(job["payload"].get("policyVersionId", ""))
        if not policy or policy.get("digest") != job["payload"].get("policyDigest"):
            raise IntegrityError("run collection policy context changed after command acceptance")
        from extrio.bounded_recovery import validate_attempt

        validate_attempt(self.store, run)
        collector = copy.deepcopy(collector)
        collector["candidate"]["gatherSpec"] = rule_version["gatherSpec"]
        collector["collectionPolicy"] = policy
        run.update(
            status="running",
            summary="Crawlee 正在执行固定版本规则。",
            localEvidenceRef=f"attempt_{job['attempts']}",
            localEvidenceDigest=None,
        )
        with owned_transaction(self.store, job) as connection:
            self.store.save_run(run, connection)
        budget = rule_version["gatherSpec"]["collect"]["budget"]
        return collector, run, budget

    def _commit_run(self, job, collector, run, result, finalizing) -> None:
        operation_id = job["operationId"]
        collector_id = job["payload"]["collectorId"]
        run_id = job["payload"]["runId"]
        policy = collector["collectionPolicy"]
        fingerprint_fields = collector["candidate"]["gatherSpec"]["contract"]["fingerprintFields"]
        result.metrics.update(
            classify_items(
                result.items,
                self.store.latest_accepted_items(collector_id, {item["entityKey"] for item in result.items}),
                collector_id,
                fingerprint_fields,
            )
        )
        accepted = sum(item["decision"] == "accepted" for item in result.items)
        rejected = len(result.items) - accepted
        final_status = final_run_status(accepted=accepted, rejected=rejected, stop_reason=result.pagination_stop_reason)
        checkpoint_after = None
        observed = policy.get('checkpointMode') == 'observed'
        retry_rejected = run.get('runPurpose') == 'retry_rejected'
        if observed and rejected and (result.coverage_complete or result.coverage_progress or retry_rejected):
            final_status = 'partially_succeeded'
        coverage_commit = observed and not retry_rejected and result.coverage_complete
        if coverage_commit or (not observed and not retry_rejected and final_status == "succeeded"
                               and result.pagination_stop_reason != "max_pages" and result.watermark_candidate):
            previous_watermark = (run.get("checkpointBefore") or {}).get("watermark")
            watermark = max(filter(None, [previous_watermark, result.watermark_candidate,
                                          run.get('windowStart') if observed else None]))
            checkpoint_after = {
                "collectorId": collector_id,
                "policyVersionId": policy["id"],
                "lastSuccessfulRunId": run_id,
                "watermark": watermark,
                "advancedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                **({'kind': 'coverage', 'ruleDigest': run['ruleDigest']} if observed else {}),
            }
        run.update(
            status=final_status,
            acceptedCount=accepted,
            rejectedCount=rejected,
            pagesFetched=result.metrics["listPagesFetched"] + result.metrics["detailPagesFetched"],
            listPagesFetched=result.metrics["listPagesFetched"],
            detailUrlsDiscovered=result.metrics["detailUrlsDiscovered"],
            detailPagesFetched=result.metrics["detailPagesFetched"],
            recordsOutsideWindow=result.metrics["recordsOutsideWindow"],
            duplicateDetailUrls=result.metrics["duplicateDetailUrls"],
            newItems=result.metrics["newItems"],
            updatedItems=result.metrics["updatedItems"],
            unchangedItems=result.metrics["unchangedItems"],
            paginationStopReason=result.pagination_stop_reason,
            checkpointAfter=checkpoint_after,
            duration=result.duration,
            localEvidenceDigest=result.evidence_digest,
            artifactMode=result.artifact_mode,
            finishedAtIso=datetime.now(UTC).isoformat().replace('+00:00', 'Z'),
            sourceRequests=result.source_requests,
            retryAfterSeconds=result.retry_after_seconds,
            items=result.items,
            **({'coverageProgressAfter': result.coverage_progress} if observed and not retry_rejected else {}),
            summary=(
                f"{accepted} 个 accepted Item 已冻结；新增 {result.metrics['newItems']}、更新 {result.metrics['updatedItems']}、"
                f"未变化 {result.metrics['unchangedItems']}；{rejected} 个候选被拒绝"
                + (
                    f"；{result.metrics['detailUrlsDiscovered'] - result.metrics['detailPagesFetched']} 个详情页未成功抓取"
                    if result.pagination_stop_reason == "detail_fetch_incomplete"
                    else ""
                )
                + "。"
            ),
            recoveryAction=(
                "来源提示访问过于频繁，已停止后续请求并保留原覆盖进度；请冷却后重试。"
                if result.pagination_stop_reason == 'source_rate_limited'
                else "列表响应结构无法验证，未推进覆盖检查点；请核对来源响应与规则。"
                if result.pagination_stop_reason == 'source_structure_mismatch'
                else
                "部分详情页抓取失败；检查站点访问限制或网络状态后重试。"
                if result.pagination_stop_reason == "detail_fetch_incomplete"
                else "运行因预算或异常停止，检查范围与分页上限后重试。"
                if result.pagination_stop_reason not in NORMAL_STOP_REASONS
                else ("检查拒绝候选的必填字段；如来源结构漂移，重新探索并发布规则。" if rejected else "无需操作。")
            ),
        )
        collector.update(latestRunId=run_id, previewItems=result.items, activeOperationId=None, updatedAt=utc_now())
        with owned_transaction(self.store, job) as connection:
            from extrio.collection_workflows import lock_collector

            finalizing.set()
            lock_collector(self.store, connection, collector_id)
            self.store.save_run(run, connection)
            self.store.save_items(run_id, result.items, connection)
            current = self.store.get_collector(collector_id, connection)
            current.update({key: collector[key] for key in ("latestRunId", "previewItems", "activeOperationId", "updatedAt")})
            if observed:
                if current['activeRuleVersion'] != run['ruleVersion'] or current['collectionPolicy']['id'] != policy['id']:
                    raise IntegrityError('coverage context changed before finalization')
                backlog, _ = self.store.rejected_entities(collector_id, connection, limit=1)
                current['qualityBacklogCount'] = backlog
                run['pendingQualityCount'] = backlog
                if not retry_rejected:
                    current['coverageProgress'] = result.coverage_progress
                else:
                    run['coverageProgressAfter'] = current.get('coverageProgress')
                self.store.save_run(run, connection)
            self.store.save_collector(current, connection)
            if checkpoint_after:
                self.store.save_checkpoint(checkpoint_after, connection)
            operation = self.store.get_operation(operation_id, connection)
            if operation is None:
                raise RuntimeError(f"Operation {operation_id} not found")
            operation.update(status="succeeded", phase="completed", progress=100, metrics=result.metrics, error=None)
            self.store.save_operation(operation, collector_id, connection)
            enqueued = self.enqueue_run_deliveries(collector_id, result.items, connection, run_id=run_id)
            self.store.finish_job(job["id"], connection)
        self.publish_analytics(run_id)
        if enqueued:
            logger.info("Enqueued %s deliveries run=%s collector=%s", enqueued, run_id, collector_id)
        if final_status == "failed":
            self.maybe_pause_schedule_after_failures(collector_id)

    def maybe_pause_schedule_after_failures(self, collector_id: str) -> bool:
        """Disable the collector schedule after consecutive failed runs (AC-010.2).

        Called right after a run finalizes as ``failed``. The failure window is
        inherently query-based: ``recent_run_statuses`` reads the newest runs
        including the one that just finalized, so a successful run anywhere in
        the window resets the streak without extra bookkeeping. Pausing reuses
        the standard schedule update path (preserving cron and other fields)
        and is a no-op when the schedule is already disabled.
        """

        from extrio.collection_workflows import lock_collector

        with self.store.transaction() as connection:
            lock_collector(self.store, connection, collector_id)
            statuses = self.store.recent_run_statuses(collector_id, CONSECUTIVE_FAILURE_PAUSE_THRESHOLD, connection)
            if len(statuses) < CONSECUTIVE_FAILURE_PAUSE_THRESHOLD or any(status != "failed" for status in statuses):
                return False
            collector = self.store.get_collector(collector_id, connection)
            schedule = (collector or {}).get("schedule") or {}
            if not schedule.get("enabled"):
                return False
            values = {key: schedule[key] for key in DEFAULT_COLLECTOR_SCHEDULE}
            values["enabled"] = False
            updated = self.store.save_schedule(collector_id, values, connection, pause_reason="consecutive_failures")
            alert_queue.enqueue(self.store, connection, "consecutive_failures", collector_id)
            self.store._append_audit_event(
                connection,
                tenant_id=get_settings().tenant_id,
                target_type="collector",
                target_id=collector_id,
                audit={
                    "actorId": "system",
                    "action": "schedule.auto_paused",
                    "requestId": f"failure_pause_{collector_id}",
                    "details": {"consecutiveFailures": CONSECUTIVE_FAILURE_PAUSE_THRESHOLD},
                },
                before_digest=None,
                after_digest=None,
            )
        logger.info(
            "schedule auto-paused after %d consecutive failures collector=%s schedule=%s",
            CONSECUTIVE_FAILURE_PAUSE_THRESHOLD,
            collector_id,
            updated["schedule"]["id"],
        )
        return True

    def enqueue_run_deliveries(self, collector_id: str, items: list[dict[str, Any]], connection=None, *, run_id=None) -> int:
        """Queue storage once per run and webhooks for accepted changes in the run transaction."""
        enabled = [s for s in self.store.list_sinks_for_collector(collector_id, connection) if s["enabled"]]
        sinks = [s for s in enabled if s["type"] == "webhook"]
        enqueued = 0
        for sink in enabled:
            if sink["type"] != "webhook" and run_id:
                self.store.enqueue_delivery(
                    collector_id=collector_id, sink_id=sink["id"], item_event_id=f"run:{run_id}", connection=connection
                )
                enqueued += 1
        if not sinks:
            return enqueued
        for item in items:
            if item.get("decision") != "accepted" or item.get("changeType") not in DELIVERABLE_CHANGE_TYPES:
                continue
            for sink in sinks:
                try:
                    self.store.enqueue_delivery(
                        collector_id=collector_id, sink_id=sink["id"], item_event_id=str(item["id"]), connection=connection
                    )
                    enqueued += 1
                except KeyError:
                    logger.warning("Skipped delivery enqueue for removed sink=%s item=%s", sink["id"], item["id"])
        return enqueued

    async def process_due_deliveries(self) -> int:
        """Claim due deliveries and deliver them; returns how many were processed."""

        claimed = await _in_thread(
            self.store.claim_due_deliveries, self.settings.delivery_batch_limit, lease_seconds=self.settings.worker_lease_seconds
        )
        if not claimed:
            return 0
        # Renew the whole batch on one clock, including rows waiting behind
        # slow I/O. The dispatcher stops between deliveries and refunds the tail.
        lease = self.settings.worker_lease_seconds
        abort = threading.Event()

        def should_stop() -> bool:
            return self.stop_event.is_set() or abort.is_set()

        batch = asyncio.create_task(_in_thread(self.dispatcher.process_batch, claimed, should_stop=should_stop))
        try:
            while not batch.done():
                await asyncio.wait({batch}, timeout=lease / 3)
                if not batch.done():
                    await _in_thread(self.store.renew_delivery_leases, claimed, lease)
        finally:
            # A renewal error also stops new sends. Drain any in-flight I/O
            # before the next cycle can reclaim work.
            abort.set()
            outcomes = await batch
        logger.info("Delivery cycle claimed=%s delivered=%s", len(claimed), outcomes.count(OUTCOME_DELIVERED))
        return len(outcomes)

    def fail(self, job: dict[str, Any], exc: Exception) -> None:
        if job["kind"] == "field_suggestion":
            from extrio.field_suggestions import finish_suggestion

            finish_suggestion(
                self.store, job, error={"code": "FIELD_SUGGESTION_FAILED", "message": "字段建议生成失败，请检查默认模型配置并重新生成"}
            )
            return
        operation_id = job["operationId"]
        error = {
            "code": getattr(exc, "code", "INTERNAL_ERROR"),
            "message": run_failure_messages.JOB_FAILED,
            "requestId": f"worker_{operation_id}",
            "retryable": bool(getattr(exc, "retryable", False)),
            "pointer": None,
            "details": {"jobKind": job["kind"]},
        }
        if isinstance(exc, profiles.AuthExpired):
            error["message"] = run_failure_messages.AUTH_EXPIRED
        elif isinstance(exc, SourceNetworkError):
            error["message"] = run_failure_messages.NETWORK_REJECTED
            reason = str(exc)
            if reason == "browser_navigation_timed_out":
                error["message"] = run_failure_messages.NAVIGATION_TIMEOUT
                error["retryable"] = True
            elif reason == "source_request_timed_out":
                error["message"] = run_failure_messages.REQUEST_TIMEOUT
                error["retryable"] = True
            elif reason == "browser_fetch_failed":
                error["message"] = run_failure_messages.BROWSER_FAILED
            if reason.replace("_", "").isalnum() and len(reason) <= 80:
                error["details"]["reason"] = reason
        elif isinstance(exc, CompilationContextError):
            error["message"] = "已验证的列表交接上下文无效，已停止调用模型。请重新探索来源；持续失败时检查编译器。"
        elif isinstance(exc, IntegrityError):
            error["message"] = run_failure_messages.INTEGRITY_FAILED
        elif isinstance(exc, BudgetError):
            error["message"] = {
                "MODEL_CONTEXT_INSUFFICIENT": "模型输入空间不足以容纳字段合同和必要证据，请检查模型上下文配置",
                "MODEL_OUTPUT_BUDGET_EXCEEDED": "模型输出预算不足，无法生成完整规则，请检查模型输出配置",
                "MODEL_CALL_BUDGET_EXCEEDED": "已达到本次 AI 任务调用上限，证据或字段验证仍未完成",
                "MODEL_DISCOVERY_BUDGET_EXCEEDED": "规则发现阶段额度已用尽，未占用后续编译预留额度；请补充来源说明后重试",
                "MODEL_NO_PROGRESS": "重复调用或验证纠错持续无进展，已停止尝试；请检查来源说明和验证反馈",
                "MODEL_TOKEN_BUDGET_EXCEEDED": "已达到本次 AI 任务 token 预算，证据或字段验证仍未完成",
                "MODEL_TIME_BUDGET_EXCEEDED": "已达到本次 AI 任务时间上限，未提交未验证的候选",
            }.get(exc.code, "AI 任务预算不足，未提交未验证的候选")
        if isinstance(exc, JobLeaseLost):
            return
        try:
            with owned_transaction(self.store, job, allow_cancel=True) as connection:
                cancelled = self.store.get_operation(operation_id, connection).get("cancelRequested") or isinstance(exc, JobCancelled)
                status = "cancelled" if cancelled else "timed_out" if isinstance(exc, (JobTimedOut, TimeoutError)) else "failed"
                if cancelled:
                    error.update(code="JOB_CANCELLED", message="Job cancelled")
                elif status == "timed_out":
                    error.update(code="JOB_TIMED_OUT", message=run_failure_messages.JOB_TIMEOUT)
                # Serialize failures on the shared profile before locking any one collector.
                expired = isinstance(exc, profiles.AuthExpired) and not cancelled
                if expired:
                    profiles.expire(self.store, connection, exc, job["payload"]["collectorId"])
                finish_resources(self.store, connection, job, error, status=status)
                if expired and (run_id := job["payload"].get("runId")):
                    run = self.store.get_run(run_id, connection)
                    run.update(status="auth_expired", recoveryAction="请管理员更新来源凭据，验证成功后再开启调度。")
                    self.store.save_run(run, connection)
                if isinstance(exc, IntegrityError) and job["payload"].get("runId"):
                    run = self.store.get_run(job["payload"]["runId"], connection)
                    run["integrityStatus"] = "invalid"
                    self.store.save_run(run, connection)
        except JobLeaseLost:
            logger.info("Ignoring stale failure operation=%s", operation_id)
            return
        if job["payload"].get("runId"):
            self.publish_analytics(job["payload"]["runId"])
        if status == "failed" and job["payload"].get("runId"):
            self.maybe_pause_schedule_after_failures(job["payload"]["collectorId"])

    async def serve(self) -> None:
        with instance_lock(self.settings.artifact_path):
            try:
                await self._serve_active()
            finally:
                await _in_thread(self.store.close)

    async def _serve_active(self) -> None:
        await _in_thread(self.store.initialize)
        await _in_thread(validate_stored_credentials, self.store, self.cipher)
        self.slots = WorkerSlots(await _in_thread(self._network_settings))
        await _in_thread(self.heartbeat.pulse, self.slots.snapshot())
        dispatcher = RunDispatcher(self.store, self.contracts, self.settings.tenant_id)
        heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        retention_task = asyncio.create_task(self._retention_loop())
        probe_task = asyncio.create_task(self._probe_loop())
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="analytics") as executor:
                self._publisher = AnalyticsPublisher(self.store, executor)
                background = [
                    asyncio.create_task(self._delivery_loop()),
                    asyncio.create_task(self._alert_loop()),
                    asyncio.create_task(self._dispatch_loop(dispatcher.dispatch_schedules)),
                    asyncio.create_task(self._dispatch_loop(dispatcher.dispatch_recovery)),
                ]
                try:
                    await self._serve_jobs()
                finally:
                    self.stop_event.set()
                    await asyncio.gather(*background)
        finally:
            self._publisher = None
            heartbeat_task.cancel()
            retention_task.cancel()
            probe_task.cancel()
            await asyncio.gather(heartbeat_task, retention_task, probe_task, return_exceptions=True)
            await _in_thread(self.heartbeat.stop)

    async def _dispatch_loop(self, dispatch: Callable[[], None]) -> None:
        while not self.stop_event.is_set():
            try:
                await _in_thread(dispatch)
            except Exception:
                logger.exception("%s failed", dispatch.__name__)
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=self.settings.schedule_poll_seconds)
            except TimeoutError:
                pass

    async def _retention_loop(self) -> None:
        from extrio.local_evidence import prune_expired_evidence

        while not self.stop_event.is_set():
            try:
                work = asyncio.create_task(asyncio.to_thread(prune_expired_evidence, self.settings.artifact_path))
                try:
                    result = await asyncio.shield(work)
                except asyncio.CancelledError:
                    await work
                    raise
                if result["invalidManifests"]:
                    logger.warning("Retention skipped %s invalid evidence manifests", result["invalidManifests"])
            except OSError:
                logger.error("Evidence retention failed")
            await asyncio.sleep(3600)

    async def _probe_loop(self):
        while not self.stop_event.is_set():
            try:
                for key in await _in_thread(proxy_pools.due_probes, self.store):
                    try:
                        await _in_thread(proxy_pools.probe_endpoint, self.store, self.settings, key)
                    except network_controls.NetworkError:
                        continue
            except Exception:
                logger.warning("Proxy health checks unavailable")
            await asyncio.sleep(300)

    async def _heartbeat_loop(self) -> None:
        # A saturated job executor must not queue the heartbeat behind jobs.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="heartbeat") as executor:
            while not self.stop_event.is_set():
                await asyncio.sleep(HEARTBEAT_SECONDS)
                try:
                    loop = asyncio.get_running_loop()
                    self.slots.resize(await loop.run_in_executor(executor, self._network_settings))
                    await loop.run_in_executor(executor, self.heartbeat.pulse, self.slots.snapshot())
                except Exception:
                    logger.error("Worker heartbeat persistence failed")
                    self.stop_event.set()

    async def _alert_loop(self):
        loop = asyncio.get_running_loop()
        next_scan = 0
        while not self.stop_event.is_set():
            try:
                if loop.time() >= next_scan:
                    next_scan = loop.time() + 60
                    await _in_thread(alert_queue.scan_overdue, self.store)
                alerts = await _in_thread(alert_queue.claim, self.store)
                if alerts:
                    outcomes = await asyncio.gather(
                        *(ops_alerts.deliver(self.store, self.cipher, row) for row in alerts), return_exceptions=True
                    )
                    for outcome in outcomes:
                        if isinstance(outcome, Exception):
                            logger.error("Alert result persistence failed type=%s", type(outcome).__name__)
                    continue
            except Exception as exc:
                logger.error("Alert cycle failed type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=5)
            except TimeoutError:
                pass

    async def _delivery_loop(self):
        while not self.stop_event.is_set():
            try:
                if await self.process_due_deliveries():
                    continue
            except Exception as exc:
                logger.error("Delivery cycle failed type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=self.settings.worker_poll_seconds)
            except TimeoutError:
                pass

    def _claim_next_job(self) -> dict[str, Any] | None:
        job = self.store.claim_job(self.settings.worker_lease_seconds, self._available)
        if job is None and "ai" in self._available:
            from extrio.field_suggestions import claim_suggestion

            job = claim_suggestion(self.store)
        return job

    async def _run_claimed(self, job: dict[str, Any]) -> None:
        logger.info("Processing %s operation=%s", job["kind"], job["operationId"])
        try:
            await self.process(job)
        except Exception as exc:  # noqa: BLE001
            logger.error("Job failed operation=%s type=%s", job["operationId"], type(exc).__name__)
            await _in_thread(self.fail, job, exc)

    async def _run_reserved(self, job):
        async with self.slots.reserved(job):
            await self._run_claimed(job)

    async def _serve_jobs(self) -> None:
        """Claim only jobs with available execution slots.

        Every claimed job keeps its own lease, fence token (``attempts``), and
        renewal loop, so concurrency never shares ownership between jobs.
        Database calls run in worker threads; the event loop only schedules
        source I/O, timers, and lease renewals. Outbox polling has its own task.
        """

        logger.info("Worker started; database=%s slots=%s", self.store.describe_target(), self.slots.snapshot())
        active: set[asyncio.Task[None]] = set()
        stop_wait = asyncio.create_task(self.stop_event.wait())
        try:
            while not self.stop_event.is_set():
                for task in [task for task in active if task.done()]:
                    active.discard(task)
                    # fail() errors (for example a lost database) still stop the
                    # worker so its supervisor restarts it, as in serial mode.
                    task.result()
                while self.slots.available() and not self.stop_event.is_set():
                    self._available = self.slots.available()
                    job = await _in_thread(self._claim_next_job)
                    if job is None:
                        break
                    # A resize or exploration launch may take the last slot during SQL I/O.
                    if self.stop_event.is_set() or not self.slots.try_claim(job):
                        if job["kind"] == "field_suggestion":
                            from extrio.field_suggestions import release_suggestion

                            await _in_thread(release_suggestion, self.store, job, unstarted=True)
                        else:
                            await _in_thread(self.store.release_unstarted_job, job)
                        break
                    active.add(asyncio.create_task(self._run_reserved(job)))
                if self.stop_event.is_set():
                    break
                await asyncio.wait({stop_wait, *active}, timeout=self.settings.worker_poll_seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.stop_event.set()
            stop_wait.cancel()
            # Stopping makes in-flight jobs raise JobLeaseLost from their renewal
            # loop and leave the lease for recovery; wait so none is orphaned.
            if active:
                await asyncio.gather(*active, return_exceptions=True)
            await asyncio.gather(stop_wait, return_exceptions=True)


async def _main() -> None:
    worker = Worker()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, name):
            loop.add_signal_handler(getattr(signal, name), worker.stop_event.set)
    await worker.serve()


def run() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    run()
