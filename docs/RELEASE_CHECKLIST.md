# Release checklist (maps to `Plan/validation_plan.md` §E)

## PR gate (`APP_ENV=local`, stub LLM unless marked)

- [ ] Lint / type check (as configured in CI)
- [ ] `cd mcp_server && pytest -m gate_pr`
- [ ] `cd api && pytest -m gate_pr`
- [ ] `cd ui && pytest -m gate_pr`
- [ ] `cd system_tests && pytest -m gate_pr`
- [ ] Golden eval smoke or full `python -m eval` when the model key is available
- [ ] Dependency & secret scan (no `.env` committed; admin keys hashed only)
- [ ] OpenAPI snapshot current (`python -m nl2sql_api.rest.openapi_snapshot --check`)

## Pre-prod Azure release (`APP_ENV=azure`)

- [ ] Images build: `docker build --target mcp|api|ui …` (ODBC 18 present)
- [ ] Alembic at head on the Azure SQL **test** context database
- [ ] Contract: CM-05 on `MSSQLCheckpointSaver`, CM-07 schema (`pytest -m env_azure`)
- [ ] All `A` / `L+A` tests in validation plan (JWT/KEY/SEC with Entra test tenant)
- [ ] Golden eval on Fabric pre-prod; NL-08 parity if both envs available
- [ ] PERF-04 / RES-01 / RES-02 as capacity allows
- [ ] Manual summary review (SUM-35)
- [ ] `scripts/check_fabric_drift.py` against Fabric — findings filed, not auto-merged

## Exit criteria (§E)

1. All `PR` and `REL` tests pass; ontology waivers only those in `ontology/waivers.yml`.
2. C2–C4 (JWT, admin key, cross-user, error shape) pass with **zero** exceptions — not waivable.
3. SUM-31 and SUM-32 at 100%.
4. Golden eval targets met (or misses listed with root cause); NL-08 when both envs run.
5. Attach JUnit XML + eval JSON (+ coverage) to the release record.

## Typed answer payload (§5.6)

- [ ] SSE `answer` carries `payload_version: "1.0"` + `blocks`
- [ ] Resume `GET /messages` returns `payload` on assistant turns
- [ ] Results download CSV/XLSX works
- [ ] UI / React clients render blocks without reformatting `d`
