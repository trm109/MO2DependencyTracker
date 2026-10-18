"""Translation helper: every user-facing string goes through Qt's translation system.

MO2 installs a ``QTranslator`` for ``translations/dependency_manager_<lang>.qm``
next to ``ModOrganizer.exe`` (the file is named after this plugin's folder)
whenever the UI language changes, so translated strings only need the right
``.qm`` file to be present. The English source strings are collected in
``translations/dependency_manager_en.ts`` by ``tools/update_translations.py``;
translators copy that file to ``dependency_manager_<lang>.ts``, fill it in and
compile it with Qt's ``lrelease`` (the release workflow does this for every
``.ts`` in the folder).

Strings use ``str.format`` placeholders such as ``{name}``; translations must
keep the placeholders unchanged.
"""

from __future__ import annotations

from PyQt6.QtCore import QCoreApplication

CONTEXT = "DependencyManager"


def tr(text: str, disambiguation: str | None = None) -> str:
    """Return the translation of ``text`` for the current MO2 language, or ``text`` itself."""
    return QCoreApplication.translate(CONTEXT, text, disambiguation)
