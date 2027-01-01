import logging
import os
import re
from pathlib import Path
from .config import LOG_PATH

# Matches BD mobile numbers in English or Bangla digits, with optional +88, spaces, or dashes
_BANGLA_DIGITS = "০১২৩৪৫৬৭৮৯"
_EN_PHONE_RE = re.compile(r"(?:\+?88)?[\s\-]*0[\s\-]*1[\s\-]*[3-9](?:[\s\-]*\d){8}")
_BN_PHONE_RE = re.compile(r"(?:\+?৮৮)?[\s\-]*০[\s\-]*১[\s\-]*[৩-৯](?:[\s\-]*[০-৯]){8}")
_GENERIC_LONG_DIGITS_RE = re.compile(r"\b(?:\d[\s\-]?){10,13}\b")


def scrub_pii(text: str) -> str:
    if not text:
        return text
    s = _EN_PHONE_RE.sub("[REDACTED_PHONE]", text)
    s = _BN_PHONE_RE.sub("[REDACTED_PHONE]", s)
    return s


class PIIScrubFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = scrub_pii(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(scrub_pii(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: (scrub_pii(v) if isinstance(v, str) else v) for k, v in record.args.items()}
        return True


def setup_logging() -> logging.Logger:
    Path(LOG_PATH).parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("golden_hour")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    pii_filter = PIIScrubFilter()

    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(pii_filter)
    logger.addHandler(fh)

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(pii_filter)
    logger.addHandler(sh)
    return logger


logger = setup_logging()
