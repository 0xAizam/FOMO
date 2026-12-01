"""Accounts: login, tokens, and the admin panel API (/api/v1/auth, /api/v1/admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import (
    ApiError,
    Page,
    Principal,
    ok,
    paged,
    pagination,
    require_access,
    require_staff,
)
from app.config.settings import get_settings
from app.database.migrate import head_revision
from app.database.models import (
    AlertRule,
    AuditLog,
    AuthToken,
    Bot,
    BotUser,
    Signal,
    User,
    Wallet,
)
from app.database.session import get_session
from app.services import accounts, plans
from app.services import wallet_intel as wi
from app.utils.ratelimit import RateLimiter

public = APIRouter(prefix="/api/v1/auth", tags=["auth"])
router = APIRouter(prefix="/api/v1", tags=["accounts"])


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200, repr=False)


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=200, repr=False)
    new: str = Field(min_length=1, max_length=200, repr=False)


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    days: int | None = Field(None, ge=1, le=3650)


class NewUser(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200, repr=False)
    role: str = "user"


LOGIN_LIMITER = RateLimiter(limit=30, window_seconds=600)      # per client address, on top of the per-account lockout
REGISTER_LIMITER = RateLimiter(limit=5, window_seconds=3600)


class RegisterIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200, repr=False)


class UserPatch(BaseModel):
    plan: str | None = None
    role: str | None = None
    disabled: bool | None = None
    password: str | None = Field(None, max_length=200, repr=False)


# ------------------------------------------------------------------ public: login

@public.post("/login", summary="Log in; returns a session token (shown once)")
async def login(body: LoginIn, request: Request, session: AsyncSession = Depends(get_session)):
    if not LOGIN_LIMITER.allow(_ip(request) or "?"):
        raise ApiError(429, "rate_limited", "Too many login attempts from this address; wait a few minutes.")
    try:
        token, user = await accounts.login(session, body.username, body.password)
    except accounts.LoginError as exc:
        await accounts.audit(session, body.username.strip().lower(), "login_failed", ip=_ip(request))
        raise ApiError(401, "unauthorized", str(exc)) from exc
    await accounts.audit(session, user.username, "login", ip=_ip(request))
    return ok({"token": token, "token_type": "Bearer", "expires_in_days": accounts.SESSION_DAYS, "user": accounts.user_dict(user)})


class TelegramIn(BaseModel):
    init_data: str = Field(min_length=10, max_length=4096, repr=False)


TELEGRAM_LIMITER = RateLimiter(limit=60, window_seconds=600)


@public.post("/telegram", summary="Sign in from the Telegram Mini App (signed initData + access list; plain user role, 1-day session)")
async def telegram_sign_in(body: TelegramIn, request: Request, session: AsyncSession = Depends(get_session)):
    from app.config.settings import get_settings as _settings
    from app.services import telegram_webapp as tw

    if not TELEGRAM_LIMITER.allow(_ip(request) or "?"):
        raise ApiError(429, "rate_limited", "Too many attempts; wait a few minutes.")
    try:
        token, tg_user = await tw.sign_in(session, _settings(), body.init_data)
    except tw.WebAppError as exc:
        await accounts.audit(session, "telegram", "telegram_login_failed", target=str(exc)[:80], ip=_ip(request))
        raise ApiError(401, "unauthorized", str(exc)) from exc
    await accounts.audit(session, f"tg{tg_user['id']}", "telegram_login", ip=_ip(request))
    return ok({"token": token, "token_type": "Bearer", "expires_in_days": tw.SESSION_DAYS, "telegram_user": {"id": tg_user["id"], "username": tg_user.get("username")}})


@public.post("/register", status_code=201, summary="Self-service sign-up (only when REGISTRATION_ENABLED=true)")
async def register(body: RegisterIn, request: Request, session: AsyncSession = Depends(get_session)):
    if not get_settings().registration_enabled:
        raise ApiError(403, "registration_disabled", "Sign-up is closed: ask an administrator to create your account.")
    if not REGISTER_LIMITER.allow(_ip(request) or "?"):
        raise ApiError(429, "rate_limited", "Too many sign-ups from this address; try again later.")
    try:
        user = await accounts.create_user(session, body.username, body.password, "user")     # always a normal, free account
    except accounts.AccountError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, user.username, "registered", ip=_ip(request))
    return ok(accounts.user_dict(user), note="You can log in now.")


# ------------------------------------------------------------------ own account

async def _me(session: AsyncSession, principal: Principal) -> User:
    user = await session.get(User, principal.user_id) if principal.user_id else None
    if user is None:
        raise ApiError(403, "forbidden", "This needs a logged-in account (the local owner has none).")
    return user


@router.get("/auth/me", summary="Who am I")
async def me(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    if principal.user_id is None:
        return ok({"role": principal.role, "via": principal.via, "account": None})
    return ok({"role": principal.role, "via": principal.via, "account": accounts.user_dict(await _me(session, principal))})


@router.post("/auth/logout", summary="Revoke the token used for this request")
async def logout(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    await accounts.revoke_token(session, user, principal.token_id or -1)
    return ok({"logged_out": True})


@router.post("/auth/password", summary="Change my password (all my sessions end)")
async def change_password(body: PasswordIn, request: Request, principal: Principal = Depends(require_access),
                          session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    if not accounts.verify_password(body.current, user.password_hash):
        raise ApiError(401, "unauthorized", "The current password is wrong.")
    try:
        await accounts.set_password(session, user, body.new)
    except accounts.AccountError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, user.username, "password_changed", ip=_ip(request))
    return ok({"changed": True})


@router.get("/auth/usage", summary="My plan, limits and current usage")
async def my_usage(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    limits = plans.limits(user.plan, get_settings())
    used = await plans.usage(session, user.id)
    unlimited = user.role == "admin"
    return ok({"plan": user.plan, "unlimited": unlimited,
               "items": {k: {"used": used[k], "limit": None if unlimited else limits[k]} for k in plans.LIMIT_KEYS}})


@router.get("/auth/tokens", summary="My API keys and sessions (secrets are never shown again)")
async def list_tokens(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    rows = (await session.scalars(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.revoked.is_(False))
                                  .order_by(AuthToken.id.desc()))).all()
    return ok(wi._json_safe([accounts.token_dict(r) for r in rows]))


@router.post("/auth/tokens", status_code=201, summary="Create an API key (shown once)")
async def create_token(body: TokenIn, request: Request, principal: Principal = Depends(require_access),
                       session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    try:
        secret = await accounts.create_api_token(session, user, body.name, body.days)
    except accounts.AccountError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, user.username, "api_key_created", target=body.name, ip=_ip(request))
    return ok({"token": secret, "name": body.name}, note="Store it now: only a hash is kept, it cannot be shown again.")


@router.delete("/auth/tokens/{token_id}", summary="Revoke one of my tokens")
async def delete_token(token_id: int, principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    user = await _me(session, principal)
    if not await accounts.revoke_token(session, user, token_id):
        raise ApiError(404, "not_found", "unknown token")
    return ok({"revoked": token_id})


# ------------------------------------------------------------------ admin panel

@router.get("/admin/users", summary="All accounts")
async def admin_users(_: Principal = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(User).order_by(User.id))).all()
    return ok(wi._json_safe([accounts.user_dict(u) for u in rows]))


@router.post("/admin/users", status_code=201, summary="Create an account")
async def admin_create_user(body: NewUser, request: Request, principal: Principal = Depends(require_staff),
                            session: AsyncSession = Depends(get_session)):
    try:
        user = await accounts.create_user(session, body.username, body.password, body.role)
    except accounts.AccountError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, principal.label, "user_created", target=user.username, ip=_ip(request),
                         detail=f"role={user.role}")
    return ok(wi._json_safe(accounts.user_dict(user)))


async def _target(session: AsyncSession, user_id: int) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise ApiError(404, "not_found", "unknown user")
    return user


@router.patch("/admin/users/{user_id}", summary="Change role, disable / enable, reset password")
async def admin_patch_user(user_id: int, body: UserPatch, request: Request, principal: Principal = Depends(require_staff),
                           session: AsyncSession = Depends(get_session)):
    user = await _target(session, user_id)
    if user.id == principal.user_id and (body.disabled or (body.role and body.role != user.role)):
        raise ApiError(422, "validation_error", "You cannot disable or demote your own account.")
    changes = []
    try:
        if body.plan is not None:
            if body.plan not in plans.PLAN_NAMES:
                raise accounts.AccountError("plan must be one of: " + ", ".join(plans.PLAN_NAMES))
            user.plan = body.plan
            changes.append(f"plan={body.plan}")
        if body.role is not None:
            if body.role not in accounts.ROLES:
                raise accounts.AccountError("role must be user or admin")
            user.role = body.role
            changes.append(f"role={body.role}")
        if body.disabled is not None:
            user.disabled = body.disabled
            changes.append(f"disabled={body.disabled}")
            if body.disabled:
                from sqlalchemy import delete as sql_delete
                await session.execute(sql_delete(AuthToken).where(AuthToken.user_id == user.id))
        if body.password is not None:
            await accounts.set_password(session, user, body.password)
            changes.append("password_reset")
        await session.commit()
    except accounts.AccountError as exc:
        await session.rollback()
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, principal.label, "user_changed", target=user.username, ip=_ip(request), detail=", ".join(changes))
    return ok(wi._json_safe(accounts.user_dict(user)))


@router.delete("/admin/users/{user_id}", summary="Delete an account (it must own no bots)")
async def admin_delete_user(user_id: int, request: Request, principal: Principal = Depends(require_staff),
                            session: AsyncSession = Depends(get_session)):
    user = await _target(session, user_id)
    if user.id == principal.user_id:
        raise ApiError(422, "validation_error", "You cannot delete your own account.")
    try:
        await accounts.delete_user(session, user)
    except accounts.AccountError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    await accounts.audit(session, principal.label, "user_deleted", target=user.username, ip=_ip(request))
    return ok({"deleted": user_id})


async def _schema(session: AsyncSession) -> dict:
    """Revision of the database this request is actually using vs the code's head."""
    from sqlalchemy import text

    head = head_revision()
    try:
        current = (await session.execute(text("select version_num from alembic_version"))).scalar()
    except Exception:
        current = None
    return {"current": current, "head": head, "up_to_date": current == head}


