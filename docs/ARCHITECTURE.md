# What's For Dinner - Architecture Reference

## Overview

Household meal planning web application for two people. Single-container Docker deployment behind Traefik on a home network. No authentication required.

## Stack

- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2.0, SQLite
- **Frontend**: Alpine.js + Tailwind CSS v4 (no build step in dev; compiled at Docker build time)
- **AI**: Anthropic Claude (default), OpenAI, or any self-hosted OpenAI-compatible endpoint (e.g. LiteLLM), configurable via `AI_PROVIDER` env var
- **Container**: Single Docker image, docker-compose with Traefik labels

## High-Level Architecture

```
+---------------------------+
|       Browser (SPA)       |
|  Alpine.js + Tailwind CSS |
|  static/index.html        |
|  static/app.js            |
+------------+--------------+
             |
             | HTTP (JSON API)
             v
+---------------------------+
|     FastAPI Application   |
|       app/main.py         |
|                           |
|  Middleware:              |
|   - CORS (opt-in)        |
|   - Security headers     |
|   - Subnet restriction   |
|   - Access logging       |
|                           |
|  Routers:                |
|   /api/meals      (CRUD) |
|   /api/plans      (CRUD) |
|   /api/ai         (gen)  |
|   /api/settings   (CRUD) |
|   /api/inventory  (CRUD) |
|   /api/backup     (export)|
+------------+--------------+
             |
             v
+---------------------------+
|    SQLite Database        |
|   /app/data/dinner.db     |
|                           |
|  Tables:                  |
|   meals, weekly_plans,    |
|   plan_days, settings,    |
|   protein_inventory       |
+---------------------------+
             ^
             |
+-----------------------------------------------+
|  AI Provider (external/self-hosted)           |
|  Claude API / OpenAI API / OpenAI-compatible  |
|  Called from /api/ai                          |
+-----------------------------------------------+
```

## Database Schema

### meals
| Column             | Type    | Default      | Notes                                       |
|--------------------|---------|--------------|---------------------------------------------|
| id                 | INTEGER | PK, auto     |                                             |
| name               | TEXT    | required      |                                             |
| meal_type          | TEXT    | home_cooked   | home_cooked / eat_out / other / frozen      |
| notes              | TEXT    | ""            |                                             |
| recipe_url         | TEXT    | ""            |                                             |
| has_leftovers      | BOOL   | false         |                                             |
| easy_to_make       | BOOL   | false         |                                             |
| shared_ingredients | TEXT    | ""            |                                             |
| protein            | TEXT    | ""            | e.g. "Chicken", "Beef", "Tofu"              |
| cuisine            | TEXT    | ""            | e.g. "Italian", "Mexican"                   |
| frozen_quantity    | INTEGER | 0             | Inventory count for frozen meals            |
| protein_servings   | INTEGER | 1             | How many protein servings this meal needs   |
| active             | BOOL   | true          | Soft-delete flag                            |
| created_at         | DATETIME | UTC now     |                                             |

### weekly_plans
| Column       | Type    | Default | Notes                              |
|--------------|---------|---------|------------------------------------|
| id           | INTEGER | PK      |                                    |
| week_start   | DATE    | unique  | Must be a Sunday                   |
| status       | TEXT    | draft   | draft / active / complete          |
| ai_generated | BOOL   | false   |                                    |
| notes        | TEXT    | ""      |                                    |
| created_at   | DATETIME | UTC now |                                   |

### plan_days
| Column        | Type    | Default | Notes                            |
|---------------|---------|---------|----------------------------------|
| id            | INTEGER | PK      |                                  |
| plan_id       | INTEGER | FK      | -> weekly_plans.id               |
| day_of_week   | INTEGER | required | 0=Sun, 1=Mon, ..., 6=Sat       |
| day_type      | TEXT    | skip    | home_cooked / eat_out / skip (UI: "Other") |
| meal_id       | INTEGER | nullable | -> meals.id (for home_cooked)             |
| custom_name   | TEXT    | ""      | Restaurant name for eat_out; optional note for skip |
| notes         | TEXT    | ""      |                                  |
| carry_forward | BOOL   | false   | Copy to next week if unplanned   |

### protein_inventory
| Column        | Type    | Default    | Notes                              |
|---------------|---------|------------|------------------------------------|
| id            | INTEGER | PK         |                                    |
| protein_name  | TEXT    | unique     | Key like "Chicken", "Beef"         |
| display_name  | TEXT    | required   | Display label                      |
| emoji         | TEXT    | ""         | Emoji for UI display               |
| group         | TEXT    | "meat"     | "meat" or "veg" for color coding   |
| quantity      | FLOAT   | 0          | Current stock in standard servings |
| unit          | TEXT    | "servings" | Unit label                         |

