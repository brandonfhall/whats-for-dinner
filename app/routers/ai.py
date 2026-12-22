import json
import logging
import os
import time
from datetime import date, timedelta

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from openai import OpenAI
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import DayType, Meal, PlanDay, PlanStatus, ProteinInventory, WeeklyPlan
from app.routers.plans import _apply_carry_forward, _build_plan_days
from app.routers.settings import get_all_settings
from app.schemas import AIDaySuggestion, AIGenerateRequest, AIGenerateResponse
from app.utils import DAY_NAMES, sunday_of

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ai", tags=["ai"])


def _resolve_key(settings: dict) -> str:
    """Return the API key: env var takes precedence, DB setting is the fallback."""
    return os.getenv("AI_API_KEY") or settings.get("ai_api_key", "")


def _resolve_base_url(settings: dict) -> str:
    """Return the base URL for the openai_compatible provider: env var takes precedence."""
    return os.getenv("AI_BASE_URL") or settings.get("ai_base_url", "")


# Built-in model per provider, and the env var that overrides it. Both are keyed by
# provider name so the DB setting key ("ai_model_<provider>") lines up with them.
DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-4-6",
    "openai": "gpt-4o",
    "openai_compatible": "gpt-4o",
}

MODEL_ENV_VARS = {
    "anthropic": "AI_MODEL_ANTHROPIC",
    "openai": "AI_MODEL_OPENAI",
    "openai_compatible": "AI_MODEL_OPENAI_COMPATIBLE",
}


def _resolve_model(settings: dict, provider: str) -> str:
    """Return the model for a provider: env var wins, then the DB setting, then the default.

    Empty strings fall through rather than short-circuiting — the DB row exists and holds
    "" once the user saves the settings form with the model field left blank.
    """
    return (
        os.getenv(MODEL_ENV_VARS.get(provider, ""), "")
        or settings.get(f"ai_model_{provider}", "")
        # unrecognised providers fall through to _call_anthropic in generate_plan,
        # so their default model has to match
        or DEFAULT_MODELS.get(provider, DEFAULT_MODELS["anthropic"])
    )


def _check_configured(provider: str, key: str, base_url: str = "") -> tuple[bool, str | None]:
    """Return (is_configured, reason_if_not).
    reason=None means intentionally disabled (provider='none'), not misconfigured.
    """
    if provider == "none":
        return False, None
    if not key:
        return False, "AI_API_KEY is not configured. Set it in Settings or your .env file."
    if provider == "openai_compatible" and not base_url:
        return False, "AI_BASE_URL is not configured. Set it in Settings or your .env file."
    return True, None


@router.get("/status")
def ai_status(db: Session = Depends(get_db)):
    settings = get_all_settings(db)
    provider = os.getenv("AI_PROVIDER", settings.get("ai_provider", "anthropic"))
    key = _resolve_key(settings)
    base_url = _resolve_base_url(settings)
    configured, reason = _check_configured(provider, key, base_url)
    return {"configured": configured, "provider": provider, "reason": reason}


def _get_meal_library(db: Session) -> list[dict]:
    meals = db.query(Meal).filter(Meal.active == True).all()  # noqa: E712
    count_rows = (
        db.query(PlanDay.meal_id, func.count(PlanDay.id).label("cnt"))
        .filter(PlanDay.meal_id.is_not(None))
        .group_by(PlanDay.meal_id)
        .all()
    )
    count_map = {row.meal_id: row.cnt for row in count_rows}
    return [
        {
            "id": m.id,
            "name": m.name,
            "type": m.meal_type.value,
            "notes": m.notes,
            "has_leftovers": m.has_leftovers,
            "easy_to_make": m.easy_to_make,
            "shared_ingredients": m.shared_ingredients,
            "protein": m.protein,
            "cuisine": m.cuisine,
            "usage_count": count_map.get(m.id, 0),
            "frozen_quantity": m.frozen_quantity,
            "protein_servings": m.protein_servings,
        }
        for m in meals
    ]


