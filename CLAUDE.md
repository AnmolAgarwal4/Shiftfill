# ShiftFill
Spec: docs/SPEC.md. Build log: BUILD_LOG.md.

Commands
- Run everything: docker compose up
- Tests: docker compose run --rm api pytest -q
- Lint/types: ruff check . && mypy app
- Migrate: docker compose run --rm api alembic upgrade head
- Seed: docker compose run --rm api python -m scripts.seed
- Evals: docker compose run --rm api python -m evals.run
- Dashboard: cd web && npm run dev

Rules
- LLM only for language tasks; eligibility logic is plain code in app/domain/.
- All state changes via app/domain/transitions.py.
- Tests use FakeLLM; never call the real LLM in unit tests.
- Synthetic data only. No PHI.