@router.get("/admin/stats", summary="Counts for the admin panel")
async def admin_stats(_: Principal = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    async def count(model, *where):
        return await session.scalar(select(func.count()).select_from(model).where(*where)) or 0

    return ok({
        "users": await count(User), "admins": await count(User, User.role == "admin"), "disabled_users": await count(User, User.disabled.is_(True)),
        "bots": await count(Bot), "bots_enabled": await count(Bot, Bot.enabled.is_(True)), "bot_users": await count(BotUser),
        "alert_rules": await count(AlertRule), "wallets": await count(Wallet), "signals": await count(Signal),
        "schema": await _schema(session),
    })


@router.get("/admin/audit", summary="Audit log (who did what; no secrets)")
async def admin_audit(
    actor: str | None = Query(None, max_length=40), action: str | None = Query(None, max_length=40),
    page: Page = Depends(pagination), _: Principal = Depends(require_staff), session: AsyncSession = Depends(get_session),
):
    query = select(AuditLog)
    if actor:
        query = query.where(AuditLog.actor == actor)
    if action:
        query = query.where(AuditLog.action == action)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.scalars(query.order_by(AuditLog.id.desc()).offset(page.offset).limit(page.limit))).all()
    items = [{"at": r.at, "actor": r.actor, "action": r.action, "target": r.target, "ip": r.ip, "detail": r.detail} for r in rows]
    return paged(wi._json_safe(items), page, total=total)