def _get_history(db: Session, before: date, weeks: int = 8) -> list[dict]:
    cutoff = before - timedelta(weeks=weeks)
    plans = (
        db.query(WeeklyPlan)
        .options(joinedload(WeeklyPlan.days).joinedload(PlanDay.meal))
        .filter(WeeklyPlan.week_start >= cutoff, WeeklyPlan.week_start < before)
        .order_by(WeeklyPlan.week_start.desc())
        .all()
    )
    history = []
    for plan in plans:
        week = {"week_start": plan.week_start.isoformat(), "days": []}
        for day in sorted(plan.days, key=lambda d: d.day_of_week):
            entry = {
                "day": DAY_NAMES[day.day_of_week],
                "type": day.day_type.value,
            }
            if day.meal:
                entry["meal"] = day.meal.name
            elif day.custom_name:
                entry["meal"] = day.custom_name
            week["days"].append(entry)
        history.append(week)
    return history


def _get_protein_inventory(db: Session) -> list[dict]:
    rows = db.query(ProteinInventory).all()
    return [
        {"protein_name": r.protein_name, "quantity": r.quantity, "unit": r.unit}
        for r in rows
    ]


# Prefixes of note lines the app writes itself (AI suggestions, gym-night corrections).
# They're stripped from the week context so a regenerate doesn't feed the model its own
# earlier output back as if the household had written it.
GENERATED_NOTE_PREFIXES = ("AI - ", "Auto-adjusted:")


def _household_notes(notes: str | None) -> str:
    """Return only the lines of a note the household wrote."""
    lines = (notes or "").splitlines()
    return "\n".join(
        line for line in lines
        if line.strip() and not line.strip().startswith(GENERATED_NOTE_PREFIXES)
    ).strip()


def _get_current_week_context(plan: WeeklyPlan) -> dict | None:
    """Return the plan's household-written week notes and per-day notes, if any exist."""
    context: dict = {}
    week_notes = _household_notes(plan.notes)
    if week_notes:
        context["week_notes"] = week_notes
    day_notes = []
    for day in sorted(plan.days, key=lambda d: d.day_of_week):
        notes = _household_notes(day.notes)
        if notes:
            day_notes.append({"day": DAY_NAMES[day.day_of_week], "notes": notes})
    if day_notes:
        context["day_notes"] = day_notes
    return context if context else None


def _get_eat_out_nights(plan: WeeklyPlan, settings_eat_out: list[int]) -> dict[int, str]:
    """Return this week's eat-out nights as {day_of_week: custom_name}.

    Before the AI has filled a plan, its day types are the household's (Settings defaults,
    carry-forward, hand edits), so they win and a night switched to or from eating out this
    week is respected; Settings only fills in for days the plan has no row for. Once a plan
    is AI-generated its day types are mostly the last run's output, so Settings is used
    instead — otherwise a regenerate would treat the AI's own eat-out picks as fixed.
    Pinned days are handled separately as locked days either way.
    """
    if plan.ai_generated:
        return {dow: "" for dow in settings_eat_out}
    days_by_dow = {d.day_of_week: d for d in plan.days}
    nights: dict[int, str] = {}
    for dow in range(7):
        day = days_by_dow.get(dow)
        if day is None:
            if dow in settings_eat_out:
                nights[dow] = ""
        elif day.day_type == DayType.eat_out:
            nights[dow] = (day.custom_name or "").strip()
    return nights


def _is_filled(day: PlanDay) -> bool:
    """A day counts as already planned if it has a meal or a name (restaurant or free text)."""
    return bool(
        (day.day_type == DayType.home_cooked and day.meal_id)
        or (day.custom_name and day.custom_name.strip())
    )


