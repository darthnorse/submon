import logging


class _Without(logging.Filter):
    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text

    def filter(self, record: logging.LogRecord) -> bool:
        return self._text not in record.getMessage()


def hide_requests_with(text: str) -> None:
    """Urllib3 logs whole addresses, and some hold a secret."""
    for name in ("connectionpool", "util.retry"):
        logging.getLogger(f"urllib3.{name}").addFilter(_Without(text))
