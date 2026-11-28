"""Guards on the deployment files: no default passwords, secrets stay out of the image, state survives rebuilds."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_compose_requires_a_database_password_and_keeps_state_in_volumes():
    text = read("docker-compose.yml")
    assert ":-postgres" not in text and text.count("POSTGRES_PASSWORD:?") >= 2           # no baked-in default password
    assert "runtime:/app/.runtime" in text and "pgdata:/var/lib/postgresql/data" in text   # key file + database survive rebuilds
    assert '127.0.0.1:8000:8000' in text and "postgres:\n    image" in text and "ports" not in text.split("postgres:\n    image", 1)[1].split("redis:")[0]
    assert "worker:" in text and "scripts/run_worker.py" in text


def test_dockerfile_runs_unprivileged_with_a_healthcheck_and_no_secrets():
    text = read("Dockerfile")
    assert "USER fomo" in text and "HEALTHCHECK" in text and "COPY .env" not in text and "ENV GMGN_API_KEY" not in text


def test_dockerignore_keeps_secrets_and_databases_out_of_the_build_context():
    lines = {line.strip() for line in read(".dockerignore").splitlines()}
    assert {".env", "*.db", ".runtime/", "backups/", ".git/"} <= lines


def test_env_example_has_no_values_for_secrets_and_lists_the_new_settings():
    text = read(".env.example")
    for key in ("ANTHROPIC_API_KEY", "BOT_ENCRYPTION_KEY", "API_AUTH_KEYS", "TELEGRAM_BOT_TOKEN", "GMGN_API_KEY"):
        line = next(x for x in text.splitlines() if x.startswith(key + "="))
        assert line == key + "=", f"{key} must be empty in .env.example"
    for key in ("REGISTRATION_ENABLED", "AI_QUESTIONS_PER_DAY", "SIGNALS_ENABLED", "MAX_BOTS_PER_USER"):
        assert key + "=" in text