def _get_locked_days(db: Session, plan_id: int, keep_filled: bool = False) -> list[PlanDay]:
    """Return the days AI generation must leave untouched.

    carry_forward days are always locked: the flag is set both on days the user pinned in
    the day editor and on days copied in from the previous week. With keep_filled, every
    day that is already planned is locked too, so only the empty days get filled.
    """
    days = (
        db.query(PlanDay)
        .options(joinedload(PlanDay.meal))
        .filter(PlanDay.plan_id == plan_id)
        .order_by(PlanDay.day_of_week)
        .all()
    )
    return [d for d in days if d.carry_forward or (keep_filled and _is_filled(d))]


def _describe_locked_day(day: PlanDay) -> str:
    label = (day.meal.name if day.meal else day.custom_name) or ""
    desc = f"{DAY_NAMES[day.day_of_week]} (day_of_week={day.day_of_week}): {day.day_type.value}"
    return f"{desc} — {label}" if label else desc


def _constraint_nights(
    gym_days: list[int],
    eat_out_days: list[int],
    locked_dows: set[int],
    eat_out_names: dict[int, str],
) -> tuple[list[str], list[str]]:
    """Return the prompt's gym-night and eat-out-night descriptions.

    Locked nights are already decided, so they're left out of both lists to avoid giving
    the model two conflicting instructions for one night. Eating out wins over a gym night
    on the same day, matching how new plans are built from Settings.
    """
    gym_strs = [
        f"{DAY_NAMES[d]} (day_of_week={d})" for d in gym_days
        if d not in locked_dows and d not in eat_out_days
    ]
    eat_out_strs = []
    for d in eat_out_days:
        if d in locked_dows:
            continue
        name = eat_out_names.get(d, "")
        already = f", already set to '{name}' — use that as custom_name" if name else ""
        eat_out_strs.append(f"{DAY_NAMES[d]} (day_of_week={d}{already})")
    return gym_strs, eat_out_strs


def _notes_section(current_week_context: dict | None) -> str:
    if not current_week_context:
        return ""
    lines = []
    if "week_notes" in current_week_context:
        lines.append(f"Week notes: {current_week_context['week_notes']}")
    for dn in current_week_context.get("day_notes", []):
        lines.append(f"- {dn['day']}: {dn['notes']}")
    return (
        "\nHOUSEHOLD NOTES FOR THIS WEEK (written by the household — these take priority over the"
        " selection style below. Let them directly shape the affected nights: e.g. guests, a busy"
        " evening, or ingredients to use up should change what you pick. They do not override the"
        " gym-night requirement or ALREADY DECIDED nights.):\n" + "\n".join(lines) + "\n"
    )


