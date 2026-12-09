# Model 2 — Sanitized Snapshot Restore and Migration Rehearsal

**Status:** Operator runbook prepared; rehearsal NOT EXECUTED.  
**Applies to:** PR #77, branch `feat/model2-open-source-reuse`.  
**Purpose:** Prove that a sanitized, production-like PostgreSQL snapshot can be restored into an isolated environment, upgraded through the repository migrations, validated, and recovered to its pre-upgrade state without touching production.

This document is a procedure, not authorization. It does not authorize reading production data, creating/downloading a production backup, changing Neon settings, restoring any shared database, changing credentials, running scheduler workflows, or publishing to Pinterest.

## 1. Non-negotiable safety boundary

- Use a separately approved, isolated rehearsal environment. It must not be the production Neon project, production branch, Render database, or any database reachable by the deployed service.
- Never put a production connection string in a developer shell, CI variable, issue, chat, log, or this document.
- Never restore a production backup directly over production or a shared/staging database.
- Do not copy live OAuth access/refresh tokens, API keys, session cookies, encryption keys, webhook secrets, or service credentials into the rehearsal dataset. Prefer omitting credential rows entirely. If schema coverage requires rows, replace values with unmistakable nonfunctional synthetic placeholders before the archive leaves the controlled source environment.
- Remove or irreversibly replace direct identifiers and sensitive payloads in products, publication metadata, analytics, logs, and audit evidence. Review free-text fields and URLs; they can contain identifiers or secrets.
- Do not run application startup hooks, scheduled workers, GitHub workflow dispatches, background tasks, or any code path that can call Pinterest, affiliate providers, Cloudflare, DeepSeek, or other external services. The rehearsal must use SQL/migration tooling only.
- Block outbound network access from the rehearsal runner where practical. At minimum, ensure no production secrets or provider credentials are present.
- No real Pin, Board, OAuth refresh, scheduler claim, or publish operation is part of this rehearsal.
- Stop immediately if the target identity, database isolation, sanitization, or restore point cannot be proven.

## 2. Roles and evidence

The owner/operator must identify and record:
- rehearsal operator and independent reviewer;
- approval/ticket reference and approved time window;
- source snapshot identifier and source timestamp (record metadata only, never credentials);
- target project/branch/database identity proving isolation;
- PostgreSQL server version and migration tool/version;
- archive encryption and checksum verification result;
- start/end timestamps and measured restore/migration/recovery durations;
- test results, exceptions, cleanup and artifact-destruction evidence.

The operator and reviewer must be different people for the final sign-off. The current shared service API key is not a human identity mechanism; do not use it as proof of individual approval.

## 3. Pre-flight — do not proceed until every item passes

- [ ] Written owner approval for a one-time sanitized snapshot export and isolated rehearsal.
- [ ] Confirmed source snapshot mechanism, retention and access permissions with the database owner.
- [ ] Confirmed target is a disposable isolated PostgreSQL environment with a unique name and no production service connection.
- [ ] Target has no production secrets, provider credentials, OAuth tokens, or application service key.
- [ ] Outbound network egress is blocked or constrained to the approved database/artifact endpoints.
- [ ] Backup archive is encrypted at rest and in transit; decryption material is handled out-of-band by the approved secret manager.
- [ ] Sanitization procedure is reviewed before export; post-sanitization inspection is mandatory.
- [ ] A clean target can be destroyed and recreated without affecting any shared resource.
- [ ] Exact PR head and migration file set are recorded. For the current branch, migrations 014 and 015 are the Model 2 additions; the repository currently contains 18 numbered migration files because the legacy sequence has two distinct 009-prefixed files. Do not infer ordering from filename sorting alone; use the repository's migration ledger/runner ordering.

**Abort conditions:** production endpoint/hostname appears in target configuration; any live secret is found; source/target identity is ambiguous; snapshot checksum fails; sanitization is incomplete; unexpected network egress occurs; or a migration attempts destructive/backfill behavior not covered by the approved plan.

## 4. Create and sanitize the rehearsal snapshot

