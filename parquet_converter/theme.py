"""A small, self-contained visual theme for the application."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

APP_STYLESHEET = r"""
* {
    font-family: "Segoe UI", "Inter", "Noto Sans", sans-serif;
    font-size: 13px;
    color: #1f2937;
}
QMainWindow, QDialog {
    background: #f3f6fb;
}
QMenuBar {
    background: #f3f6fb;
    border: none;
    padding: 1px 8px 0px 8px;
    color: #475569;
}
QMenuBar::item {
    background: transparent;
    padding: 4px 9px;
    border-radius: 5px;
}
QMenuBar::item:selected {
    background: #e3edff;
    color: #1d4ed8;
}
QMenuBar::item:pressed {
    background: #d7e5ff;
}
QWidget#Root {
    background: #f3f6fb;
}
QFrame#Card {
    background: #ffffff;
    border: 1px solid #e2e8f1;
    border-radius: 12px;
}
QFrame#Divider {
    background: #e9eef6;
    max-height: 1px;
    min-height: 1px;
    border: none;
}
QLabel#Logo {
    background: #2563eb;
    color: white;
    border-radius: 12px;
    font-size: 22px;
    font-weight: 700;
}
QLabel#AppTitle {
    font-size: 22px;
    font-weight: 700;
    color: #111827;
}
QLabel#AppSubtitle {
    font-size: 12px;
    color: #6b7280;
}
QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 600;
    color: #111827;
}
QLabel#SectionNumber {
    background: #eef4ff;
    color: #1d4ed8;
    border-radius: 9px;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 7px;
}
QLabel#Muted {
    font-size: 11px;
    color: #6b7280;
}
QLabel#Badge {
    background: #eef4ff;
    color: #1d4ed8;
    border: 1px solid #dbe7ff;
    border-radius: 11px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#WarningLabel {
    background: #fffbeb;
    border: 1px solid #fde68a;
    border-radius: 7px;
    color: #92400e;
    padding: 6px 8px;
    font-size: 11px;
}
QLabel#ErrorLabel {
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 7px;
    color: #b91c1c;
    padding: 6px 8px;
    font-size: 11px;
}
QLabel#EmptyHint {
    color: #94a3b8;
    font-size: 12px;
    padding: 14px;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #d5deea;
    border-radius: 7px;
    padding: 6px 12px;
    min-height: 20px;
    font-weight: 500;
}
QPushButton:hover {
    background: #f7faff;
    border-color: #b8c7da;
}
QPushButton:pressed {
    background: #edf3fb;
}
QPushButton:disabled {
    color: #a8b2c1;
    background: #f8fafc;
    border-color: #e8edf5;
}
QPushButton[primary="true"] {
    background: #2563eb;
    border-color: #2563eb;
    color: #ffffff;
    font-weight: 600;
}
QPushButton[accent="true"] {
    background: #f3f7ff;
    border-color: #c7d9fa;
    color: #1d4ed8;
    font-weight: 600;
}
QPushButton[accent="true"]:hover {
    background: #e7f0ff;
    border-color: #9ebdf5;
}
QPushButton[primary="true"]:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}
QPushButton[primary="true"]:pressed {
    background: #1e40af;
}
QPushButton[primary="true"]:disabled {
    background: #9db9f2;
    border-color: #9db9f2;
    color: #eff6ff;
}
QPushButton[success="true"] {
    background: #0f9f6e;
    border-color: #0f9f6e;
    color: #ffffff;
    font-weight: 600;
}
QPushButton[success="true"]:hover {
    background: #0b8a5f;
    border-color: #0b8a5f;
}
QPushButton[danger="true"] {
    color: #b91c1c;
    border-color: #f1c6c6;
    background: #fffafa;
}
QPushButton[danger="true"]:hover {
    background: #fef2f2;
    border-color: #e8a8a8;
}
QPushButton[flat="true"] {
    background: transparent;
    border-color: transparent;
    color: #4b5563;
    padding: 4px 7px;
}
QPushButton[flat="true"]:hover {
    background: #eef4ff;
    color: #1d4ed8;
}
QToolButton {
    background: #2563eb;
    border: 1px solid #2563eb;
    border-radius: 7px;
    color: #ffffff;
    padding: 6px 12px;
    min-height: 20px;
    font-weight: 600;
}
QToolButton:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}
QToolButton:disabled {
    background: #9db9f2;
    border-color: #9db9f2;
    color: #eff6ff;
}
QToolButton::menu-indicator {
    image: none;
    width: 0px;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #ffffff;
    border: 1px solid #d5deea;
    border-radius: 7px;
    padding: 5px 8px;
    min-height: 20px;
    selection-background-color: #bfdbfe;
    selection-color: #111827;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1px solid #2563eb;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    background: #f8fafc;
    color: #9aa5b5;
    border-color: #e6ebf3;
}
QPlainTextEdit {
    background: #ffffff;
    border: 1px solid #d5deea;
    border-radius: 7px;
    padding: 6px;
    selection-background-color: #bfdbfe;
    selection-color: #111827;
}
QPlainTextEdit:focus {
    border: 1px solid #2563eb;
}
QPlainTextEdit#CodeEditor {
    background: #fbfdff;
    color: #1e293b;
    font-family: "Consolas", "Cascadia Mono", "Courier New", monospace;
    font-size: 12px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #d5deea;
    border-radius: 6px;
    selection-background-color: #e8f0ff;
    selection-color: #111827;
    padding: 3px;
    outline: 0;
}
QTableView {
    background: #ffffff;
    alternate-background-color: #fafcff;
    border: 1px solid #e2e8f1;
    border-radius: 8px;
    gridline-color: #eef2f7;
    selection-background-color: #e8f0ff;
    selection-color: #111827;
    outline: 0;
}
QTableView::item {
    padding: 3px 6px;
}
QHeaderView::section {
    background: #f7f9fc;
    border: none;
    border-right: 1px solid #e8edf5;
    border-bottom: 1px solid #dfe6f0;
    padding: 6px 7px;
    font-weight: 600;
    color: #475569;
}
QTableCornerButton::section {
    background: #f7f9fc;
    border: none;
}
QListWidget {
    background: #ffffff;
    border: 1px solid #e2e8f1;
    border-radius: 8px;
    padding: 4px;
    outline: 0;
}
QListWidget::item {
    padding: 6px 7px;
    border-radius: 6px;
    margin: 1px 2px;
}
QListWidget::item:selected {
    background: #e8f0ff;
    color: #1e3a8a;
}
QListWidget::item:hover {
    background: #f5f8ff;
}
QListWidget::item:disabled {
    color: #9aa5b5;
}
QTabWidget::pane {
    border: 1px solid #e2e8f1;
    border-radius: 8px;
    background: #ffffff;
    top: -1px;
}
QTabBar::tab {
    background: #eef2f8;
    color: #64748b;
    padding: 6px 13px;
    margin-right: 2px;
    border: 1px solid transparent;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 500;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #1d4ed8;
    border-color: #e2e8f1;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: #1d4ed8;
}
QCheckBox {
    spacing: 7px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1px solid #b9c6d9;
    border-radius: 4px;
    background: #ffffff;
}
QCheckBox::indicator:hover {
    border-color: #2563eb;
}
QCheckBox::indicator:checked {
    background: #2563eb;
    border-color: #2563eb;
    image: url(:/qt-project.org/styles/commonstyle/images/standardbutton-apply-16.png);
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #cbd5e1;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #94a3b8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #cbd5e1;
    min-width: 24px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover {
    background: #94a3b8;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}
QSplitter::handle {
    background: transparent;
}
QSplitter::handle:horizontal {
    width: 10px;
}
QSplitter::handle:vertical {
    height: 10px;
}
QStatusBar {
    background: #f3f6fb;
    color: #64748b;
    font-size: 11px;
}
QStatusBar::item {
    border: none;
}
QToolTip {
    background: #111827;
    color: #f8fafc;
    border: none;
    border-radius: 5px;
    padding: 5px 7px;
}
QMenu {
    background: #ffffff;
    border: 1px solid #d5deea;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 7px 28px 7px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background: #e8f0ff;
    color: #1d4ed8;
}
QDialogButtonBox QPushButton {
    min-width: 86px;
}
QMessageBox {
    background: #ffffff;
}
QProgressBar {
    background: #edf2f9;
    border: none;
    border-radius: 5px;
    height: 9px;
    text-align: center;
}
QProgressBar::chunk {
    background: #2563eb;
    border-radius: 5px;
}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)
