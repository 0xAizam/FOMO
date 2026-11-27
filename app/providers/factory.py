from app.config.settings import Settings
from app.providers.base import BaseProvider
from app.providers.crawl import CrawlProvider
from app.providers.fomo import FomoProvider
from app.providers.fomo_site import FomoSiteProvider
from app.providers.mock import MockProvider

CRAWL_NAMES = {"crawl", "fomo-crawl", "browser"}
API_NAMES = {"fomo", "fomoapi"}
# fomo-site reads profile pages with the user's own logged-in session; it is
# only offered as a DATA_PROVIDER for profile-focused runs, never the default.
SITE_NAMES = {"fomo-site"}


def create_provider(settings: Settings) -> BaseProvider:
    provider_name = settings.data_provider.lower()
    if provider_name == "mock":
        return MockProvider()
    if provider_name in CRAWL_NAMES:
        return CrawlProvider(
            settings.crawl_url,
            settings.crawl_leaderboard_window,
            settings.crawl_leaderboard_limit,
            settings.browser_executable_path,
            settings.browser_headless,
            settings.crawl_render_timeout_seconds,
            settings.crawl_cache_seconds,
            settings.crawl_alert_limit,
            settings.crawl_respect_robots,
        )
    if provider_name in API_NAMES:
        return FomoProvider(
            settings.fomo_api_base_url,
            settings.fomo_api_key,
            settings.request_timeout_seconds,
            settings.rate_limit_per_second,
        )
    if provider_name in SITE_NAMES:
        if not settings.fomo_site_enabled:
            raise ValueError(
                "DATA_PROVIDER=fomo-site requires FOMO_SITE_ENABLED=true in .env"
            )
        return FomoSiteProvider(
            base_url=settings.fomo_site_base_url,
            google_email=settings.fomo_site_google_email,
            google_password=settings.fomo_site_google_password,
            storage_dir=settings.fomo_site_storage_dir,
            headless=settings.fomo_site_headless,
            executable_path=settings.browser_executable_path,
            render_timeout_seconds=settings.fomo_site_render_timeout_seconds,
            request_delay_seconds=settings.fomo_site_request_delay_seconds,
            cache_seconds=settings.fomo_site_cache_seconds,
            max_pages=settings.fomo_site_max_pages,
        )
    raise ValueError(
        f"Unsupported DATA_PROVIDER: {settings.data_provider}. "
        f"Use crawl, mock, {'/'.join(sorted(API_NAMES))}, or fomo-site."
    )
