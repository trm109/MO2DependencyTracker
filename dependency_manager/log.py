"""Logging into MO2's log file.

MO2 routes Qt messages into ``logs/mo_interface.log``, but PyQt6's ``qInfo`` /
``qWarning`` only accept ASCII text. Mod names are arbitrary Unicode, so every
message is made ASCII-safe (non-ASCII characters become ``\\uXXXX`` escapes)
before it is handed to Qt.
"""

from __future__ import annotations

from PyQt6.QtCore import qInfo, qWarning


def _ascii(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode("ascii")


def info(message: str) -> None:
    qInfo(_ascii(message))


def warning(message: str) -> None:
    qWarning(_ascii(message))