def _build_prompt(
    week_start: date,
    library: list[dict],
    history: list[dict],
    gym_days: list[int],
    eat_out_days: list[int],
    mode: str = "mix",
    protein_inventory: list[dict] | None = None,
    custom_instructions: str = "",
    current_week_context: dict | None = None,
    locked_days: list[PlanDay] | None = None,
    eat_out_names: dict[int, str] | None = None,
) -> str:
    locked_days = locked_days or []
    locked_dows = {d.day_of_week for d in locked_days}
    gym_strs, eat_out_strs = _constraint_nights(gym_days, eat_out_days, locked_dows, eat_out_names or {})

    if mode == "on_hand":
        mode_instruction = (
            "SELECTION STYLE — On Hand Only: ONLY suggest meals where the required ingredients are currently available. "
            "For frozen meals (type='frozen'), only suggest them if frozen_quantity > 0. For home-cooked meals, only "
            "suggest them if the required protein is in stock — the PROTEIN INVENTORY below shows current stock, and "
            "each meal's protein_servings shows how many servings it needs. If there is not enough protein for a meal, "
            "do NOT suggest it. Meals with no protein set can always be suggested. If no meals are available for a night, "
            "set day_type to 'skip' with a note explaining nothing is in stock. Still apply gym-night and eat-out "
            "constraints as usual."
        )
    elif mode == "safe":
        mode_instruction = (
            "SELECTION STYLE — Play It Safe: treat meal selection like a weighted lottery that favours proven household "
            "favourites. Meals with usage_count ≥ 5 get 3× weight; meals with usage_count 0–1 get 0.5× weight. Still "
            "include 1–2 less-used meals for variety. Do NOT simply pick the top-N by count every time — use genuine "
            "weighted randomness so the week still feels fresh."
        )
    else:
        mode_instruction = (
            "SELECTION STYLE — Mix It Up: treat meal selection like a weighted lottery that favours meals not used "
            "recently or infrequently. Meals with usage_count 0–1 or absent from the last 4 weeks of history get 4× "
            "weight; meals used in the last 2 weeks get 0.3× weight. Still include 1–2 familiar favourites for "
            "comfort. Do NOT simply pick the lowest-count meals every time — use genuine weighted randomness so "
            "results vary each time you are asked."
        )

    instr_2 = (
        '2. For eat-out nights, set day_type to "eat_out" and provide a custom_name'
        ' like "Pizza place" or "Mexican" — leave meal_id null.'
    )
    instr_3 = (
        '3. Gym nights are a HARD REQUIREMENT, not a preference: day_type MUST be "home_cooked" and meal_id MUST'
        ' reference a meal where easy_to_make is true. EXCLUDE every meal where easy_to_make is false from'
        ' consideration for these nights entirely — do not select one even if it otherwise fits the selection'
        ' style better.'
    )
    open_count = 7 - len(locked_dows)
    if locked_days:
        locked_block = "\n".join(f"  - {_describe_locked_day(d)}" for d in locked_days)
        locked_section = (
            "- ALREADY DECIDED (the household chose these — do NOT change them, and do NOT include them"
            " in your response; still account for them when varying protein and cuisine):\n"
            f"{locked_block}"
        )
        instr_1 = (
            "1. Suggest a dinner for every night (Sunday through Saturday, days 0-6) that is NOT listed under"
            " ALREADY DECIDED."
        )
    else:
        locked_section = "- Already decided nights: none"
        instr_1 = "1. Suggest a dinner for all 7 nights (Sunday through Saturday, days 0-6)."

    notes_section = _notes_section(current_week_context)

    instr_9 = (
        "9. Do NOT repeat any existing day notes in your response — they are"
        " preserved automatically. Only add new information in the notes field."
    )
    prompt = f"""You are helping plan dinners for a household for the week of {week_start.strftime('%B %d, %Y')}.

MEAL LIBRARY (meals they know and like, with all-time usage_count):
{json.dumps(library, indent=2)}

RECENT HISTORY (last 8 weeks of dinners):
{json.dumps(history, indent=2)}

CONSTRAINTS FOR THIS WEEK:
- Gym nights (HARD REQUIREMENT — see instruction 3): {gym_strs if gym_strs else 'none'}
- Eat-out nights (set day_type to eat_out, no meal_id needed): {eat_out_strs if eat_out_strs else 'none'}
{locked_section}
{notes_section}
{mode_instruction}

INSTRUCTIONS:
{instr_1}
{instr_2}
{instr_3}
4. For all other nights, pick from the meal library applying the household notes first, then the selection style.
5. Try to vary the protein across the week — avoid scheduling the same protein on back-to-back nights when alternatives exist.
6. Try to vary the cuisine across the week — avoid back-to-back nights with the same cuisine when alternatives exist.
7. When two consecutive home-cooked nights share ingredients, note it in the notes field.
8. If a meal has has_leftovers=true, you may note that in the next day's notes.
{instr_9}

Respond with ONLY a valid JSON array (no markdown, no explanation) with exactly {open_count} objects in this format:
[
  {{
    "day_of_week": 0,
    "day_type": "home_cooked",
    "meal_id": 1,
    "meal_name": "Chicken Stir Fry",
    "custom_name": "",
    "notes": ""
  }},
  ...
]
"""
    if protein_inventory:
        prompt += f"\nPROTEIN INVENTORY (what's currently in stock):\n{json.dumps(protein_inventory, indent=2)}\n"

    if custom_instructions and custom_instructions.strip():
        prompt += f"\nADDITIONAL USER INSTRUCTIONS:\n{custom_instructions.strip()}\n"

    return prompt


