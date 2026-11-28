import logging
import re

# A Telegram bot token (123456789:AA...) must never reach a log file, even inside an exception message
# (HTTP client errors can contain the request URL, and Telegram puts the token in the URL path).
_TOKEN = re.compile(r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{30,60}(?![A-Za-z0-9_-])")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_OURS = re.compile(r"\b(?:sess|fomo)_[A-Za-z0-9_-]{20,}\b")  # session / API tokens issued by this app


def redact(text: str) -> str:
    text = _TOKEN.sub("[bot-token]", text)
    text = _BEARER.sub(r"\1[redacted]", text)
    return _OURS.sub("[app-token]", text)


class RedactSecrets(logging.Filter):
    """Masks secrets in the message and in its arguments of every record that passes through a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def install_redaction() -> int:
    """Put the redaction filter on every handler that exists now (root, uvicorn, aiogram ...). Safe to call repeatedly."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "aiogram", "httpx")
    count = 0
    for name in names:
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, RedactSecrets) for f in handler.filters):
                handler.addFilter(RedactSecrets())
                count += 1
    return count


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    install_redaction()
