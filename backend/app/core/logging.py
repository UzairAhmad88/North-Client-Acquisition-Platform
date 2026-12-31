import logging
import re

# Secrets that must never reach log sinks even when an upstream exception message contains them.
_PATTERNS = (
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:/\s@]+:)[^@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"(?i)((?:password|passwd|secret|api[_-]?key|token|otp|x-north-preview|north_proxy_key|north_totp_secret)\s*[=:]\s*)[^\s,;&'\"]{4,}"), r"\1***"),
)


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFormatter(logging.Formatter):
    """Formats normally (including tracebacks), then masks credentials in the final text."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    fmt = RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    for handler in logging.getLogger().handlers:
        handler.setFormatter(fmt)
