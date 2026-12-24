# Running EvalForge in staging

The Phase 5 acceptance scope is a private, single-region evaluation environment with approved operators, synthetic data, and the fixture model. PostgreSQL holds the job queue and evaluation records. Redis carries Celery dispatch messages and the worker heartbeat. Run the API, one Celery Beat scheduler, one or more Celery workers, and the frontend as separate services. Use private PostgreSQL and Redis connections and HTTPS ingress. Size and test those services for the expected tenant and case volumes before admitting customer data.

## Access and credential rotation

Set `APP_ENV=staging`, `DEV_ORGANIZATION_TOKENS={}`, and configure `ACCESS_CREDENTIALS` from the service secret store. Supply the deployment configuration through environment variables. Staging and production skip the local `.env` file when launched with an explicit environment. Use a stable UUID per organization and one credential ID per principal or integration. Generate each bearer with `python -c 'from secrets import token_urlsafe; print(token_urlsafe(32))'`. Store the credential outside tracked files.

```json
{
  "release-ci-2026-12": {
    "organization_id": "11111111-1111-4111-8111-111111111111",
    "token": "replace_with_the_generated_bearer_value",
    "role": "operator",
    "expires_at": "2027-01-31T00:00:00Z"
  }
}
```

| Role | Permissions |
| --- | --- |
| `viewer` | Read and export the organization’s projects and evaluation evidence. |
| `operator` | Read and submit evaluation work, including datasets, traces, case reviews, calibration, and optimization. |
| `admin` | Operator access plus retention, project deletion, audit history, operations status, and prompt approval and promotion. |

For rotation, add the replacement under a new credential ID with the same organization and role. Reload the API configuration across all replicas, verify the replacement with `GET /api/v1/projects`, update its consumers, and remove the previous entry across all replicas. Verify that the removed bearer returns `401`. Keep trace verifier credentials distinct and rotate separate provider and HTTP-target credentials in the API and worker before their old values expire. Configured credentials take effect on restart. Credential IDs appear in audit records.

## Limits and data retention

- `ORGANIZATION_LIMITS` defaults to 25 projects, eight active evaluation or refinement jobs, and 12 draft requests per minute per organization. Queued and leased jobs both count. Held-out comparisons reserve two slots together. A `429` response means a limit was reached. Wait for work to finish before retrying, or adjust the deployment configuration after measuring capacity.
- Dataset imports remain limited to 100 cases and 256 KB of JSONL. Run manifests bound attempts and repeats. Every potentially billable call reserves its maximum cost in the provider-call ledger before dispatch. Calibration and optimization reserve with registered context limits and pricing, so a call that reports no usage stays charged at its reservation until it is reconciled, provided the request certainly fits the registered window. Register each window no larger than the point where the provider's price per token rises. Run reservations without a context limit are estimates, so a run call without reported usage has an unknown cost and stops further spending in that run. Provider estimates are separate from invoices. Keep live provider access disabled for synthetic staging acceptance.
- `GENERATION_TIMEOUT_SECONDS` limits each model call for plan, case, and dataset-review drafts and for optimizer rounds. It defaults to 120 seconds and accepts at most 150, which keeps an optimizer call inside the worker's three-minute lease. Evaluation, judge, and calibration calls keep their own timeouts. Set ingress and proxy read timeouts for the draft endpoints at least this high.
- An administrator can set a project deletion timestamp through `PUT /api/v1/projects/{id}/retention` with `{"purge_after":"2027-01-31T00:00:00Z"}`. Send `{"purge_after":null}` to clear the schedule. At expiry the project stops accepting new evaluation, refinement, and draft work. The scheduled worker purges the project once its active work is terminal. Projects without a configured expiry are retained until an administrator explicitly deletes them.
- `DELETE /api/v1/projects/{id}` permanently removes the project and associated targets, dataset versions, runs, attempts, traces, reviews, calibration suites, and studies from the primary database. A project with active work returns `409`. Cancel queued evaluations and wait for in-flight evaluation and refinement work to finish before retrying. Coordinate expiry of backups and previously exported files separately.
- `GET /api/v1/operations/audit` exposes organization-scoped audit records for successful writes and draft requests. It records actions, credential IDs, request IDs, and resource IDs. Pagination uses the last record’s `created_at` as `before` and its `id` as `before_id`. Minimal audit metadata survives project deletion and expires after `AUDIT_RETENTION_DAYS`, which defaults to 90. Run the retention task at its configured one-minute schedule.