def _call_anthropic(prompt: str, key: str, model: str) -> list[dict]:
    timeout = float(os.getenv("AI_TIMEOUT", "60"))
    client = anthropic.Anthropic(api_key=key, timeout=timeout)
    message = client.messages.create(
        model=model,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
        system="You are a helpful meal planner. Respond with valid JSON only — no markdown fences, no extra text.",
    )
    text_blocks = [block.text for block in message.content if getattr(block, "type", None) == "text"]
    if not text_blocks:
        raise ValueError("Anthropic response contained no text content")
    raw = text_blocks[0].strip()
    return json.loads(raw)


def _call_openai(prompt: str, key: str, model: str) -> list[dict]:
    timeout = float(os.getenv("AI_TIMEOUT", "60"))
    client = OpenAI(api_key=key, timeout=timeout)
    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "system",
                "content": "You are a helpful meal planner. Respond with valid JSON only — no markdown fences, no extra text.",
            },
            {"role": "user", "content": prompt},
        ],
        max_tokens=1024,
        response_format={"type": "json_object"},
    )
    # gpt-4o json_object mode wraps in an object, handle both cases
    raw = (response.choices[0].message.content or "").strip()
    if not raw:
        raise ValueError("OpenAI returned an empty response")
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return parsed
    # if wrapped in an object, look for the array
    for v in parsed.values():
        if isinstance(v, list):
            return v
    raise ValueError("Unexpected OpenAI response shape")


def _call_openai_compatible(prompt: str, key: str, base_url: str, model: str) -> list[dict]:
    """Call a self-hosted OpenAI-compatible endpoint (LiteLLM, Ollama, vLLM, etc.).

    response_format={"type": "json_object"} isn't guaranteed to be honoured by every
    model behind an OpenAI-compatible proxy, so the JSON-array-or-wrapped-object
    fallback below matters more here than for OpenAI itself. max_tokens defaults
    higher than the other providers because reasoning models (e.g. GLM, DeepSeek)
    spend an unpredictable chunk of the budget on hidden reasoning tokens before
    writing the visible answer — too low a cap returns empty content, not an error.
    AI_ALLOW_REASONING_OPENAI_COMPATIBLE drops the cap entirely (no max_tokens sent)
    for models/proxies where per-request reasoning effort can't be controlled another
    way — there's no upper bound at that point, so a slow or looping model runs until
    AI_TIMEOUT instead of failing fast.
    """
    timeout = float(os.getenv("AI_TIMEOUT", "60"))
    allow_reasoning = os.getenv("AI_ALLOW_REASONING_OPENAI_COMPATIBLE", "").lower() in ("true", "1", "yes")
    max_tokens = int(os.getenv("AI_MAX_TOKENS_OPENAI_COMPATIBLE", "4096"))
    client = OpenAI(api_key=key, base_url=base_url, timeout=timeout)
    kwargs = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "You are a helpful meal planner. Respond with valid JSON only — no markdown fences, no extra text.",
            },
            {"role": "user", "content": prompt},
        ],
    }
    if not allow_reasoning:
        kwargs["max_tokens"] = max_tokens
    response = client.chat.completions.create(**kwargs)
    raw = (response.choices[0].message.content or "").strip()
    if not raw:
        if allow_reasoning:
            raise ValueError("Model returned an empty response even with AI_ALLOW_REASONING_OPENAI_COMPATIBLE set.")
        raise ValueError(
            "Model returned an empty response. If it's a reasoning model, it likely spent "
            f"the full max_tokens ({max_tokens}) budget on hidden reasoning before writing "
            "an answer — try raising AI_MAX_TOKENS_OPENAI_COMPATIBLE, or set "
            "AI_ALLOW_REASONING_OPENAI_COMPATIBLE=true to remove the cap entirely."
        )
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return parsed
    for v in parsed.values():
        if isinstance(v, list):
            return v
    raise ValueError("Unexpected response shape")


