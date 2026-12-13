# AI Coding Assistant Guide

Project-level instructions for AI coding assistants working on this codebase.

## Project Summary

Household meal planning webapp. Python/FastAPI backend, Alpine.js frontend, SQLite database, Docker deployment. See `docs/ARCHITECTURE.md` for full architecture reference.

## Development Environment

- **Python**: 3.12 (use `.venv/bin/python` for all commands)
- **Virtual environment**: `.venv/` in project root
- **Run tests**: `.venv/bin/python -m pytest tests/ -v`
- **Run server locally**: `.venv/bin/python -m uvicorn app.main:app --reload`
- **Install deps**: `.venv/bin/pip install -r requirements.txt`
- **Test deps**: `.venv/bin/pip install -r requirements-test.txt`

## Local Docker Testing

```bash
# Copy .env.example and fill in your API key (AI_API_KEY)
cp .env.example .env

# Build and run with the local compose file
docker compose -f docker-compose.local.yml up --build

# App available at http://localhost:8000
# Data persisted in the dinner-data Docker volume
```

## Code Style & Conventions

### Backend (Python)
- FastAPI with synchronous endpoints (no async DB queries)
- SQLAlchemy 2.0 ORM with `Mapped[]` type annotations
- Pydantic v2 schemas with `model_config = {"from_attributes": True}`
- Routers in `app/routers/` with prefix `/api/<resource>`
- Shared helpers in `app/utils.py`: `get_or_404(db, Model, detail, **filters)` for query-then-404, `sunday_of(d)` for week-start calculation, `DAY_NAMES` list
- Logging via `logging.getLogger(__name__)` — logger name pattern: `dinner.app`, `dinner.access`
- No Alembic — migrations are manual column additions in `app/database.py:_run_migrations()` using `PRAGMA table_info` checks
- Enums as `(str, enum.Enum)` subclasses stored as text in SQLite
- Soft deletes for meals (set `active=False`, never truly delete)

### Frontend (JavaScript)
- Alpine.js — single `app()` function in `static/app.js`
- Tailwind CSS v4 — compiled at Docker build time, CDN-free
- No build step in development (Tailwind CSS must be rebuilt in Docker)
- Tab-based SPA navigation (no URL routing)
- All API calls through the `api(method, path, body)` helper

### Mobile Layout Rules
The app targets mobile-first with `sm:` (640px) and `lg:` (1024px) breakpoints. These rules prevent overflow on 375px phones:
- **Nav tab short labels**: must be a single emoji or ≤5 characters — `Settings` overflows, `⚙️` does not
- **Nav logo**: use `sm:hidden` / `hidden sm:inline` spans to collapse the title text on mobile
- **Multi-button rows with 4 options**: use `grid grid-cols-2 sm:grid-cols-4` — a plain `flex` row leaves each button too narrow for labels like "Home cooked"
- **Multi-column content rows** (e.g. item name + quantities): use `flex-col sm:flex-row` to stack on mobile
- **Filter/chip groups**: always add `flex-wrap` so pills wrap rather than overflow
- `test_frontend_assets.py` contains regression tests for all of the above — run them after any nav or layout change

### Naming Conventions
- Python: snake_case for functions, variables, file names
- JavaScript: camelCase for methods and variables
- API paths: `/api/<resource>` with kebab-case for multi-word paths (e.g., `/frozen-quantity`)
- Database columns: snake_case

## Testing

- Coverage is enforced automatically by `pyproject.toml` (`--cov-fail-under=90`)
- Use the `client` fixture for API testing (FastAPI TestClient)
- Use the `meals` fixture for tests that need pre-seeded meal data
- Use `create_meal_factory` / `create_protein_factory` fixtures to create records via the API without inline boilerplate
- Use `ai_env` fixture (context manager) to enable AI in a test: `with ai_env: ...`
- AI tests mock `_call_anthropic` / `_call_openai` — never make real API calls
- `MEAL_DEFAULTS` dict provides default field values for creating test meals
- Every test gets a fresh in-memory SQLite database — no test isolation concerns

### What to Test
- All new API endpoints (happy path + error cases: 404, 409, 422)
- Schema validation (default values, optional fields)
- Business logic (quantity floors at 0, soft deletes, carry-forward)
- AI prompt content for new modes
- Frontend layout changes: add/update assertions in `test_frontend_assets.py` for any new nav labels, multi-button rows, or content rows (see Mobile Layout Rules above)

## Project Constraints

