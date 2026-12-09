# Affiliate Product URL Manager and 30-Day Scheduler

## Current operational status — 2026-12-09 17:08 PKT (authoritative)

This section supersedes historical verification notes and earlier incident counts below.

### P0 expired-schedule guard and P2 lifecycle correction

- PR #78 is OPEN and NOT MERGED: https://github.com/shehrozali6465372-ctrl/Pinterest-affiliate-marketing-agent-/pull/78.
- Latest branch head: `5d0c82d4625367ab8ada8c1d880138a3c934f6e2`.
- The worker refuses claims outside the inclusive campaign window in the schedule's IANA timezone and re-checks immediately before publication.
- Migration `020_expired_affiliate_schedule_status.sql` adds the explicit `expired` schedule state.
- At worker start, active schedules whose local date is later than `ends_on` become `expired` only after `schema_migrations` records `020_expired_affiliate_schedule_status.sql`. Before that migration is applied, the transition is skipped (so the old CHECK constraint cannot reject the new value); the claim predicates still block jobs outside the inclusive campaign window. Their queued job rows remain untouched. After migration, the next authorized worker invocation releases the unique active-account schedule slot without silently cancelling or deleting queued work.
- Candidate selection locks both job and schedule rows. The in-flight publication behavior remains bounded: a job already claimed before expiry may finish; no later queued job can be claimed from an expired schedule.
- A new PostgreSQL regression test proves the schedule becomes `expired`, the queued job remains `queued` with no attempt/lock mutation, and a replacement active schedule can be created for the same account.

### Latest CI evidence

- Red test commit `22b17f9d7971c5840de08abc0123d5fc27dacc58`: Python CI failed exactly because the expired schedule remained `active` (188 passed, 1 skipped, 1 regression failure). This reproduced Codex's P2 finding.
- Green head `5d0c82d4625367ab8ada8c1d880138a3c934f6e2`: Python CI run `48298319982` PASSED; full PostgreSQL-backed suite: 189 passed, 1 skipped. Bandit passed; pip-audit reported no known vulnerabilities.
- Python tests run `48298320136` PASSED.
- One Starlette/httpx deprecation warning and GitHub Actions Node 20 runtime deprecation warning remain non-blocking.
- Fresh Codex review has been requested against the latest head; its receipt is still pending. Do not treat the older review of `b696719` as review of the current code.

### Production incident and operational boundary

- Production schedule #2 remains `active`, timezone `America/New_York`, `ends_on=2026-12-04`; last read-only verification found 11 successful Pins with non-null Pinterest Pin IDs completed after the campaign window and 50 queued jobs still present.
- The production GitHub Actions worker workflow was removed from `main` in commit `af4a3c7e21bfd434a91d62c3fc404a13b8a76a30`. GitHub API reports workflow ID `406901949` state `deleted`; the latest historical scheduled run is run #103 (`48213459757`). No newer scheduled run was present in the inspected Actions history.
- Important: Render auto-deploy is enabled on `main`. The workflow-removal commit triggered Render deployment `dep-dcck5l49v7es73arfad0`, now `live`. This deployment contains no application-code guard; it only deploys the main-branch code plus the removed GitHub workflow file.
- The Render service remains active and the protected `/affiliate-scheduler/run-due` endpoint is not disabled by deleting the GitHub workflow. Other authenticated callers could still invoke it. The expired schedule in production remains active because migration 020 and PR #78 code have not been merged/deployed.
- The 50 queued production jobs remain untouched. No production DB migration, row mutation, job cancellation, Pinterest write, credential change, or PR merge was performed.
- Production remains NO-GO. Keep PR #78 unmerged until fresh review and all required checks complete. Merge/deploy and any production queued-job disposition require separate explicit authorization.

### Migration compatibility and deployment ordering

- The Render Agent service auto-deploys commits to `main`; merging application code can deploy before an operator applies the additive migration.
- The worker therefore checks the `schema_migrations` ledger before writing status `expired`. If migration 020 is absent, no incompatible status update is attempted; the timezone-aware candidate predicates still prevent any expired job from being claimed or published.
- Migration 020 must still be applied explicitly under a separate owner-approved production migration action. Once recorded, the next authorized worker invocation performs the `active` → `expired` transition. Application startup does not auto-run migrations.
- The GitHub cron workflow remains removed. Do not manually dispatch the worker as a test; the authenticated endpoint may still be called by other authorized clients.

### Next release gates

1. Obtain fresh Codex review of the exact latest head and resolve any findings.
2. Verify the full required CI matrix and migration ordering against the release branch.
3. Obtain explicit owner authorization before merging/deploying the guard.
4. After authorized deployment, verify the live Render commit and that the expired production schedule is marked `expired` while all 50 queued rows remain unchanged.
5. Decide queued-job disposition separately; do not cancel/delete/expire those jobs implicitly.
6. Recheck whether any other authenticated caller can invoke the worker endpoint; GitHub cron removal alone is not a complete endpoint kill switch.


