"""Token hype (/api/v1/hype): promotion, searches and followed X posts, readable without an X API key."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, ok
from app.database.models import HypePost
from app.database.session import get_session
from app.services import hype as hype_service
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["hype"])
CHAIN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"


class PostIn(BaseModel):
    url: str = Field(min_length=10, max_length=300)
    chain: str = Field(pattern=CHAIN)
    token_address: str = Field(min_length=20, max_length=80)


@router.get("/hype", summary="Tokens ranked by hype (paid promotion, GMGN searches, followed X posts) with what each source says")
async def hype_ranking(limit: int = Query(50, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    data = await hype_service.ranking(session, limit=limit)
    return ok(wi._json_safe(data), source="DexScreener boosts and profiles, GMGN hot searches, followed X posts")


@router.post("/hype/posts", status_code=201, summary="Follow an X post about a token (its engagement is sampled every 10 minutes)")
async def follow_post(body: PostIn, session: AsyncSession = Depends(get_session)):
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            post = await hype_service.add_post(session, client, body.url, body.chain, body.token_address)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    return ok({"id": post.id, "tweet_id": post.tweet_id, "author": post.author, "likes": post.likes, "replies": post.replies})


@router.delete("/hype/posts/{post_id}", summary="Stop following a post")
async def unfollow_post(post_id: int, session: AsyncSession = Depends(get_session)):
    post = await session.get(HypePost, post_id)
    if post is None:
        raise ApiError(404, "not_found", "No such followed post.")
    await session.delete(post)
    await session.commit()
    return ok({"removed": True})


@router.get("/hype/posts", summary="The X posts being followed")
async def list_posts(session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(HypePost).order_by(HypePost.added_at.desc()))).all()
    return ok(wi._json_safe([{"id": p.id, "chain": p.chain, "token_address": p.token_address, "tweet_id": p.tweet_id, "author": p.author, "text": p.text, "likes": p.likes,
                              "replies": p.replies, "status": p.status, "added_at": p.added_at, "last_checked_at": p.last_checked_at} for p in rows]))
