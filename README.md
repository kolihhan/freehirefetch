# freehirefetch

Public-data firehose for broad SG/CN/MY engineering-job discovery from FreeHire.

It deliberately contains **no personal job-search data**. It fetches FreeHire's public API, validates pagination/filter behavior, applies only conservative title-level hard drops, exact-deduplicates unchanged jobs, and publishes machine-readable discovery feeds.

## Run

Use the firehose entrypoint for normal discovery:

```bash
python firehose_fetch.py --mode bootstrap
python firehose_fetch.py --mode delta
python firehose_fetch.py --mode full
```

`firehose_fetch.py` reuses the tested `freehire_fetch.py` worker while widening its search scope to broad early-career engineering categories: generic software engineering, backend, frontend, fullstack, mobile, data engineering/science/analytics, ML/AI, QA, security, solutions engineering, DevOps, SRE, and network engineering. Developer-relations and technical-writing categories are intentionally excluded so they do not consume engineering search capacity.

Singapore and Malaysia use five category windows so one 10,000-row API window cannot crowd out other engineering lanes:

1. SWE — software engineering / backend;
2. AI + data — data engineering/science/analytics / ML / AI engineering;
3. QA — QA/test roles;
4. infra — security / solutions engineering / DevOps / SRE / network engineering;
5. frontend / fullstack / mobile.

Each SG/MY shard may scan up to FreeHire's 10,000-row window. Results are unioned and exact-deduplicated by job identity before event classification. CN retains two engineering category windows and adds a bounded category-independent Chinese AI title recovery window (`title:大模型 OR title:智能体 OR title:自然语言处理`). SG and MY additionally have two category-independent title recovery windows: research (Research Engineer, Research Assistant, Research Associate, Research Scientist and Applied Scientist) and AI engineering (AI Engineer, LLM Engineer, Agent Engineer, NLP Engineer). The provider matches all quoted words in any order; these windows are discovery hints, not exact title phrases or applicant eligibility. The existing candidate evidence score and exact deduplication remain in force. MY retains the same disjoint category windows; title recovery adds candidates outside their categories (including uncategorized research titles). The split addresses observed uncapped totals of 10,783 for the former SG SWE window and 12,209 for the former MY broad window; totals can change. The CN recovery window addresses observed upstream classification gaps; it is not an exhaustive market scan or a fit verdict. Chinese candidate scoring reuses the existing role evidence classifier when the English-only score falls below the threshold.

- `bootstrap`: max-page SG + CN + MY scan; seeds fetched identities and emits initial `NEW` events for jobs FreeHire first saw within 30 days under the firehose scope.
- `delta`: hourly path using `open_within_days=2` overlap. If the last successful ingestion was at least 36 hours ago, the same invocation uses the existing bounded full scan and refreshes coldstart. Health records the requested/effective mode, reason and previous-success gap; this is recovery on the next trigger, not a scheduling guarantee or proof that transient closed roles were recovered.
- `full`: max-page daily backstop/state refresh; newly discovered broad-scope jobs still use the 30-day initial-event window. A full run also refreshes `feed/coldstart.json` from the complete jobs/JD text seen in that scan.

FreeHire's public search window is capped at 10,000 rows **per query window**, 100 rows per request. Sharding improves Singapore and Malaysia coverage but still does not imply exhaustive market coverage.

## Independent maintained aggregators

The `Independent Job Aggregators` Action runs every four hours and on relevant code pushes. It fetches AI Dev Jobs' documented public read API and Dev Global Jobs' documented API independently of FreeHire, for SG/MY/CN, with bounded pages, no account, paid service, or private applicant data. The AI Dev Jobs scan preserves old FreeHire proxy rows as retained/unverified rather than rescanning or deleting that source. Dev Global Jobs searches AI, LLM, Agent and additional CN-language queries. The separate read-only JobRadar job collects bounded CN social/campus source links in its Actions log; it does not republish its JD corpus. Source health remains separate; failure is not a zero-job result. The existing clean-feed publisher merges the source snapshots; the private job-resources consumer still verifies and filters.