def _call_provider(provider: str, prompt: str, key: str, base_url: str, model: str) -> list[dict]:
    if provider == "openai":
        return _call_openai(prompt, key, model)
    if provider == "openai_compatible":
        return _call_openai_compatible(prompt, key, base_url, model)
    return _call_anthropic(prompt, key, model)


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _clean_suggestions(raw: list) -> list[dict]:
    """Drop or neutralise malformed entries in the model's response.

    Providers only guarantee JSON, not this shape. Entries without a usable day are
    dropped, as is a second entry for the same day (it would create a duplicate row).
    """
    cleaned: list[dict] = []
    seen: set[int] = set()
    for item in raw:
        dow = _as_int(item.get("day_of_week")) if isinstance(item, dict) else None
        if dow is None or not 0 <= dow <= 6 or dow in seen:
            logger.warning("AI suggestion ignored — bad or repeated day | %.200r", item)
            continue
        seen.add(dow)
        entry = {**item, "day_of_week": dow, "meal_id": _as_int(item.get("meal_id"))}
        for key in ("meal_name", "custom_name", "notes"):
            if not isinstance(entry.get(key), str):
                entry[key] = ""
        cleaned.append(entry)
    return cleaned


def _apply_suggestions(
    plan_id: int,
    suggestions: list[dict],
    db: Session,
    meal_ids: set[int],
    locked_dows: set[int] = frozenset(),
    keep_eat_out_names: bool = False,
) -> list[AIDaySuggestion]:
    result = []
    for s in suggestions:
        dow = s["day_of_week"]
        if dow in locked_dows:
            logger.info("AI suggestion for carry-forward day ignored | day=%s", dow)
            continue
        day_type_raw = s.get("day_type", "skip")
        try:
            day_type = DayType(day_type_raw)
        except ValueError:
            day_type = DayType.skip

        meal_id = s.get("meal_id")
        if meal_id and meal_id not in meal_ids:
            logger.warning("AI hallucinated meal_id=%s (%s) — ignored", meal_id, s.get("meal_name", "?"))
            meal_id = None

        day = db.query(PlanDay).filter(
            PlanDay.plan_id == plan_id, PlanDay.day_of_week == dow
        ).first()
        if not day:
            day = PlanDay(plan_id=plan_id, day_of_week=dow)
            db.add(day)

        # Keep a restaurant name the household already chose if the night stays eat-out.
        kept_name = (
            day.custom_name
            if keep_eat_out_names and day.day_type == DayType.eat_out and day_type == DayType.eat_out
            else ""
        )
        day.day_type = day_type
        day.meal_id = meal_id if meal_id and day_type == DayType.home_cooked else None
        day.custom_name = kept_name or s.get("custom_name", "") or ""

        # One line, so every line of it carries the "AI - " prefix that marks it as generated.
        ai_notes = " ".join((s.get("notes", "") or "").split())
        if ai_notes:
            ai_notes = f"AI - {ai_notes}"
        existing_notes = day.notes.strip() if day.notes else ""
        if existing_notes and ai_notes:
            day.notes = f"{existing_notes}\n{ai_notes}"
        elif ai_notes:
            day.notes = ai_notes
        # else: keep existing notes unchanged (don't overwrite with empty)

        result.append(
            AIDaySuggestion(
                day_of_week=dow,
                day_type=day_type,
                meal_id=day.meal_id,
                meal_name=s.get("meal_name", "") or "",
                custom_name=day.custom_name,
                notes=day.notes or "",
            )
        )
    return result