1. Owner/operator uses the approved database backup process to capture a consistent snapshot. Record the snapshot ID and timestamp, not its connection string or secret material.
2. Restore the snapshot into a quarantine database that is isolated from application services and outbound network access.
3. Apply the approved sanitization transformation in quarantine:
   - remove credential/token/session tables or replace all sensitive values with nonfunctional synthetic values;
   - replace account identifiers with stable synthetic IDs and update every referencing row consistently;
   - replace personal names, emails, phone numbers, addresses and free-text identifiers;
   - replace product/affiliate URLs and any embedded tracking or private query parameters;
   - remove raw provider responses, request/response headers, cookies and diagnostic payloads that may contain secrets;
   - retain only the minimum structural and representative relational data needed to test migrations and legacy compatibility;
   - preserve representative legacy schedule/job states only as synthetic fixtures, including queued, processing, succeeded, failed and uncertain states where valid.
4. Run automated secret/PII scans over the sanitized export and a manual review of high-risk text/URL fields. A scan alone is not sufficient.
5. Generate a cryptographic checksum of the sanitized archive. Encrypt it, restrict access, and transfer it only through the approved artifact channel.
6. Independent reviewer verifies the sanitization report and a sample of the restored sanitized records before migration testing.
7. If any secret or direct identifier is discovered, quarantine and destroy the artifact, document the incident, and restart from a fresh sanitized snapshot. Do not patch the leaked artifact in place and continue.

## 5. Restore baseline into disposable PostgreSQL

1. Provision a fresh disposable PostgreSQL instance with a supported version matching the intended production compatibility target. Record the exact server version and extensions.
2. Confirm the database is empty and the target identity is the approved disposable target.
3. Verify archive checksum before decryption/restore. Decrypt only into a protected temporary location with restrictive filesystem permissions.
4. Restore using the approved PostgreSQL restore utility and options compatible with the archive format. Do not use a production connection string or a shared database URL.
5. Verify baseline integrity before applying migrations:
   - expected schemas, tables, indexes, constraints and extensions exist;
   - expected legacy migration ledger entries are present;
   - row counts are within the approved sanitized fixture ranges;
   - no Model 2-only schema objects from migrations 014/015 are present in a true pre-Model-2 baseline;
   - legacy schedule/job and publication relationships are internally consistent;
   - no secrets, live tokens or direct identifiers remain.
6. Capture baseline schema-only and data-integrity reports. Do not export raw row data into CI logs.

## 6. Apply migrations and test compatibility

1. Check out the exact reviewed PR head recorded in the release ticket. Record the full commit SHA.
2. Use the repository's established migration runner and its declared ordering. Do not hand-edit migration SQL or skip migration ledger checks.
3. Apply pending migrations through the full current branch migration set, including:
   - migration 014: account-aware Model 2 scheduling additions;
   - migration 015: scheduler reconciliation audit additions.
4. Capture each migration's start/end, exit status and ledger result. Stop on the first error; do not manually mark a failed migration as applied.
5. Validate legacy compatibility:
   - pre-existing Model 1 schedules remain legacy rows with `niche_id IS NULL`;
   - existing legacy schedule/job/publication records remain present and linked;
   - legacy schedule reads and permitted updates still behave as before;
   - no legacy business rows were silently backfilled, deleted, or rewritten.
6. Validate Model 2 schema:
   - account/niche foreign-key and composite ownership constraints;
   - schedule indexes and active-schedule uniqueness;
   - Model 2-only trigger behavior and legacy-row exemption;
   - reconciliation audit table constraints and append-only protections;
   - uncertain-job/account/idempotency lineage constraints expected by the application.
7. Run the repository's PostgreSQL integration test selection against this disposable target. Do not invoke production endpoints or external provider integrations.
8. Compare post-migration schema, ledger, and approved row-count/integrity summaries with the baseline. Investigate every unexpected difference.

## 7. Recovery / rollback rehearsal

The supported recovery exercise is restoration of the known-good pre-upgrade snapshot into a fresh disposable database, not destructive down-migrations against the upgraded database.

1. Preserve the upgraded rehearsal database and its logs as evidence until the reviewer accepts the result.
2. Provision a second clean disposable PostgreSQL target.
3. Restore the same verified, sanitized pre-upgrade archive into that second target.
4. Verify the restored migration ledger is the expected pre-upgrade ledger and that Model 2-only objects from migrations 014/015/016/017 are absent.
5. Verify representative synthetic legacy rows and relationships match the baseline integrity report.
6. Record measured recovery time. Repeat once if required by the approved RTO target.
7. Demonstrate that the upgraded rehearsal database and the recovered baseline database are separate targets; no in-place destructive rollback is permitted.
8. If the application rollback scenario is tested, use the prior application artifact only against a disposable database with additive schema retained. Confirm legacy explicit-column queries still work. Do not drop migration 014/015/016/017 objects, operation-ledger evidence, or audit data as a rollback shortcut.

