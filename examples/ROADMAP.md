# Project Roadmap

Use status markers on item headings so automated PR triage knows which items are open (`⬜`), active (`🟨`), completed (`✅ (YYYY-MM-DD)`), or parked (`⏸️`).

## Phase 1 — Core Capabilities

### 1.1 ⬜ Structured Configuration File Support

#### Proposal
Load typed YAML/JSON configuration from `--config` with environment-variable overrides and schema validation.

#### Acceptance Criteria
- [ ] CLI `--config` flag parses valid config files and rejects unknown keys with actionable errors.
- [ ] Environment variables override config file values deterministically.
- [ ] Backward compatibility preserved for existing defaults when no config file is provided.
- [ ] Unit and integration tests cover valid, invalid, and partial configurations.

### 1.2 🟨 Streaming Export Pipeline

#### Proposal
Add memory-bounded streaming export for large result sets with clean cancellation and resource cleanup.

#### Acceptance Criteria
- [ ] Streams records incrementally without buffering the full dataset in memory.
- [ ] Closes file handles and network connections cleanly on context cancellation or error.
- [ ] Benchmark/regression tests verify throughput and bounded memory usage.

### 1.3 ✅ (2026-11-20) Health Check Endpoint

#### Proposal
Expose `/healthz` and `/readyz` HTTP endpoints with dependency readiness checks.

#### Acceptance Criteria
- [x] Returns `200 OK` when ready and `503 Service Unavailable` when dependencies fail.
- [x] Documented in `README.md`.

### 1.4 ⏸️ Experimental Plugin Sandbox

#### Proposal
Deferred until Phase 2 stabilizes plugin lifecycle hooks.

## Backlog

- **B1** ⬜ Add CSV output formatter to CLI status command
- **B2** ✅ (2026-11-15) Document release branching workflow in `CONTRIBUTING.md`
