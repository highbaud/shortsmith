"""Logging setup shared by every command-line entry point."""
from __future__ import annotations

import logging
from typing import TextIO

LOG_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"


def setup_logging(stream: TextIO | None = None) -> None:
    """Send INFO and higher log records to `stream` (stderr when omitted).

    Call it from a command's main() only: importing a module must not change
    the caller's logging setup.
    """
    logging.basicConfig(
        level=logging.INFO, format=LOG_FORMAT, datefmt=LOG_DATE_FORMAT, stream=stream
    )