**Important:** A successful disposable restore does not prove Neon PITR, Neon backup retention, owner restore permissions, production RPO/RTO, or production recovery readiness. Those require separate owner-operated evidence from the actual Neon project and approved plan.

## 8. Acceptance criteria

The rehearsal passes only if all are true:

- [ ] Snapshot origin, timestamp and target isolation are documented.
- [ ] Sanitization is independently reviewed; no production secrets or direct identifiers remain.
- [ ] Archive checksum and encryption checks pass.
- [ ] Baseline restore completes without errors.
- [ ] All pending migrations apply in repository order; migration ledger is complete and consistent.
- [ ] Legacy Model 1 rows and behavior remain intact; no unexpected backfill or data mutation occurs.
- [ ] Model 2 constraints, indexes, triggers and reconciliation audit protections validate.
- [ ] PostgreSQL integration tests pass against the isolated target.
- [ ] Fresh-target recovery from the pre-upgrade archive passes and restores the expected legacy schema/data state.
- [ ] Measured restore and recovery times meet owner-approved targets, or the gap is explicitly accepted as a blocker.
- [ ] Independent reviewer signs the evidence package.
- [ ] Temporary databases, decrypted archives and working copies are destroyed; encrypted evidence retention follows the approved policy.

A failure or missing evidence means **NOT PASSED**. Do not convert a partial pass into release approval.

## 9. Evidence package template

Store only in the approved private release-evidence location:

| Field | Value |
|---|---|
| Approval/ticket | |
| Operator / independent reviewer | |
| PR head SHA | |
| Snapshot ID and timestamp | |
| Sanitization report reference | |
| Archive checksum / encryption verification | |
| Source and target isolation evidence | |
| PostgreSQL version / extensions | |
| Migration ledger result | |
| Legacy compatibility result | |
| Model 2 schema validation result | |
| Integration test run URL / summary | |
| Baseline restore duration | |
| Recovery restore duration | |
| RPO/RTO target and measured result | |
| Cleanup/destruction evidence | |
| Exceptions / unresolved findings | |
| Reviewer decision and timestamp | |

Never place connection strings, API keys, OAuth tokens, encryption keys, raw sanitized data, or sensitive query output in this evidence package.

## 10. Separate release approvals still required

Passing this rehearsal does not authorize:
- Neon production migration or restore;
- production credential inventory disclosure or key rotation;
- Render deployment or application promotion;
- merge of PR #77;
- scheduler activation, dispatch, pause/resume, or schedule creation;
- Pinterest OAuth refresh/reconnect or Pinterest API writes;
- real Pin or Board creation.

Each requires its own explicit owner approval and change window. Phase 10 remains **PRE-RELEASE / BLOCKED** until all release gates are independently evidenced and approved.


## Approved rehearsal execution checkpoint — 2026-12-09

**Owner approval:** received in ChatGPT on 2026-12-09 for a sanitized production snapshot export and isolated restore rehearsal. Approval does not waive the runbook's isolation, sanitization, archive-integrity, or independent-review controls.

### Verified source and target
- Source Neon project: `pinterest-affiliate-marketing-agent`, project ID `dry-firefly-39925447`, region `aws-us-west-2`, PostgreSQL 16.
- Source branch: `main`, branch ID `br-shy-sea-arz8zzkh`, database `pinterest_affiliate`.
- Source branch logical size: **33,701,888 bytes (~32.1 MiB)**. Neon Import Data Assistant's documented small-database limit is under 10 GB; this source is within that size range. The assistant's actual Neon-to-Neon workflow must be confirmed in Console before use.
- Read-only aggregate inventory: 2 schedules, 6 product sources, 145 jobs (94 succeeded, 1 failed, 50 queued), 99 products, 99 content versions, 99 publications (all succeeded), 1,550 period analytics snapshots, 1 credential row, 94 workflow-generation reservation rows, zero audience-insight rows, and zero trend-snapshot rows. No row contents or token values were selected.
- Analytics JSON contains only four numeric keys: `impression`, `outbound_click`, `pin_click`, `save`. Publication response metadata contains provider IDs, board IDs and created_at strings; the sanitization script clears it.
- New isolated target Neon project created: `pinterest-restore-rehearsal-20261209`, project ID `snowy-salad-89059357`, region `aws-us-west-2`, PostgreSQL 16, branch `main` ID `br-shy-lab-bfkf2qkz`, database `pinterest_affiliate`. No production service is configured to use this project. It is currently empty and has not received source data.

