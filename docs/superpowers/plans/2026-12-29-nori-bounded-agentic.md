# Nori Bounded Agentic Implementation Plan

> **For agentic workers:** Implement task-by-task with native subagents, TDD, scoped file ownership and an independent review before final integration.

**Goal:** Ship a working document agent that plans, selects retrieval tools, observes coverage, conditionally retrieves again, and publishes only grounded answers or explicit fallbacks.

**Architecture:** Preserve FastAPI/PostgreSQL/pgvector/Graphiti/provider stack. Add a request-scoped budget and bounded controller; reuse existing generation as a baseline and as the controller's final synthesis. Persist public run metadata inside the existing JSONB steps envelope (backward-compatible reader), avoiding DB migrations.

**Tech Stack:** Python, Pydantic, asyncio, FastAPI, React/TypeScript. No new packages or provider changes.

**Spec:** docs/agentic-rag-upgrade-design-20261229.md; current user explicitly requests implementation and subagents.

## Global Constraints

- Preserve `.env`, original corpus/volumes, thesis and unrelated edits. No package installation, external provider substitution, push or deploy.
- At most 3 planned tasks, 2 retrieval rounds, 12 admitted documents, 24000 context characters, 2 concurrent retriever calls, 8 model attempts and one answer repair.
- Public events contain operations/outcomes, never model private reasoning. Tool output cannot override tenant/tools/budget/provider.
- All provider calls use the selected profile. No retry on quota/auth; finite transient retry within budget.

## Review Focus

- Missing/duplicate claim verdict must not publish a verified answer.
- Same document with a new span is new evidence; changed query without new evidence must terminate.
- Dependency follow-up cannot use an unsupported model assertion as fact.
- Tool failure is different from zero matches; partial answer must remain partial after reload.
- ContextVar budget/profile must reset on cancellation/error and remain isolated under concurrency.

### Task 1: Evidence preservation (worker evidence)
Files: agents/tools.py; new backend/tests/test_evidence_preservation.py.
Interface: preserve fuse_sources/expand_evidence signatures; return original exact passages plus evidence_id, content_hash, spans/chunk indexes when known. Keep max_documents and context limits, tenant provenance.
- [ ] Write and observe failing regressions for long-hit survival, multiple hits, exact spans and per-document limits.
- [ ] Implement minimal preservation without discarding lexical-only sources or graph provenance.
- [ ] Run focused tests and original expansion tests; independent review.

### Task 2: Grounding and provider adapter (worker grounding)
Files: agents/critic.py; new backend/tests/test_grounding_guards.py.
Consumes: budget.py current_budget ContextVar; budget.consume_model_call(), remaining(), BudgetExceeded.
Produces: is_quote_supported exact whitespace/NFC matching; verify_answer(query,context,answer,expected_claims=None), one verdict per expected claim_id, text/source mapping validation. complete keeps its signature, counts each actual attempt, clamps timeout and stops quota/auth retry.
- [ ] Write RED tests for negation/numeric quote and missing/duplicate/foreign claim IDs, quota attempt count and budget isolation.
- [ ] Implement while maintaining legacy 3-argument verifier contract for baseline.
- [ ] Run focused tests and provider tests; independent review.

### Task 3: Controller and budgets (Lead)
Files: new agents/budget.py, agents/controller.py; router.py, config.py; new backend/tests/test_agent_controller.py.
Interfaces: AgentController.run(state, search, generate, llm), search(query,tools)->{sources,errors}, generate(state,sources)->existing output dict. Runtime state flag agentic enables controller; API/CLI explicitly enable by default, internal legacy callers remain baseline-compatible.
- [ ] RED tests cover genuine tool selection, gap-driven second search, full evidence/no-new-evidence stops, invalid plans, dependency ordering, tool restrictions and budgets.
- [ ] Add validated JSON plans/coverage, shared retrieval semaphore and budget context, operational events and stop_reason.
- [ ] Integrate grounded generation using pre-retrieved sources; enforce every generated claim verdict, safe partial/unknown outcomes.

### Task 4: Product and startup integration (Lead / scoped worker follow-up)
Files: main.py, schemas.py, cli.py, frontend/src/{App.tsx,types.ts,index.css}; start/stop scripts and compose.
- [ ] RED API tests: agentic default on, trace response/persistence/reload, tenant filtering, legacy steps readable.
- [ ] Store versioned metadata in steps JSONB envelope and expose plan/tools/coverage/outcome in UI; preserve current chat API.
- [ ] Make compose localhost-only; stop only verified Nori processes; check startup status and rollback owned children. Validate PowerShell parsing, frontend build/lint.

### Task 5: Verification, evaluation, docs
- [ ] Fix/add versioned evaluator reading actual sources with no fake metric fallback; dry-run offline fixtures and explicitly separate live requests.
- [ ] Full backend tests, build/lint, independent review and relevant repair tests.
- [ ] Restart only owned Nori processes; real synthetic document queries, at least single and multi-hop, no-evidence and error handling; cleanup fixtures.
- [ ] Update README with actual architecture, limitations and reproducible commands. Record measured results without promising hallucination elimination.

## Ledger / rulings

- User has explicitly requested continuing implementation with subagents; do not reopen design/execution permission.
- Two workers own disjoint modules; Lead owns budget/controller/router/API/UI. Final reviewer sees spec/diff/tests, not coder reasoning.
- Existing library calls without `agentic=True` retain baseline behavior to keep compatibility; shipped API and CLI default to agentic. Baseline tests remain useful, new controller/API tests prove product path.
- No commits/push by workers; keep reviewable working diff on feature branch, preserve user's dirty work.
