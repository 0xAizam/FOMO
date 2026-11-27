import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "check_secrets", Path(__file__).resolve().parents[2] / "scripts" / "check_secrets.py"
)
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

FAKE_TELEGRAM = "1234567890:" + "A" * 35


def test_detects_telegram_token_and_private_key():
    assert check.scan_text("a.py", f'TOKEN = "{FAKE_TELEGRAM}"')
    assert check.scan_text("k.txt", "-----BEGIN RSA PRIVATE KEY-----")


def test_env_example_must_keep_secrets_empty():
    assert check.scan_text(".env.example", "GMGN_API_KEY=abcdef123456")
    assert check.scan_text(".env.example", "TELEGRAM_ALLOWED_USERS=someone")
    assert not check.scan_text(".env.example", "GMGN_API_KEY=")
    assert not check.scan_text(".env.example", "GMGN_API_KEY=<your key>")
    assert not check.scan_text(".env.example", "# GMGN_API_KEY=abc")
    assert not check.scan_text(".env.example", "DATABASE_URL=sqlite+aiosqlite:///./fomo.db")


def test_repository_is_clean():
    assert check.main() == 0
