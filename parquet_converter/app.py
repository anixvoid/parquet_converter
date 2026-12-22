"""Shared application bootstrap used by both entry points."""

from __future__ import annotations

import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtWidgets import QApplication

from .main_window import MainWindow
from .theme import apply_theme


def _install_russian_translation(app: QApplication) -> None:
    """Localise standard Qt buttons and dialogs when Qt translations exist."""
    translator = QTranslator(app)
    translations_path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    names = ["qtbase_ru", f"qtbase_{QLocale.system().name()}", "qt_ru"]
    for name in names:
        if translator.load(name, translations_path):
            app.installTranslator(translator)
            app._qt_translator = translator  # type: ignore[attr-defined]
            return


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("CSV to Parquet Converter")
    app.setApplicationDisplayName("CSV → Parquet")
    app.setOrganizationName("ParquetTools")
    _install_russian_translation(app)
    apply_theme(app)
    window = MainWindow()
    window.show()
    return app.exec()