### Source snapshot constraint
- Attempt to create a fresh manual source snapshot was rejected by Neon with `snapshots limit exceeded`. No snapshot was created or deleted. The existing manual snapshot `production-main-pre-restore-rehearsal-20261103` remains untouched; it is stale and is not being represented as a current snapshot.
- Do not restore or clone production into a branch of the production Neon project: the runbook requires a separate project/environment.
- Neon MCP provides same-project snapshot restore/branching but no cross-project snapshot export/import action. The connected environment also does not provide a secure operator-controlled pg_dump/export channel. Do not place the production connection string in a developer shell, CI variable, chat, issue, or log.

### Sanitization implementation prepared
- Added `scripts/restore_rehearsal_sanitize.sql` on this feature branch at commit `0d4c30de17b17aad8dc7f6310cd688b1f18ea970`.
- The script refuses to run unless the target-only marker `restore_rehearsal_safety_marker` contains `pinterest-restore-rehearsal-20261209`.
- It removes all Pinterest credential rows and workflow-generation reservations; removes provider audience/trend payloads; replaces account, board, Pin, product, affiliate URL, job idempotency and generated content values with deterministic synthetic values; clears provider response/error metadata; retains only the four numeric analytics metrics and relational IDs/statuses/timestamps; and runs fail-closed post-sanitization assertions inside one transaction.
- The sanitizer has not been run. No source data has been copied to the target. Its execution requires a completed import/export by the owner/operator into the isolated target, followed by creation of the target-only marker.

### Current exact blocker / human action
- **BLOCKED at controlled source export.** The source connection string cannot be exposed to this developer shell or ChatGPT. The owner/operator must use the approved secure backup/export facility to transfer the source database into the already-created isolated target project, without putting credentials in chat or developer shell. Record the export method, consistent source timestamp, archive checksum and encryption verification. If the Neon Console cannot export directly to the target project without a source-project clone or local shell credential exposure, stop and arrange a controlled operator-run pg_dump/pg_restore environment with secrets injected out-of-band.
- After import: confirm target project/branch/database identity; create the safety marker; run the committed sanitizer; run automated secret/PII scans and manual review; generate encrypted sanitized archive plus SHA-256 checksum; restore it into a fresh disposable target branch/database; then run exact PR #77 migration order and PostgreSQL integration tests; restore the same sanitized archive into a second clean target for recovery timing; obtain independent reviewer sign-off; destroy temporary data and decrypted artifacts.
- **No rehearsal pass is claimed.** No production snapshot was created, no production export was performed, no source data was copied, no sanitization or migration was run, no production SQL write/restore/credential operation/scheduler operation/Pinterest write/merge/deployment occurred.


### Sanitizer script and exact-head CI follow-up
- Sanitizer script: `scripts/restore_rehearsal_sanitize.sql` (commit `0d4c30de17b17aad8dc7f6310cd688b1f18ea970`). It requires the target-only safety marker and executes all redaction plus assertions in one transaction.
- The marker must be created only after the source has been imported into the isolated target and its identity has been verified:
  ```sql
  CREATE TABLE public.restore_rehearsal_safety_marker (
      marker_key TEXT PRIMARY KEY,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now()
  );
  INSERT INTO public.restore_rehearsal_safety_marker (marker_key)
  VALUES ('pinterest-restore-rehearsal-20261209');
  ```
- Exact PR #77 head after the runbook/sanitizer additions: `8c6121290a7bd099699e5920f280391661549609`. GitHub Actions Model 2 PostgreSQL integration run [48247962201](https://github.com/shehrozali6465372-ctrl/Pinterest-affiliate-marketing-agent-/actions/runs/48247962201) **PASS**: disposable PostgreSQL service healthy, dependency audit and integration tests completed, full 18-file migration ledger verified, fixture cleanup passed, container stopped.
- This CI run validates the existing Model 2 migration/test suite, not the real sanitized production dataset or execution of the new sanitizer SQL. The sanitizer remains unexecuted until the owner/operator completes the secure export into target project `snowy-salad-89059357`.
