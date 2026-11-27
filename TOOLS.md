# Tool usage record

Complete the table before submission. Include AI assistants, search engines, documentation sources, and open-source code that influenced the implementation. Replace the example rows and add rows as needed.

| Tool or source | Use | Files materially influenced |
|---|---|---|
| Claude Code (Claude Opus 5.5) | Explained the exercise. Designed and generated the Module 1 API, tests, and documentation. | `q1_api/app/`, `q1_api/tests/`, `q1_api/pytest.ini`, `q1_api/README.md`, `requirements.txt`, `.gitignore` |
| Claude Code (Claude Opus 5.5) | Designed and generated Module 2: OCR client and background processing, export and delivery, tests, measurement and recovery scripts. Ran the measurements and experiments in `REFLECTION.md`. | `q1_api/app/`, `q1_api/tests/`, `q2_integration/`, `REFLECTION.md` |
| Claude Code (Claude Opus 5.5) | Designed and generated Module 3: Dockerfile, Compose, nginx, backup and smoke test scripts, runbook, readiness and seeding. Ran the deployment tests in `REFLECTION.md`. | `q3_deploy/`, `.dockerignore`, `q1_api/app/`, `q1_api/tests/test_health.py`, `REFLECTION.md` |
| Claude Code (Claude Opus 5.5) | Wrote the GitHub Actions CI workflow (optional task). | `.github/workflows/ci.yml` |
| GitHub releases API (`gh api repos/actions/.../releases/latest`) | Current major versions of `actions/checkout` and `actions/setup-python` (v7). | `.github/workflows/ci.yml` |
| [Documentation, search engine, or open-source source] | [Information or code used] | [File paths, or `Not applicable`] |

Record AI interactions that influenced design or generated code in [AI_LOG.md](AI_LOG.md).