### settings
| Column | Type | Notes                                    |
|--------|------|------------------------------------------|
| key    | TEXT | PK (gym_days, eat_out_days, ai_provider, ai_api_key, ai_base_url, ai_model_anthropic, ai_model_openai, ai_model_openai_compatible, custom_instructions) |
| value  | TEXT | JSON-encoded                             |

## API Endpoints

### Meals (`/api/meals`)
| Method | Path                              | Description                   |
|--------|-----------------------------------|-------------------------------|
| GET    | /                                 | List meals (active_only)      |
| POST   | /                                 | Create meal                   |
| GET    | /{meal_id}                        | Get meal by ID                |
| PUT    | /{meal_id}                        | Update meal (only the fields sent) |
| DELETE | /{meal_id}                        | Soft-delete meal              |
| PATCH  | /{meal_id}/frozen-quantity?delta=N | Adjust frozen inventory count |

### Plans (`/api/plans`)
| Method | Path                         | Description                    |
|--------|------------------------------|--------------------------------|
| GET    | /                            | List all plans (summary)       |
| GET    | /current                     | Get/create current week plan   |
| GET    | /today                       | Get tonight's dinner as natural-language string |
| GET    | /week/{week_start}           | Get/create plan for week       |
| POST   | /                            | Create plan                    |
| GET    | /{plan_id}                   | Get plan with days             |
| PUT    | /{plan_id}/days/{dow}        | Update a day in a plan; 404 if a home-cooked `meal_id` doesn't exist |
| PUT    | /{plan_id}/notes             | Update plan notes              |
| PUT    | /{plan_id}/status            | Update plan status             |
| DELETE | /{plan_id}                   | Delete plan (cascade days)     |
| GET    | /{plan_id}/shopping-list     | Generate shopping list         |

### AI (`/api/ai`)
| Method | Path      | Description                     |
|--------|-----------|---------------------------------|
| GET    | /status   | Check AI configuration status   |
| POST   | /generate | Generate meal plan suggestions  |

### Inventory (`/api/inventory`)
| Method | Path                                    | Description                |
|--------|-----------------------------------------|----------------------------|
| GET    | /proteins                               | List all protein entries   |
| POST   | /proteins                               | Add new protein            |
| PUT    | /proteins/{protein_name}                | Update protein entry       |
| PATCH  | /proteins/{protein_name}/adjust?delta=N | Adjust quantity by delta   |
| DELETE | /proteins/{protein_name}                | Remove protein entry       |

### Backup (`/api/backup`)
| Method | Path                 | Description                          |
|--------|----------------------|--------------------------------------|
| POST   | /                    | Create backup and download            |
| GET    | /list                | List available backup files           |
| GET    | /download/{filename} | Download a specific backup            |

### Settings (`/api/settings`)
| Method | Path | Description       |
|--------|------|-------------------|
| GET    | /    | Read all settings |
| PUT    | /    | Update settings   |

## Features

1. **Meal Library**: CRUD for meals with type (home_cooked, eat_out, other, frozen), protein, cuisine, tags (easy, leftovers), recipe URLs
2. **Frozen Meal Inventory**: Track frozen meal prep portions with +/- quantity controls in library and editor
3. **Protein Inventory**: Database-driven protein categories (seeded with 14 defaults) with stock tracking per protein type
4. **Weekly Planning**: 7-day grid (Sun-Sat), day editor with meal picker (includes frozen meals), carry-forward; days can be home-cooked, eat out, frozen, or Other (with optional free-text note displayed on the calendar)
5. **AI Suggestions**: Three modes:
   - "Mix it up" - favor less-used meals
   - "Play it safe" - favor favorites
   - "On hand" - only suggest meals with available protein/frozen stock
   - Prompt includes full meal library, last 8 weeks of plans, gym/eat-out nights, custom instructions, and the current week's plan-level and per-day notes (previous weeks' notes excluded)
   - Eat-out nights come from the plan's own day types (Settings only fills in for days with no row); an existing eat-out `custom_name` is shown to the AI and kept if the night stays eat-out. Once a plan is `ai_generated`, its day types are mostly the previous run's output, so eat-out nights fall back to Settings and names aren't kept (pin a day to keep it across regenerates). Gym nights always come from Settings. Eat-out wins over a gym night on the same day: it is dropped from the prompt's gym list and exempt from `_enforce_gym_nights`
   - Week and day notes appear as HOUSEHOLD NOTES next to the constraints and take priority over the selection style (not over gym nights or locked days). Lines starting with `AI - ` or `Auto-adjusted:` are app-generated and excluded; AI notes are collapsed to one line so the prefix covers all of it
   - `carry_forward=True` days (pinned in the day editor or carried in from last week) are locked: they are listed in the prompt as "ALREADY DECIDED", the AI is asked only for the remaining nights, any suggestion it returns for a locked day is discarded, and the response reports locked days unchanged. A plan created by `/api/ai/generate` itself gets carry-forward applied first, same as one created via `/api/plans`
   - `keep_filled` (request field, default `false`; the UI sends `true` unless the user turns off "Only fill empty days" in the regenerate dialog) also locks every day that already has a meal or a `custom_name`. If that leaves no open day, generate returns 409 without calling the AI. The dialog opens whenever the plan is AI-generated or any day is already set
   - Suggestions are validated before they're applied: entries that aren't objects, have no day in 0-6, or repeat a day are dropped, and wrongly typed fields are blanked. If none are usable, generate returns 502 and changes nothing
   - AI-generated day notes are prefixed with "AI - " and appended to existing notes rather than overwriting
   - Gym nights are a hard requirement (MUST/EXCLUDE wording in the prompt) backed by `_enforce_gym_nights`: any gym day that isn't `home_cooked` with an `easy_to_make` meal is force-swapped to a random `easy_to_make` meal with an "Auto-adjusted" note. `carry_forward=True` days are exempt. A day is left uncorrected (with a logged warning) if the library has no `easy_to_make` meal.
