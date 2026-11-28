"""Plans and usage limits.

``free`` accounts get the limits from the settings (``MAX_BOTS_PER_USER`` ...); ``premium`` accounts get
``PREMIUM_LIMIT_MULTIPLIER`` times as much. The local owner and administrators are never limited. Adding a plan means
adding a name to ``PLAN_NAMES`` and a multiplier - nothing else reads the plan name.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings, get_settings
from app.database.models import AlertRule, Bot, FavoriteToken, SavedFilter

PLAN_NAMES = ("free", "premium")
LIMIT_KEYS = ("bots", "rules_per_bot", "saved_filters", "favorites", "ai_questions_per_day")


def multiplier(plan: str, settings: Settings) -> int:
    return settings.premium_limit_multiplier if plan == "premium" else 1


def limits(plan: str, settings: Settings | None = None) -> dict[str, int]:
    settings = settings or get_settings()
    m = multiplier(plan, settings)
    return {"bots": settings.max_bots_per_user * m, "rules_per_bot": settings.max_rules_per_bot * m,
            "saved_filters": settings.max_saved_filters_per_user * m, "favorites": settings.max_favorites_per_user * m,
            "ai_questions_per_day": settings.ai_questions_per_day * m}


def limit_for(principal: Any, key: str, settings: Settings | None = None) -> int | None:
    """None = unlimited (owner / administrators)."""
    if principal.is_staff:
        return None
    return limits(getattr(principal, "plan", "free"), settings)[key]


async def usage(session: AsyncSession, user_id: int) -> dict[str, int]:
    async def count(model, *where):
        return await session.scalar(select(func.count()).select_from(model).where(*where)) or 0

    bot_ids = list((await session.scalars(select(Bot.id).where(Bot.owner_user_id == user_id))).all())
    most_rules = 0
    for bot_id in bot_ids:
        most_rules = max(most_rules, await count(AlertRule, AlertRule.bot_id == bot_id))
    from app.database.models import User
    from app.services.ai_assistant import questions_today

    user = await session.get(User, user_id)
    return {"bots": len(bot_ids), "rules_per_bot": most_rules,
            "ai_questions_per_day": await questions_today(session, user.username) if user else 0,
            "saved_filters": await count(SavedFilter, SavedFilter.owner_user_id == user_id),
            "favorites": await count(FavoriteToken, FavoriteToken.owner_user_id == user_id)}