Powered by [Dev Global Jobs](https://devglobaljobs.com); original source links are retained. [AI Dev Jobs public API](https://aidevboard.com/docs). [Dev Global Jobs developer documentation](https://devglobaljobs.com/developers).

## Legacy public ATS discovery (manual recovery only)

Routine collection uses maintained aggregators. PR [#59](https://github.com/kolihhan/freehirefetch/pull/59) disabled automatic ATS, browser-liveness and CN-native workflows; their retained public snapshots are historical/unverified until explicitly checked.

Separate from FreeHire, `ats_discovery.py` scans a **configured set of first-party employer ATS boards**, using public HTTP JSON endpoints only: **Ashby, Greenhouse, Lever, SmartRecruiters, and Workday CXS**. No Playwright, browser cookies, login, API key or candidate data.

- Config: `ats_boards.json` (SG/MY/CN official career-board owners).
- GitHub Actions: `.github/workflows/ats-discovery.yml` (explicit manual dispatch only).
- Live public machine artifacts: `feed/ats/current.json` (snapshot), `feed/ats/changes.json` (ephemeral latest-run delta), `feed/ats/health.json` (per-board complete/error status).
- **Always consume `current.json` for review recovery.** `changes.json` is overwritten and is not a lossless downstream event journal.
- Ashby roles without API `jobs[].id` are recovered using the exact employer-owned role UUID in `jobUrl`; public `isListed=false` records remain `DIRECT_LINK_ONLY` and are **not** assumed to be application-ready. Public salary summary/components, employment type and direct `applyUrl` are preserved in the source feed when supplied by the employer. These are evidence, not salary/visa/permanence or prior-application verdicts.
- Workday boards with a global vacancy count over the public search-window cap can use **explicit keyword windows**. Their `scope: targeted_keywords` status is not a claim of full company coverage. A failed board preserves its previous candidates rather than declaring them closed.
- Public candidate count is not eligibility. An ATS listing still requires the **full exact JD, liveness, hard qualifications, open/closed GitHub Issue history, Gmail application dedupe, and true apply route** before promotion into the private `kolihhan/job-resources` APPLY/CHECK queue.
- The private queue and applications remain entirely in `kolihhan/job-resources`; this public repo never stores user data, applicant outcomes, or submitted application state.

Offline tests: `python -m unittest -v test_ats_discovery`. New boards should use verified official board URLs and have their source/geography and paging checked. In particular, a board with many irrelevant AI-branded but generic roles is *not* high eligible-role yield.

## Public batch ownership (legacy paths, manual recovery)

All **public, profile-agnostic source batches** run here, not in `job-resources`.

- `ats_discovery.py` pulls employer-controlled ATS boards and publishes `feed/ats/markets/{SG,MY,CN}.json` for exact IDs. Full employer-published JDs stay in `feed/ats/jd/{market}-{shard}.json`; `feed/ats/jd/index.json` **v2** maps exact canonical job URL and title to its shard and last successful source check time.
- `market_api_collect.py` uses the public FreeHire/AI Dev Jobs APIs to produce `feed/market-api/{SG,MY,CN}.json`, `health.json` and `platform-coverage.md`. API aliases are not native-board scans. When an entire market's API sources fail, keep the last usable public snapshot and report the outage explicitly.
- The manual-only `.github/workflows/ats-discovery.yml` retains legacy full collection; the new independent Action refreshes the separate maintained aggregator APIs without enabling legacy crawlers. Source identity, JD text, freshness, provider failures and generic technical title signals are public **evidence**, never applicant fit, eligibility, Gmail dedupe, APPLY/CHECK or permission to contact an employer.
- CN native public sources: `.github/workflows/cn-native-discovery.yml` may run on explicit dispatch only, using bounded rotating Liepin public JSON queries and three official-company discovery queries through pinned `@ha7ch/job-pro@1.2.1`. It publishes `feed/cn-native/liepin-raw.json`, `jobpro-{ai,backend,swe}.json` and `health.json`. This is **not** exhaustive China/BOSS/牛客 market coverage, and the 164 sampled Liepin jobs in the first verified run are not qualified applications. Public run: https://github.com/kolihhan/freehirefetch/actions/runs/42822277162.
- `kolihhan/job-resources` consumes these **already-published** artifacts. It does not repeat ATS/API batch collection; the user's private matching rules, lifecycle, evidence decisions, application and all outbound communication belong exclusively there. A full JD here is never proof an application is already submitted.

## Candidate feeds

The clean review pages put substantive AI work, fresh route/observation evidence, and exact job identities ahead of lower-evidence rows, with early-career signals prioritized over explicit senior/PhD/internship/minimum 3+ year signals. No record is removed; this is a review order, not a fit or liveness verdict. Consumers must still deduplicate using stable ID + fingerprint, not page positions, and check the complete JD and actual route.

### Incremental feed

Every firehose run writes `feed/candidates.json`: a **derived machine triage artifact**, not a second human tracker.

The snapshot contains only AI/ML/research jobs that emitted a `NEW` or `CHANGED` event in that exact ingestion run. Unchanged jobs are not repeated on every hourly scan. Each candidate carries its event `kind` and monotonic `seq`, so downstream review can process only fresh work.

### Cold-start feed

Every `full` scan also writes `feed/coldstart.json`. Unlike the incremental feed, it is built from **all current jobs captured by the full API scan**, including unchanged jobs. It exists so downstream private consumers can perform a one-time/history-aware cold start without asking an LLM to replay the compact event log one sequence at a time.

The cold-start feed deliberately does **not** contain personal application history and does not decide whether a candidate has already been reviewed. That private dedupe belongs downstream. `feed/index.json` and its sequence pages are the durable audit/recovery event log; they are not the preferred normal review queue. The redundant `feed/events.jsonl` is retained only while it fits below 90 MiB. When larger, ingestion publishes the same retained events via sequence pages and reads them on the next run; clients must use the index/pages rather than rely on a monolithic file. Newly emitted candidate events retain the original compact scored `candidate_rows` (including the existing bounded excerpt). Clean Feed recovers evidence-backed intervening candidates since the last coldstart, dedupes by existing source identity, and gives the latest delta precedence. Recovered observations are retained/unverified, not fresh openings. Legacy events without this evidence are not rescored or inferred. The preceding aligned candidate snapshot may restore its exact retained event evidence on the first upgraded ingestion (#78). New evaluated events with no selected candidate row explicitly record an empty array (#79), which is not proof of closure or ineligibility; `source_run_health.freehire.event_recovery` exposes retained-log diagnostics. Retention remains 30 days; no new queue or scheduler.

Material AI relevance in both candidate feeds is scored from title, FreeHire category and public JD text. Strong AI titles can pass directly; generic SWE/backend/full-stack titles only pass when the JD contains several concrete AI signals such as LLMs, agents, RAG, retrieval, model training or evaluation. A single casual AI mention is intentionally not enough.

The candidate feeds are **not capped per market**. SG contract/fixed-term ordinary engineering roles are retained as source evidence for downstream review (not proof of direct employment); explicit freelance, part-time and internship ordinary roles remain excluded. Other-market non-permanent ordinary engineering roles are still removed, but Research Assistant / Research Associate / Research Officer / Research Engineer / Research Scientist-style roles are preserved for downstream research-exception review instead of being machine-dropped. The feeds contain compact AI-relevance signals plus a short JD excerpt and exclude the worker's existing title hard-drops. They do **not** decide APPLY/CHECK/SKIP, do not perform Gmail/GitHub dedupe, and do not create Issues or submit applications.

### Pagination coverage

`feed/clean/index.json` exposes this evidence under `source_run_health.freehire`, including the ingestion timestamp, candidate snapshot alignment and per-window statistics. A matched ingestion at most three hours old is recent; missing/legacy health stays unknown, and mismatched or stale candidate snapshots never claim a current observation. Recent partial windows remain explicitly partial. This is discovery evidence, not vacancy liveness or applicant eligibility.

`health.json` records `scan_windows` with page counts, provider totals, unique and duplicate rows, and coverage status. `REPORTED_WINDOW_COMPLETE` means the observed rows reconcile with the provider-reported total, not that the whole market is covered. `CAPPED`, `UNSTABLE`, and `NOT_SCANNED` are explicitly partial; a short nonterminal page is retried once at the same offset. A recovered window is explicitly UNSTABLE and records short_page_retries. Persistent short pages, malformed rows, and missing totals fail the run before replacing existing public state. The existing window caps and schedule are unchanged.

## Maintained external source decisions (2026-12-01 MYT)

Bounded read-only audits, not exhaustive market or applicant eligibility checks. Do not restart legacy scheduled crawlers or promote raw reported counts to usable vacancies.

| Source | Verified decision | Evidence |
| --- | --- | --- |
| FreeHire | Active ingestion; 15 live windows complete in controlled delta. | [#77](https://github.com/kolihhan/freehirefetch/pull/77), [#78](https://github.com/kolihhan/freehirefetch/pull/78) |
| Jobs Every Hour | Supplemental lookup only: no search pagination, 8/10 recognized exact ATS identities already present in the 12-detail sample. | [#73](https://github.com/kolihhan/freehirefetch/pull/73) |
| Xiaozhaobao | No bulk ingestion: jobs endpoint 429 in probe, original source URL withheld, redistribution restrictions. | [#73](https://github.com/kolihhan/freehirefetch/pull/73) |
| YubHub | Not selected: no verified SG/CN/MY country catalogue coverage. | [#63](https://github.com/kolihhan/freehirefetch/pull/63) |
| StartupJobs Singapore | Low-priority supplemental lookup: 261 reported SG listings, nine posted in seven days, four sampled details expose only provider redirect routes. | [#74](https://github.com/kolihhan/freehirefetch/pull/74) |
| Finder Jobs | UNVERIFIED_TIMEOUT at MCP initialization; do not report zero jobs. | [#75](https://github.com/kolihhan/freehirefetch/pull/75) |
| Job Seek | Supplemental lookup only: no pagination; 10 details returned provider URLs rather than exact employer ATS IDs; CC BY-NC data restrictions. | [#76](https://github.com/kolihhan/freehirefetch/pull/76) |

### Independent CN source follow-up (2026-12-01 MYT)

- **Job Radar** ([source](https://github.com/lijiaqi-AI-Product-Manager/job_radar), [data license](https://github.com/lijiaqi-AI-Product-Manager/job_radar/blob/main/docs/DATA-LICENSE.md)): actively maintained independent query dataset and CLI/MCP; author-reported 2026-11-26 snapshot contains 315,373 visible records, 307,662 with JD. These are source-reported inventory, not distinct live jobs. MIT covers code only; no independent dataset license grants third-party content redistribution. Keep separate read-only queries and source-specific attribution; do not mirror its database or JD into this public feed without applicable rights. No new integration or incremental yield claim in this pass.
- **AI Job Radar** ([source](https://github.com/krisaruz/ai-job-radar)): compared complete published daily JSON files for Nov 29 and 30; each contains 126 distinct platform/job-ID pairs, 122 nonempty distinct URLs, 113 descriptions longer than 100 characters on Nov 30. Zero identity additions/removals; only `scraped_at` changed for all 126 rows. Both days' files are accessible, but a refreshed timestamp alone does not establish source liveness. No repository-level license identified. Supplemental lookup only; no bulk republication or claimed incremental coverage against FreeHire.
- **AI Career Radar** and **AI Jobs Finder**: checked repository trees; no maintained downloadable job snapshot identified. Do not duplicate collection machinery.
- **Jobiba**: three bounded API calls timed out; no coverage evidence ([#84](https://github.com/kolihhan/freehirefetch/pull/84)). Do not treat unavailable as zero.
- **CN extra title windows**: paired live two-day REST experiment found zero additional core-AI duties or selected candidates ([#87](https://github.com/kolihhan/freehirefetch/pull/87)); leave production queries unchanged. Not proof of long-term coverage completeness.

Future source adoption requires verified target-country coverage, usable identifiers and employer routes, freshness, compliant reuse, and incremental value after exact-source deduplication.

Clean projection recognizes exact public Workable shortcode URLs and board-scoped Teamtailor numeric job URLs (including title slug changes). FreeHire provider hints remain attributed review evidence, not automatic cross-source merges. Existing literal URLs of these two types can acquire new canonical IDs; compare the migration audit before publishing and preserve historical checkpoints. No application-liveness probe or collection schedule is enabled by this recognition. Keep applicant matching and all applications outside this repository.

## Automation

GitHub Actions runs on the repository's public standard runner:

- hourly delta at minute `17`;
- daily full backstop at `18:43 UTC`;
- manual `workflow_dispatch` for bootstrap/delta/full probes;
- a separate `FreeHire Cold Start` workflow can run an explicit full-scan refresh without changing the trigger contract of the normal ingestion workflow.

The worker needs no API key or paid service. It commits only changed public state (`feed/`, `state/`, `health.json`).

## Public state

- `feed/index.json` + `feed/pages/`: 30-day rolling `NEW`/`CHANGED` event feed with monotonic `seq`; `feed/events.jsonl` is an optional small legacy mirror.
- `feed/candidates.json`: latest-run incremental AI/ML/research review candidates only.
- `feed/coldstart.json`: latest full-scan set of current plausible AI/ML/research candidates for downstream cold-start dedupe/review.
- New events also retain sentence-level `visa_signal` (`positive`/`negative`/`ambiguous`/`none`) and `visa_evidence` extracted from FreeHire's public JD snippet; absence of a signal is not proof that the full employer JD says nothing about sponsorship.
- `state/seen.json`: exact machine-dedupe state, bounded by current/recent identities.
- `health.json`: latest successful run metadata including `first_seq` / `last_seq`.

FreeHire enrichment (seniority, experience, employer type, visa hints) is **not employer truth**. It can add flags. Clear mature titles such as Staff/Principal/Lead/Manager/Director and internships remain title-level hard drops. A `Senior` title alone is now a `senior_title_hint`, not a source-level rejection, so downstream JD review can decide whether the actual experience/ownership requirements are viable.

## Test

```bash
python -m unittest discover -s tests -v
python -m py_compile freehire_fetch.py firehose_fetch.py candidate_snapshot.py
```

No paid API, browser automation, private cookies, or required secret.