6. **Shopping List**: Read-only list comparing plan needs vs inventory (protein stock + frozen meal count)
7. **Month View**: Calendar overview, click to navigate to any week
8. **Settings**: Gym days, eat-out days, AI provider selector (anthropic/openai/openai_compatible/none; env var `AI_PROVIDER` takes precedence), AI API key (write-only — stored in DB, never returned by the API; env var `AI_API_KEY` takes precedence), AI base URL (used by the openai_compatible provider; env var `AI_BASE_URL` takes precedence), per-provider AI model override (one key per provider, blank means the built-in default; env vars `AI_MODEL_ANTHROPIC` / `AI_MODEL_OPENAI` / `AI_MODEL_OPENAI_COMPATIBLE` take precedence), custom AI instructions
9. **Demo Mode**: `DEMO_MODE=true` env var seeds ~20 sample meals (varied types, proteins, cuisines) and protein inventory quantities on first startup; skips if meals already exist

## Frontend Structure

- Single-page application with tab-based navigation and hash-based URL routing (`#week`, `#library`, `#inventory`, `#month`, `#settings`)
- Tabs: Week, Library, Stock (Inventory), Month, Settings
- Hash routing enables bookmarkable tabs, browser back/forward navigation, and tab persistence across page refresh
- Navigation: desktop sidebar (220px) with a "Tonight" widget; mobile bottom pill nav
- Day editor: bottom sheet on mobile, centered modal on desktop
- Modal for meal create/edit
- All state managed in one Alpine.js `app()` function
- All `activeTab` changes go through `switchTab()` to keep the URL hash in sync
- Protein categories loaded from API (not hardcoded)

## Key Design Patterns

- Soft deletes for meals (active=false)
- Carry-forward copies meals from previous week
- Settings stored as JSON key-value pairs
- Migrations via PRAGMA table_info checks (no Alembic)
- Real IP detection for Traefik (X-Real-IP, X-Forwarded-For)
- CORS is opt-in via `ALLOWED_ORIGINS`; unset means no CORS middleware (the UI is same-origin), so browser pages on other origins can't call the unauthenticated API
- Frozen meals use `meal_type=frozen` with `frozen_quantity` on the meal itself
- Frozen meals have no protein selection or protein servings (they're self-contained)
- Protein inventory is a separate global table shared across all meals
- Shopping list computed on-the-fly (not persisted)
- Protein seed data auto-populated on first startup if table is empty
- Demo mode (`DEMO_MODE=true`) seeds sample meals and protein quantities on startup if meals table is empty; follows same guard pattern as protein seeding
- `gym_days` and `eat_out_days` accept only 0-6 (0=Sun); other values return 422
- Non-negative quantities enforced by Pydantic `Field(ge=0)` validators in schemas (returns 422 on violation); delta endpoints (`adjust_frozen_quantity`, `adjust_protein`) additionally floor at 0 via `max(0, ...)`
- Shared helpers in `app/utils.py`: `get_or_404()` centralises the query-then-404 pattern used across routers; `sunday_of()` and `DAY_NAMES` eliminate duplication between `plans.py` and `ai.py`
- Automatic database backup before migrations (SQLite backup API); manual backup via `/api/backup`
- Weekly backup on startup (one per calendar week, skips if already exists)
- Backup files stored in `data/backups/`, pruned to last 5 per reason (pre_migration, weekly, manual are independent pools)