## Health and incident response

Check `/health/live` for API process health. Use `/health/ready` for ingress readiness. This probe checks the expected Alembic revision and Redis connectivity. `GET /api/v1/operations/status` returns an authenticated JSON status and alert codes. Set up your monitor to page on a sustained `status` of `degraded` while the environment should be serving traffic. Queue delay uses `QUEUE_ALERT_SECONDS`, which defaults to 300 seconds. Monitor from an administrator credential stored in the monitoring service secret store.

| Signal | Response |
| --- | --- |
| `dispatcher_heartbeat_missing` | Check Redis and Beat, then confirm the evaluation queue has a running worker. After a restart, verify the heartbeat and that the oldest queued timestamp advances. |
| `queue_delay` | Check worker capacity, the oldest queued request, and current organization usage. Reduce admissions or add workers within the tested limits. |
| `worker_lease_expired` or `recent_worker_failure` | Correlate the run or job ID with structured worker logs. Restart the worker if needed. Interrupted evaluations are reconciled from PostgreSQL and only retry when their frozen policy allows it. Interrupted refinement jobs record failure and keep their existing observations. Calls that were in flight stay charged at their reservation, or unknown, until their worker or an administrator settles them. See [Provider costs and reconciliation](#provider-costs-and-reconciliation). |
| `repeated_target_failures` | This alert tracks at least three target service errors or timeouts in the last hour. Review attempts and check the provider status. Pause paid submissions while the provider is degraded. Verify credentials, endpoint configuration, and pricing. Use a new authorized run after recovery if the frozen retry policy has been exhausted. Worker logs record each failed model call as `provider_call.failed` with `model_id`, `error_code`, `status_code`, and `error_type`. A 401 points to the credential, a 404 to the model ID, and a 429 to the provider account's rate limit. The provider's error message is not logged because it can repeat request content. |
| Redis unavailable | Keep PostgreSQL intact, restore Redis connectivity, then start Beat and workers. Dispatch rediscovers durable queued records. |
| Schema revision mismatch | Pause API traffic and workers, check the deployed release against `alembic current`, restore a confirmed backup if needed, and apply the release migration before resuming. |

## Provider costs and reconciliation

Migration `0009_provider_calls` adds the provider-call ledger. Back up PostgreSQL before applying it. Its downgrade drops the `provider_calls` and `provider_call_reconciliations` tables and `refinement_jobs.lease_token`, which destroys every reservation, settled charge, and reconciliation record. Nothing in the database can bring them back. Before any downgrade below `0009_provider_calls`, take a backup and verify it with the [restore drill](#backup-and-recovery-drill). Once operators rely on the ledger, restore a backup instead of downgrading.

The ledger never assumes that a cancelled, timed-out, or interrupted request was free. Review open charges with `GET /api/v1/projects/{project_id}/provider-calls?status=unsettled`. The `unsettled_reason` field records the cause, such as `worker_lost`, `lease_expired`, `model_timeout`, `usage_unavailable`, or `run_cancelled`.

1. Find the request in the provider's usage export by `provider_request_id` when present, or by model and the `dispatched_at` and `finished_at` times. For calls recorded after this release, `provider_request_id` is the request ID the provider returned in its `x-request-id` (OpenAI) or `request-id` (Anthropic) response header. Older Anthropic rows hold an ID that LiteLLM generated, which the provider does not know.
2. Record the charge with `POST .../provider-calls/{call_id}/reconciliations`, the row's current `revision`, and evidence that names the export or invoice line. Record `0` only when the provider confirms that the request was not billed. Without evidence, leave the call unsettled.
3. To correct a reconciliation, post again with the new `revision`. Each record keeps the previous status and cost, the reservation, the evidence, the credential ID, and the request ID. A `409 reconciliation_conflict` means the call changed after you read it, for example because its worker settled it late. Reload the call and review the new charge before posting again.
4. For calls made before the migration, use `POST .../provider-calls/legacy-reconciliations`. Historical costs that were unknown stay unknown until an administrator records them.

A worker whose response arrives after a reconciliation leaves the reconciled charge in place and logs `provider_call.outcome_after_reconciliation` with `call_id`, `observed_cost_usd`, `input_tokens`, and `output_tokens`. Compare the observed charge with the reconciled one and post a correction if the evidence supports it. `provider_call.reservation_exceeded` names a call charged above its reservation, and `provider_call.leases_expired` reports how many rows the retention task recovered. `provider_call.unmetered` with a `model_id` means code tried to call a model without reserving it first. The call was refused before it was sent; treat the event as a defect.

Reconciled costs count in run, study, and calibration totals. While any charge is unknown, `available_budget_usd` is `null`. A study blocked with `study_cost_unavailable` can reserve more work after its unknown calls are reconciled. Only organization administrators can reconcile, and every reconciliation writes an audit event.

The retention task, which runs every minute, recovers ledger rows whose lease passed without an owner. Reserved rows are released because they were never sent. Dispatched rows become unsettled, except mock calls, which settle at their configured zero price.

## Backup and recovery drill

Back up PostgreSQL before a deployment. Store backups in restricted storage with a deployment-specific retention period. Restore into a separate database and confirm migrations, authorization, run results, and audit access before routing traffic to it. Reconcile any project deletions that occurred after the selected backup. Record the recovery point and measured recovery time for the deployment. Redis is replaceable for job dispatch because the evaluation and refinement queues are stored in PostgreSQL.

With PostgreSQL client binaries matching the server version, point `PGHOST`, `PGPORT`, `PGUSER`, and `PGDATABASE` to a quiescent synthetic staging database with a completed evaluation. Supply authentication through your environment or PostgreSQL credential configuration. Use a role that can read the source and create a scratch database on the same server.

```bash
uv run --locked python -m backend.ops.restore_drill
```

The drill runs two separate checks on a database with a generated name.

1. Disaster recovery at the same schema revision. The drill restores the backup and compares every row of every table with the source. This includes all provider-call and reconciliation records with their exact monetary values, pricing snapshots, ownership references, and lease tokens. It also compares column types with their precision, defaults, constraints, and indexes, so a restore that lost or changed a check, a foreign key, or the active-lease index fails and names it. Definitions compare exactly, with one exception: PostgreSQL stores a restored varchar `IN` list as a cast of each element rather than of the whole array, and the drill rewrites that one form before comparing. Any other difference in a cast, a parenthesis, an operator, or a value is reported.
2. Migration downgrade. The drill then cycles the Phase 5 and provider-call ledger migrations down and back up on the scratch copy and checks that older evaluation data survives. The downgrade removes the Phase 5 audit and retention records and the whole provider-call ledger from the scratch copy by design. The drill reports how many ledger records the backup held, and those records survive only in the backup.

The drill removes the scratch database and temporary archive on completion.

## Launch review

Phase 5 is verified against disposable staging services. The verification covers tenant and role isolation, credential expiry and replacement, concurrent admission and duplicate dispatch, cancellation, worker termination and provider-error recovery, deletion, a browser evaluation workflow, and a backup restore. Run the staging acceptance checks again on the actual deployment with its own ingress, secrets, storage, alerts, and recovery objectives.

| Public launch decision | Required before launch |
| --- | --- |
| Licensing | The project owner selects the distribution license and reviews notices and rights for dependencies, datasets, and fixtures. |
| Privacy | Approve allowed data, processing regions, providers, retention windows, and the process for deletion requests and incident handling. |
| Billing | Decide who pays provider costs and define approved limits, usage reconciliation, and any customer billing terms. |
| Support | Assign an owner for uptime, incident response, escalation, and published support expectations. |

Coding-agent artifact execution stays deferred pending independent sandbox validation. Revisit a dedicated gateway proxy and additional integrations when deployment usage justifies them.