## Target behaviour
- Register up to 10 affiliate product sources for one schedule.
- Preserve each affiliate URL exactly as submitted, including tracking query parameters.
- Create a 30-day schedule with at most five scheduled slots per local calendar day (150 total slots).
- Store an IANA timezone and resolve each slot to an absolute timestamp.
- Select enabled sources fairly; do not assume one product should be posted five times daily.
- Persist one stable idempotency key per slot.
- Enforce a maximum of five successful publications per local day, including after retries or delayed worker invocations.
- Pause/cancel without deleting audit history.
- Treat uncertain Pinterest outcomes as reconciliation-required; never automatically retry an uncertain Pin create.
- Reuse the existing image/content generation and canonical publication-ledger path. No second direct Pinterest Pin writer.

## Scheduling runtime
Render Free web services can sleep, so an in-process timer is not dependable. Use an external GitHub Actions cron trigger to wake a protected worker endpoint. The worker must claim jobs transactionally with PostgreSQL row locking (FOR UPDATE SKIP LOCKED), enforce per-day success caps in the database, and remain idempotent when cron invocations overlap or arrive late. GitHub Actions cron is best-effort and may be delayed; exact-minute publication cannot be promised.

## Safety and activation
Creating the schema or deploying code must not create a schedule, board, or Pin. Schedules start as draft. Only an explicit activation action may enqueue jobs and enable publishing. Tests use mocked providers and isolated test PostgreSQL. Never call production Pinterest publish endpoints in tests.

## Milestones
- [x] Isolated feature branch created.
- [x] Additive queue schema migration drafted; no production data is seeded.
- [ ] Authenticated source and schedule management APIs.
- [ ] Transactional activation and deterministic 30-day job generation.
- [ ] Due-job claiming, bounded retries, uncertain-outcome reconciliation and daily success cap.
- [ ] External scheduled worker workflow.
- [ ] Isolated PostgreSQL and mocked-provider tests.
- [ ] PR and required CI checks.
- [ ] Keep production schedule inactive until product data is supplied and explicitly activated.


## Implemented on the feature branch

- Draft schedule API accepts 1–10 product sources and preserves affiliate URLs without rewriting tracking parameters.
- Draft schedule records account, IANA timezone, start date, duration (1–30 days), daily limit (1–5), and board metadata.
- Explicit activation transaction creates deterministic local-time slots at 09:00, 12:00, 15:00, 18:00, and 21:00 (limited by daily_pin_limit), converted to UTC. Product sources are assigned round-robin.
- Pause endpoint cancels queued jobs but retains history.
- Protected worker claims at most one due job per invocation using PostgreSQL row locking, invokes the existing product workflow, retries selected pre-publication 503 failures with bounded backoff, and quarantines uncertain outcomes rather than replaying them.
- Hourly GitHub Actions workflow invokes the protected worker. It is best-effort; posting can be delayed. It only processes jobs after an operator has activated a schedule.
- Tests cover source-count validation, timezone validation, tracking URL preservation, draft-only creation, and API-key enforcement.

## Verification boundary

These changes are on the feature branch only. CI has not yet run against this branch. No migration has been applied to production Neon, no production schedule has been created or activated, and no Pinterest board or Pin has been created.


## Deployment order (not executed)

1. Merge only after all required CI checks pass.
2. Deploy the Agent application.
3. Apply the additive schema explicitly with `python scripts/migrate.py` against the intended database. The application does not run migrations automatically at startup.
4. Verify the new tables using read-only SQL.
5. Verify authenticated schedule creation in draft mode with test data only.
6. Configure the GitHub Actions secret already used by the protected Agent workflows; verify the worker workflow while no active schedule exists.
7. Only then, after the owner supplies product URLs and explicitly authorizes activation, create and activate a production schedule.

The current PR does not run step 3, does not alter Render settings or GitHub secrets, and does not activate a schedule.

## Operational semantics

- Only one active schedule is permitted per Pinterest account, preventing overlapping schedules from bypassing the account-level five-per-day cap.
- A schedule cannot start on a past local calendar date. Its configured posting slots use the schedule's IANA timezone.
- Pause cancels queued work; a job already claimed and running may finish. The API response explicitly reports this.
- A missing/disabled product source is marked failed and the schedule is still eligible to complete.


## Production incident recheck — 2026-12-09 (historical evidence)

The read-only incident evidence above is superseded by the authoritative operational status section at the top of this document. Earlier counts of 51 queued jobs and earlier statements that no worker pause or deployment occurred are historical snapshots, not current state.