def _enforce_gym_nights(
    plan_id: int,
    gym_days: list[int],
    db: Session,
    suggestions: list[AIDaySuggestion],
    eat_out_days: set[int] = frozenset(),
) -> None:
    """Backstop for gym-night compliance. The prompt tells the model this is a hard
    requirement, but nothing guarantees it listens — for any gym day that didn't land on
    an easy_to_make home-cooked meal, force-swap it to one and flag the correction in the
    day's notes so it's visible, not silent.

    Days with carry_forward=True are skipped: that flag is an explicit per-day choice the
    user made in the day editor, so it's treated as an intentional override rather than
    something this backstop should silently clobber. Gym days that were already eat-out
    nights before generation are skipped too, since eating out wins over a gym night.
    """
    gym_days = [d for d in gym_days if d not in eat_out_days]
    if not gym_days:
        return

    suggestions_by_day = {s.day_of_week: s for s in suggestions}
    days = (
        db.query(PlanDay)
        .options(joinedload(PlanDay.meal))
        .filter(PlanDay.plan_id == plan_id, PlanDay.day_of_week.in_(gym_days))
        .all()
    )
    for day in days:
        if day.carry_forward:
            continue

        compliant = (
            day.day_type == DayType.home_cooked
            and day.meal is not None
            and day.meal.easy_to_make
        )
        if compliant:
            continue

        fallback = (
            db.query(Meal)
            .filter(Meal.active == True, Meal.easy_to_make == True)  # noqa: E712
            .order_by(func.random())
            .first()
        )
        if not fallback:
            logger.warning(
                "Gym night non-compliant and no easy_to_make meal available to auto-correct | day=%s",
                day.day_of_week,
            )
            continue

        logger.warning(
            "Gym night non-compliant — auto-corrected | day=%s meal=%s (was day_type=%s meal_id=%s)",
            day.day_of_week, fallback.name,
            day.day_type.value if day.day_type else None, day.meal_id,
        )
        day.day_type = DayType.home_cooked
        day.meal_id = fallback.id
        note = "Auto-adjusted: gym night requires an easy-to-make meal"
        existing_notes = day.notes.strip() if day.notes else ""
        day.notes = f"{existing_notes}\n{note}" if existing_notes else note

        suggestion = suggestions_by_day.get(day.day_of_week)
        if suggestion:
            suggestion.day_type = DayType.home_cooked
            suggestion.meal_id = fallback.id
            suggestion.meal_name = fallback.name
            suggestion.notes = day.notes


def _resolve_plan(payload: AIGenerateRequest, week_start: date, settings: dict, db: Session) -> WeeklyPlan:
    """Return the plan to populate: use existing_plan_id if given, else find or create by week."""
    if payload.existing_plan_id:
        plan = db.query(WeeklyPlan).filter(WeeklyPlan.id == payload.existing_plan_id).first()
        if not plan:
            raise HTTPException(status_code=404, detail="Plan not found")
        return plan
    plan = db.query(WeeklyPlan).filter(WeeklyPlan.week_start == week_start).first()
    if plan:
        return plan
    # ai_generated is set once suggestions are applied; until then the new plan's day types
    # are household defaults, which _get_eat_out_nights relies on.
    plan = WeeklyPlan(week_start=week_start, status=PlanStatus.draft)
    db.add(plan)
    db.flush()
    days = _build_plan_days(plan.id, settings["gym_days"], settings["eat_out_days"])
    _apply_carry_forward(days, week_start, db)
    db.add_all(days)
    db.flush()
    return plan


