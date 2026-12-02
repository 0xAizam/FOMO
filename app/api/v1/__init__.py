"""Versioned REST API (/api/v1). The older un-versioned routes keep working unchanged."""

from fastapi import APIRouter

from app.api.v1.accounts import public as auth_router
from app.api.v1.accounts import router as accounts_router
from app.api.v1.ai import router as ai_router
from app.api.v1.analysis import router as analysis_router
from app.api.v1.bots import router as bots_router
from app.api.v1.chains import router as chains_router
from app.api.v1.discovery import router as discovery_router
from app.api.v1.hype import router as hype_router
from app.api.v1.intelligence import router as intelligence_router
from app.api.v1.monitoring import router as monitoring_router
from app.api.v1.picks import router as picks_router
from app.api.v1.routes import router as core_router
from app.api.v1.signals import router as signals_router
from app.api.v1.traders import router as traders_router
from app.api.v1.wallet_behavior import router as wallet_behavior_router
from app.api.v1.wallets import router as wallets_router

router = APIRouter()
router.include_router(core_router)
router.include_router(traders_router)
router.include_router(wallet_behavior_router)  # before wallets: /wallets/ranking must not match /wallets/{address}
router.include_router(wallets_router)
router.include_router(intelligence_router)
router.include_router(signals_router)
router.include_router(discovery_router)
router.include_router(analysis_router)
router.include_router(picks_router)
router.include_router(hype_router)
router.include_router(chains_router)
router.include_router(monitoring_router)
router.include_router(bots_router)
router.include_router(ai_router)
router.include_router(auth_router)
router.include_router(accounts_router)

__all__ = ["router"]