- **No authentication** — internal network only, optional subnet restriction via `ALLOWED_SUBNETS`
- **Dinners only** — the app plans dinner meals, not breakfast/lunch
- **Two people** — household of two, no multi-user features needed
- **SQLite only** — no plans to move to PostgreSQL
- **No build step in dev** — Tailwind is compiled at Docker build time only
- **No internet required** — all JS/CSS vendored into the Docker image; runs entirely on the local network with no external CDN or API calls at runtime (AI is optional)
- **AI is optional** — app works fully without any AI provider configured

## CI/CD Pipelines

| Workflow | Trigger | What it does |
|----------|---------|--------------|
| `test.yml` | push/PR to `main` or `develop` | Runs pytest + Docker build/asset checks |
| `docker-publish.yml` | push to `main` or `develop`, version tags, monthly schedule | Builds multi-arch image and pushes to Docker Hub |
| `sync-develop.yml` | push to `main` | Auto-merges `main` into `develop`; resolves conflicts by favouring `main` |

CodeQL runs as GitHub's default setup (no workflow file) on push/PR to the default branch and weekly; the `Default_protections` ruleset blocks a merge on error-level or high-severity alerts.

Third-party actions (`docker/*`, `peter-evans/*`) are pinned to a full commit SHA with the release in a comment (`uses: owner/action@<sha> # vX.Y.Z`): `docker-publish.yml` holds the Docker Hub token, and a SHA can't be moved upstream the way a tag can. Dependabot's `docker-actions` group rewrites the SHA and the comment together on each release; GitHub's own `actions/*` stay on major tags. Pin any new third-party action the same way. Workflow values reach `run:` scripts through `env:`, never `${{ }}` inside the script, and every job declares only the token permissions it uses.

## Claude Code Hooks

`.claude/settings.json` is committed and configures two hooks (personal overrides
belong in the gitignored `.claude/settings.local.json`):

| Event | Trigger | What it does |
|-------|---------|--------------|
| `PreToolUse` | a Bash or PowerShell command that actually invokes `git commit` | Denies the commit when the current branch is `main` or `develop` |
| `PostToolUse` | `Edit`/`Write` on a `.py` file under `app/` or `tests/` | Runs flake8 (same gate as CI) and, for `app/models.py`, reminds about the manual migration in `_run_migrations()` |

The logic lives in `.claude/hooks/pre_bash.py` and `.claude/hooks/post_edit.py`.
Both hook commands probe for `.venv/Scripts/python.exe` then `.venv/bin/python`,
so they work on Windows and POSIX. Review or disable them with `/hooks`.

The commit guard matches `git commit` only at a command boundary — start of
input, a newline, a separator (`;` `&` `|` `(` `{`), or a keyword that
introduces a command — so quoted prose such as a PR body or
`grep -r "git commit"` is not mistaken for a commit, while the compound
`git add -A && git commit` form still is. A backtick is deliberately not a
boundary: a markdown code span is far more common than legacy backtick
command substitution. A cheap substring test runs first, so commands with no
`git commit` text anywhere never start a Python process.

## Adding New Features

1. **Database changes**: Add columns to `app/models.py`, add migration in `app/database.py:_run_migrations()`, new tables auto-created by `create_all()`
2. **Schemas**: Add Pydantic models in `app/schemas.py`
3. **API**: Add endpoint in existing router or create new router in `app/routers/`, register in `app/main.py`
4. **Frontend**: Add data properties and methods to `app()` in `static/app.js`, add UI in `static/index.html`
5. **Tests**: Add tests following existing patterns, run full suite to verify no regressions
6. **Tailwind classes**: If using new Tailwind classes not already in the HTML, they may need to be added to the safelist in `static/css/input.css`
7. **Documentation**: Update `docs/ARCHITECTURE.md` (schema, endpoints, features — this is the deep technical reference). `README.md` and `DOCKERHUB.md` are user-facing high-level overviews; do not add per-feature implementation detail or UI call-outs to those files. `ARCHITECTURE.md` is a list of facts and decisions, not a collection of scar tissue about every issue we've had — state current behavior tersely; don't narrate the bug or incident that motivated it (that belongs in the commit message / PR description)
8. **Commit messages**: Use clear, descriptive commit messages that explain the "why" behind changes, not just the "what" (e.g., "Add frozen quantity field to meals for better inventory tracking" instead of "Add frozen_quantity column")
9. **Code style**: Follow existing code style and conventions for consistency, even if they differ from your personal preferences
10. **Branching**: all work happens on feature branches cut from `develop`. Open PRs into `develop`, not `main`. `main` is production — only merge `develop` → `main` when releasing. Never commit directly to `main` or `develop`. Use descriptive branch names (e.g., `feature/add-ai-prompt-templates`, `bugfix/fix-meal-update-quantity-floor`)