@router.post("/generate", response_model=AIGenerateResponse)
def generate_plan(payload: AIGenerateRequest, db: Session = Depends(get_db)):
    settings = get_all_settings(db)
    provider = os.getenv("AI_PROVIDER", settings.get("ai_provider", "anthropic"))
    key = _resolve_key(settings)
    base_url = _resolve_base_url(settings)
    model = _resolve_model(settings, provider)

    library = _get_meal_library(db)
    if not library:
        raise HTTPException(
            status_code=400,
            detail="Add some meals to your library before generating a plan.",
        )

    configured, reason = _check_configured(provider, key, base_url)
    if not configured:
        if reason is None:
            raise HTTPException(status_code=503, detail="AI is disabled (AI_PROVIDER=none).")
        raise HTTPException(status_code=503, detail=reason)

    # Resolve the plan before prompting so carry-forward days can be locked. If the AI
    # call fails below, the request ends without a commit and a newly created plan is
    # rolled back.
    week_start = sunday_of(payload.week_start)
    plan = _resolve_plan(payload, week_start, settings, db)
    locked_days = _get_locked_days(db, plan.id, payload.keep_filled)
    if len({d.day_of_week for d in locked_days}) == 7:
        raise HTTPException(
            status_code=409,
            detail="Every day is already planned. Turn off \"Only fill empty days\" to replace them.",
        )

    history = _get_history(db, plan.week_start)
    protein_inv = _get_protein_inventory(db) if payload.mode == "on_hand" else None
    db.refresh(plan)  # load days (including any just created) for the reads below
    week_context = _get_current_week_context(plan)
    eat_out_nights = _get_eat_out_nights(plan, settings["eat_out_days"])
    previously_ai_generated = plan.ai_generated
    prompt = _build_prompt(
        plan.week_start, library, history, settings["gym_days"], sorted(eat_out_nights),
        mode=payload.mode,
        protein_inventory=protein_inv,
        custom_instructions=settings.get("custom_instructions", ""),
        current_week_context=week_context,
        locked_days=locked_days,
        eat_out_names=eat_out_nights,
    )

    logger.info(
        "AI generate | provider=%s model=%s mode=%s week=%s meals=%d locked_days=%d",
        provider, model, payload.mode, plan.week_start, len(library), len(locked_days),
    )
    t0 = time.perf_counter()
    try:
        raw_suggestions = _call_provider(provider, prompt, key, base_url, model)
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        logger.error("AI generate failed | provider=%s error=%s", provider, exc)
        raise HTTPException(status_code=500, detail=f"AI request failed: {exc}") from exc
    except Exception as exc:
        logger.error("AI generate failed | provider=%s error=%s", provider, exc)
        raise HTTPException(status_code=502, detail=f"AI provider error: {exc}") from exc
    logger.info("AI generate complete | %.1fs suggestions=%d", time.perf_counter() - t0, len(raw_suggestions))

    suggested = _clean_suggestions(raw_suggestions)
    if raw_suggestions and not suggested:
        raise HTTPException(status_code=502, detail="AI returned no usable suggestions. Try again.")

    plan.ai_generated = True
    valid_meal_ids = {m["id"] for m in library}
    locked_dows = {d.day_of_week for d in locked_days}
    suggestions = _apply_suggestions(
        plan.id, suggested, db, valid_meal_ids, locked_dows,
        keep_eat_out_names=not previously_ai_generated,
    )
    gym_days = [d for d in settings["gym_days"] if d not in locked_dows]
    _enforce_gym_nights(plan.id, gym_days, db, suggestions, set(eat_out_nights))
    db.commit()

    # Report the locked days unchanged so the response still describes the whole week.
    suggestions += [
        AIDaySuggestion(
            day_of_week=d.day_of_week,
            day_type=d.day_type,
            meal_id=d.meal_id,
            meal_name=d.meal.name if d.meal else "",
            custom_name=d.custom_name or "",
            notes=d.notes or "",
        )
        for d in locked_days
    ]
    suggestions.sort(key=lambda s: s.day_of_week)
    return AIGenerateResponse(suggestions=suggestions, plan_id=plan.id)
