"""Inline workspace for the user's Python function library.

The dialog combines the library list, code editor, test examples and a test run
against the currently loaded CSV data in one window.  Changes are persisted via
the ``on_changed`` callback supplied by the main window.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .core import compile_transform, validate_transform_code
from .python_functions import (
    FunctionLibraryError,
    UserFunction,
    format_test_output,
    load_library_file,
    run_function_tests,
    save_library_file,
)
from .transforms import DEFAULT_PYTHON_FUNCTION, PYTHON_FUNCTION_PRESETS

_OK_COLOR = "#0f766e"
_ERROR_COLOR = "#b91c1c"
_MUTED_COLOR = "#64748b"
_WARN_COLOR = "#b45309"


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("SectionTitle")
    return label


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Muted")
    label.setWordWrap(True)
    return label


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip() == ""


def _set_cell_color(item: QTableWidgetItem | None, color: str) -> None:
    if item is not None:
        item.setForeground(QBrush(QColor(color)))


class PythonFunctionLibraryDialog(QDialog):
    """Single-window workspace: library, editor, examples and CSV test runs."""

    def __init__(
        self,
        functions: Sequence[UserFunction],
        library_path: Path,
        on_changed: Callable[[list[UserFunction]], None],
        parent: QWidget | None = None,
        data_frame: pd.DataFrame | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Python-функции — библиотека и тестирование")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setModal(True)
        self.setMinimumSize(980, 680)
        self.resize(1160, 820)

        self.functions = list(functions)
        self.library_path = Path(library_path)
        self.on_changed = on_changed
        self.data_frame = (
            data_frame.copy()
            if isinstance(data_frame, pd.DataFrame) and len(data_frame.columns)
            else None
        )

        self._current_index: int | None = None
        self._is_new = True
        self._dirty = False
        self._loading_editor = False
        self._refreshing_list = False
        self._statuses: dict[str, str] = {}

        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.setInterval(420)
        self._auto_timer.timeout.connect(self._auto_run)

        self._build_ui()
        self._connect_signals()
        self._compute_all_statuses()
        self._refresh_list()
        if self.functions:
            self._load_function(0)
        else:
            self._load_draft()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(9)
        root.addWidget(_section_label("Python-функции: библиотека и тестирование"))
        root.addWidget(
            _hint(
                "Создавайте функции transform(value), проверяйте их на примерах и на "
                "загруженных данных CSV. Функции доступны в операции «Функция Python…» "
                f"и сохраняются автоматически: {self.library_path}"
            )
        )

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([295, 845])
        root.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        self.all_status_label = QLabel("")
        self.all_status_label.setObjectName("Muted")
        bottom.addWidget(self.all_status_label)
        bottom.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.setProperty("primary", True)
        _repolish(close_btn)
        close_btn.clicked.connect(self._close_dialog)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._f5_shortcut = QShortcut(QKeySequence("F5"), self)
        self._f5_shortcut.activated.connect(self._run_active_tests)
        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.activated.connect(self._save_current)

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(260)
        panel.setMaximumWidth(390)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по имени или описанию…")
        self.search_edit.setClearButtonEnabled(True)
        layout.addWidget(self.search_edit)

        self.list = QListWidget()
        self.list.setToolTip("Выберите функцию для редактирования и проверки")
        layout.addWidget(self.list, 1)

        self.library_stats_label = QLabel("")
        self.library_stats_label.setObjectName("Muted")
        layout.addWidget(self.library_stats_label)

        buttons = QGridLayout()
        buttons.setHorizontalSpacing(6)
        buttons.setVerticalSpacing(6)
        self.new_btn = QPushButton("＋ Новая")
        self.new_btn.setProperty("primary", True)
        _repolish(self.new_btn)
        self.duplicate_btn = QPushButton("Копия")
        self.delete_btn = QPushButton("Удалить")
        self.delete_btn.setProperty("danger", True)
        self.import_btn = QPushButton("Импорт…")
        self.export_btn = QPushButton("Экспорт…")
        buttons.addWidget(self.new_btn, 0, 0)
        buttons.addWidget(self.duplicate_btn, 0, 1)
        buttons.addWidget(self.delete_btn, 1, 0)
        buttons.addWidget(self.export_btn, 1, 1)
        buttons.addWidget(self.import_btn, 2, 0, 1, 2)
        layout.addLayout(buttons)

        self.test_all_btn = QPushButton("Проверить все функции")
        self.test_all_btn.setToolTip(
            "Выполнить каждую функцию на всех её сохранённых тестовых значениях"
        )
        layout.addWidget(self.test_all_btn)
        return panel

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)

        title_row = QHBoxLayout()
        self.editor_title = QLabel("Новая функция")
        self.editor_title.setObjectName("SectionTitle")
        title_row.addWidget(self.editor_title)
        title_row.addStretch(1)
        self.dirty_label = QLabel("")
        self.dirty_label.setObjectName("Muted")
        title_row.addWidget(self.dirty_label)
        layout.addLayout(title_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(7)
        meta_row.addWidget(QLabel("Имя"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Например: clean_phone")
        meta_row.addWidget(self.name_edit, 1)
        meta_row.addWidget(QLabel("Описание"))
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Необязательно")
        meta_row.addWidget(self.desc_edit, 2)
        layout.addLayout(meta_row)

        code_header = QHBoxLayout()
        code_header.setSpacing(6)
        code_header.addWidget(QLabel("Код функции"))
        code_header.addStretch(1)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(220)
        self.preset_combo.addItem("Вставить готовый шаблон…", None)
        for preset in PYTHON_FUNCTION_PRESETS:
            self.preset_combo.addItem(preset.title, preset.code)
        code_header.addWidget(self.preset_combo)
        self.revert_btn = QPushButton("Отменить")
        self.revert_btn.setProperty("flat", True)
        self.revert_btn.setToolTip("Вернуть сохранённый текст функции")
        code_header.addWidget(self.revert_btn)
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setProperty("primary", True)
        _repolish(self.save_btn)
        self.save_btn.setToolTip("Сохранить функцию в библиотеку (Ctrl+S)")
        code_header.addWidget(self.save_btn)
        layout.addLayout(code_header)

        self.code_edit = QPlainTextEdit()
        self.code_edit.setObjectName("CodeEditor")
        self.code_edit.setMinimumHeight(160)
        self.code_edit.setFont(QFont("Consolas", 10))
        self.code_edit.setTabChangesFocus(False)
        layout.addWidget(self.code_edit)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_examples_tab(), "Тестовые значения")
        self.tabs.addTab(self._build_csv_tab(), "Проверка на данных CSV")
        layout.addWidget(self.tabs, 1)
        return panel

    def _build_examples_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.add_example_btn = QPushButton("＋ Пример")
        self.add_example_btn.setProperty("flat", True)
        self.remove_example_btn = QPushButton("− Удалить")
        self.remove_example_btn.setProperty("flat", True)
        self.auto_check = QCheckBox("Автопроверка")
        self.auto_check.setChecked(True)
        self.auto_check.setToolTip(
            "Автоматически запускать проверку через 0,4 с после изменения кода или примеров"
        )
        self.test_btn = QPushButton("▶ Проверить (F5)")
        self.test_btn.setToolTip("Выполнить функцию на всех значениях из таблицы (F5)")
        header.addWidget(self.add_example_btn)
        header.addWidget(self.remove_example_btn)
        header.addStretch(1)
        header.addWidget(self.auto_check)
        header.addWidget(self.test_btn)
        layout.addLayout(header)

        self.test_table = QTableWidget(0, 2)
        self.test_table.setHorizontalHeaderLabels(["Входное значение", "Результат / ошибка"])
        self.test_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.test_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.test_table.verticalHeader().setVisible(False)
        self.test_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.test_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.test_table.setAlternatingRowColors(True)
        self.test_table.setMinimumHeight(150)
        layout.addWidget(self.test_table, 1)

        self.test_status = QLabel("")
        self.test_status.setObjectName("Muted")
        self.test_status.setWordWrap(True)
        layout.addWidget(self.test_status)
        return tab

    def _build_csv_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(QLabel("Столбец"))
        self.csv_column_combo = QComboBox()
        self.csv_column_combo.setMinimumWidth(170)
        header.addWidget(self.csv_column_combo)
        header.addWidget(QLabel("Непустых значений"))
        self.csv_limit = QSpinBox()
        self.csv_limit.setRange(10, 5_000)
        self.csv_limit.setValue(100)
        self.csv_limit.setSingleStep(50)
        header.addWidget(self.csv_limit)
        header.addStretch(1)
        self.csv_test_btn = QPushButton("▶ Проверить на данных")
        header.addWidget(self.csv_test_btn)
        layout.addLayout(header)

        self.csv_hint = _hint("")
        layout.addWidget(self.csv_hint)

        self.csv_table = QTableWidget(0, 3)
        self.csv_table.setHorizontalHeaderLabels(["№", "Было", "Стало / ошибка"])
        self.csv_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.csv_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.csv_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.csv_table.setColumnWidth(0, 52)
        self.csv_table.verticalHeader().setVisible(False)
        self.csv_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.csv_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.csv_table.setAlternatingRowColors(True)
        self.csv_table.setMinimumHeight(140)
        layout.addWidget(self.csv_table, 1)

        self.csv_status = QLabel("")
        self.csv_status.setObjectName("Muted")
        self.csv_status.setWordWrap(True)
        layout.addWidget(self.csv_status)

        if self.data_frame is not None:
            for column in self.data_frame.columns:
                self.csv_column_combo.addItem(str(column))
            count = len(self.data_frame)
            self.csv_hint.setText(
                "Проверяются первые непустые значения выбранного столбца из "
                f"загруженных данных ({count} строк). Пустые значения не изменяются."
            )
            self.csv_status.setText("Выберите столбец и нажмите «Проверить на данных».")
        else:
            self.csv_column_combo.setEnabled(False)
            self.csv_limit.setEnabled(False)
            self.csv_test_btn.setEnabled(False)
            self.csv_hint.setText(
                "CSV-данные не загружены. Откройте CSV-файл в главном окне, чтобы "
                "проверять функции на реальных значениях столбцов."
            )
            self.csv_status.setText("Проверка на данных CSV недоступна.")
        return tab

    # ------------------------------------------------------------------
    # Signals and state helpers
    # ------------------------------------------------------------------

    def _connect_signals(self) -> None:
        self.search_edit.textChanged.connect(lambda _text: self._refresh_list())
        self.list.currentRowChanged.connect(self._on_list_row_changed)
        self.new_btn.clicked.connect(self._new_function)
        self.duplicate_btn.clicked.connect(self._duplicate_current)
        self.delete_btn.clicked.connect(self._delete_current)
        self.import_btn.clicked.connect(self._import_library)
        self.export_btn.clicked.connect(self._export_library)
        self.test_all_btn.clicked.connect(self._test_all)
        self.name_edit.textEdited.connect(lambda _text: self._meta_changed())
        self.desc_edit.textEdited.connect(lambda _text: self._meta_changed())
        self.code_edit.textChanged.connect(self._code_changed)
        self.test_table.itemChanged.connect(self._test_input_changed)
        self.add_example_btn.clicked.connect(self._add_example)
        self.remove_example_btn.clicked.connect(self._remove_example)
        self.test_btn.clicked.connect(lambda: self._run_value_tests(show_compile_dialog=True))
        self.auto_check.toggled.connect(self._auto_toggled)
        self.preset_combo.activated.connect(self._insert_preset)
        self.save_btn.clicked.connect(self._save_current)
        self.revert_btn.clicked.connect(self._revert_current)
        self.csv_test_btn.clicked.connect(lambda: self._run_csv_tests(show_compile_dialog=True))
        self.csv_column_combo.currentIndexChanged.connect(self._clear_csv_results)
        self.csv_limit.valueChanged.connect(self._clear_csv_results)
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _mark_dirty(self) -> None:
        if self._loading_editor:
            return
        self._dirty = True
        self.dirty_label.setText("● Есть несохранённые изменения")
        self.dirty_label.setStyleSheet(f"color: {_WARN_COLOR}; font-weight: 600;")
        self._update_action_buttons()

    def _set_clean_state(self) -> None:
        self._dirty = False
        if self._is_new:
            self.dirty_label.setText("Новая функция ещё не сохранена")
        else:
            self.dirty_label.setText("Изменения сохранены")
        self.dirty_label.setStyleSheet(f"color: {_MUTED_COLOR};")
        self._update_action_buttons()

    def _update_action_buttons(self) -> None:
        has_saved = self._current_index is not None and not self._is_new
        self.save_btn.setEnabled(self._dirty)
        self.revert_btn.setEnabled(self._dirty)
        self.duplicate_btn.setEnabled(has_saved)
        self.delete_btn.setEnabled(has_saved)
        self.export_btn.setEnabled(bool(self.functions))
        self.test_all_btn.setEnabled(bool(self.functions))

    def _schedule_auto(self, delay: int = 420) -> None:
        if self._loading_editor or not self.auto_check.isChecked():
            return
        self._auto_timer.start(delay)

    def _auto_toggled(self, checked: bool) -> None:
        if checked:
            self._schedule_auto(80)
        else:
            self._auto_timer.stop()

    def _auto_run(self) -> None:
        if self._loading_editor:
            return
        values = self._collect_test_values()
        if any(value.strip() != "" for value in values):
            self._run_value_tests(show_compile_dialog=False)
        if (
            self.tabs.currentIndex() == 1
            and self.data_frame is not None
            and self.csv_column_combo.currentText()
        ):
            self._run_csv_tests(show_compile_dialog=False)

    # ------------------------------------------------------------------
    # Library list and editor loading
    # ------------------------------------------------------------------

    def _compute_status(self, function: UserFunction) -> str:
        try:
            results = run_function_tests(function)
        except Exception:
            return "error"
        if not results:
            return "untested"
        return "error" if any(result.error is not None for result in results) else "ok"

    def _compute_all_statuses(self) -> None:
        self._statuses = {
            function.name: self._compute_status(function) for function in self.functions
        }

    def _refresh_list(self, select_name: str | None = None) -> None:
        self._refreshing_list = True
        query = self.search_edit.text().strip().casefold()
        self.list.blockSignals(True)
        self.list.clear()
        selected_row = -1
        visible = 0
        for index, function in enumerate(self.functions):
            haystack = f"{function.name} {function.description}".casefold()
            if query and query not in haystack:
                continue
            status = self._statuses.get(function.name, "untested")
            if status == "ok":
                icon, color, description = "✓", _OK_COLOR, "тесты проходят"
            elif status == "error":
                icon, color, description = "⚠", _ERROR_COLOR, "есть ошибки"
            else:
                icon, color, description = "·", _MUTED_COLOR, "нет тестов"
            item = QListWidgetItem(f"{icon}  {function.name}")
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setForeground(QBrush(QColor(color)))
            tooltip = function.description or "Без описания"
            tooltip += (
                f"\nСтатус: {description}"
                f"\nСохранённых тестов: {len(function.tests)}"
                "\nДвойной щелчок не требуется — функция сразу открывается справа."
            )
            item.setToolTip(tooltip)
            self.list.addItem(item)
            visible += 1
            if index == self._current_index:
                selected_row = self.list.count() - 1
        if selected_row >= 0:
            self.list.setCurrentRow(selected_row)
        else:
            self.list.setCurrentRow(-1)
        self.list.blockSignals(False)
        self._refreshing_list = False
        tested = sum(1 for function in self.functions if function.tests)
        self.library_stats_label.setText(
            f"Показано: {visible} из {len(self.functions)} · с тестами: {tested}"
        )
        if self.functions:
            self.all_status_label.setText(
                "Подсказка: выберите функцию слева; изменения сохраняются кнопкой "
                "«Сохранить» или Ctrl+S."
            )
        else:
            self.all_status_label.setText(
                "Создайте первую функцию кнопкой «＋ Новая» — редактор уже открыт справа."
            )
        self._update_action_buttons()

    def _on_list_row_changed(self, row: int) -> None:
        if self._refreshing_list or row < 0:
            return
        item = self.list.item(row)
        if item is None:
            return
        target = item.data(Qt.ItemDataRole.UserRole)
        if target is None:
            return
        target = int(target)
        if target == self._current_index and not self._is_new:
            return
        if not self._resolve_unsaved():
            self._refresh_list()
            return
        self._load_function(target)

    def _set_test_rows(self, values: Sequence[str]) -> None:
        self.test_table.setRowCount(0)
        for value in values:
            self._append_test_row(value)
        while self.test_table.rowCount() < 3:
            self._append_test_row("")

    def _append_test_row(self, value: str = "") -> None:
        row = self.test_table.rowCount()
        self.test_table.insertRow(row)
        input_item = QTableWidgetItem(value)
        input_item.setToolTip("Входное значение для transform(value)")
        result_item = QTableWidgetItem("")
        result_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        result_item.setForeground(QBrush(QColor(_MUTED_COLOR)))
        self.test_table.setItem(row, 0, input_item)
        self.test_table.setItem(row, 1, result_item)
        self.test_table.setRowHeight(row, 31)

    def _clear_value_results(self, message: str = "") -> None:
        for row in range(self.test_table.rowCount()):
            result_item = self.test_table.item(row, 1)
            if result_item is not None:
                result_item.setText("")
                result_item.setToolTip("")
                result_item.setForeground(QBrush(QColor(_MUTED_COLOR)))
        self.test_status.setText(message or "Нажмите «Проверить» или измените данные.")
        self.test_status.setStyleSheet("")

    def _clear_csv_results(self, *_args) -> None:
        self.csv_table.setRowCount(0)
        if self.data_frame is None:
            self.csv_status.setText("Проверка на данных CSV недоступна.")
            return
        self.csv_status.setText("Выберите столбец и нажмите «Проверить на данных».")
        self.csv_status.setStyleSheet("")

    def _load_function(self, index: int) -> None:
        if not 0 <= index < len(self.functions):
            return
        self._auto_timer.stop()
        function = self.functions[index]
        self._loading_editor = True
        try:
            self._current_index = index
            self._is_new = False
            self.editor_title.setText(f"Функция: {function.name}")
            self.name_edit.setText(function.name)
            self.desc_edit.setText(function.description)
            self.code_edit.setPlainText(function.code)
            self._set_test_rows(list(function.tests))
            self._clear_value_results()
            self._clear_csv_results()
        finally:
            self._loading_editor = False
        self._set_clean_state()
        self._refresh_list(function.name)
        self._schedule_auto(120)

    def _load_draft(self) -> None:
        self._auto_timer.stop()
        self._loading_editor = True
        try:
            self._current_index = None
            self._is_new = True
            self.editor_title.setText("Новая функция")
            self.name_edit.setText("")
            self.desc_edit.setText("")
            self.code_edit.setPlainText(DEFAULT_PYTHON_FUNCTION)
            self._set_test_rows([])
            self._clear_value_results("Введите примеры значений и нажмите «Проверить».")
            self._clear_csv_results()
        finally:
            self._loading_editor = False
        self._set_clean_state()
        self._refresh_list()
        self.name_edit.setFocus()

    # ------------------------------------------------------------------
    # Editing events
    # ------------------------------------------------------------------

    def _meta_changed(self) -> None:
        self._mark_dirty()

    def _code_changed(self) -> None:
        if self._loading_editor:
            return
        self._clear_value_results("Код изменён — результаты проверки обновятся автоматически.")
        self._clear_csv_results()
        self._mark_dirty()
        self._schedule_auto()

    def _test_input_changed(self, item: QTableWidgetItem) -> None:
        if self._loading_editor or item.column() != 0:
            return
        result_item = self.test_table.item(item.row(), 1)
        if result_item is not None:
            result_item.setText("")
            result_item.setToolTip("")
            result_item.setForeground(QBrush(QColor(_MUTED_COLOR)))
        self.test_status.setText("Значения изменены — проверка запустится автоматически.")
        self._mark_dirty()
        self._schedule_auto()

    def _add_example(self) -> None:
        self._loading_editor = True
        try:
            self._append_test_row("")
        finally:
            self._loading_editor = False
        row = self.test_table.rowCount() - 1
        self.test_table.setCurrentCell(row, 0)
        self.test_table.editItem(self.test_table.item(row, 0))
        self._mark_dirty()
        self._schedule_auto()

    def _remove_example(self) -> None:
        row = self.test_table.currentRow()
        if row < 0:
            row = self.test_table.rowCount() - 1
        if row < 0:
            return
        self._loading_editor = True
        try:
            if self.test_table.rowCount() == 1:
                self.test_table.item(row, 0).setText("")
                self.test_table.item(row, 1).setText("")
            else:
                self.test_table.removeRow(row)
        finally:
            self._loading_editor = False
        self._mark_dirty()
        self._schedule_auto()

    def _insert_preset(self, index: int) -> None:
        code = self.preset_combo.itemData(index)
        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentIndex(0)
        self.preset_combo.blockSignals(False)
        if code:
            self.code_edit.setPlainText(code)

    def _collect_test_values(self) -> list[str]:
        values: list[str] = []
        for row in range(self.test_table.rowCount()):
            item = self.test_table.item(row, 0)
            values.append(item.text() if item is not None else "")
        return values

    # ------------------------------------------------------------------
    # Test runs
    # ------------------------------------------------------------------

    def _run_value_tests(self, show_compile_dialog: bool) -> bool:
        self._auto_timer.stop()
        values = self._collect_test_values()
        candidate = UserFunction(
            name=self.name_edit.text().strip() or "function",
            code=self.code_edit.toPlainText(),
            tests=tuple(values),
        )
        started = time.perf_counter()
        try:
            results = run_function_tests(candidate)
        except Exception as exc:
            message = f"Ошибка компиляции: {exc}"
            self.test_status.setText(message)
            self.test_status.setStyleSheet(f"color: {_ERROR_COLOR};")
            for row in range(self.test_table.rowCount()):
                result_item = self.test_table.item(row, 1)
                if result_item is not None:
                    result_item.setText("")
                    result_item.setForeground(QBrush(QColor(_MUTED_COLOR)))
            if show_compile_dialog:
                QMessageBox.warning(self, "Не удалось выполнить код", str(exc))
            return False
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        errors = 0
        for row, result in enumerate(results):
            result_item = self.test_table.item(row, 1)
            if result_item is None:
                continue
            result_item.setText(result.output)
            result_item.setToolTip(result.output)
            if result.error is not None:
                errors += 1
                _set_cell_color(result_item, _ERROR_COLOR)
            elif result.output.startswith("—"):
                _set_cell_color(result_item, _MUTED_COLOR)
            else:
                _set_cell_color(result_item, _OK_COLOR)
        self.test_status.setText(
            f"Проверено значений: {len(results)} · ошибок: {errors} · {elapsed_ms:.1f} мс."
            + (" Исправьте код или значения." if errors else "")
        )
        self.test_status.setStyleSheet(
            f"color: {_ERROR_COLOR};" if errors else f"color: {_MUTED_COLOR};"
        )
        if not self._dirty and self._current_index is not None:
            function = self.functions[self._current_index]
            if function.code == candidate.code and function.tests == tuple(
                value for value in values if value != ""
            ):
                self._statuses[function.name] = "error" if errors else "ok"
                self._refresh_list(function.name)
        return errors == 0

    def _run_csv_tests(self, show_compile_dialog: bool) -> bool:
        if self.data_frame is None:
            self.csv_status.setText("CSV-данные не загружены.")
            return False
        column = self.csv_column_combo.currentText()
        if not column or column not in self.data_frame.columns:
            self.csv_status.setText("Выберите столбец для проверки.")
            return False
        try:
            function = compile_transform(self.code_edit.toPlainText())
        except Exception as exc:
            message = f"Ошибка компиляции: {exc}"
            self.csv_status.setText(message)
            self.csv_status.setStyleSheet(f"color: {_ERROR_COLOR};")
            self.csv_table.setRowCount(0)
            if show_compile_dialog:
                QMessageBox.warning(self, "Не удалось выполнить код", str(exc))
            return False

        limit = self.csv_limit.value()
        samples: list[tuple[int, str]] = []
        for index, value in enumerate(self.data_frame[column].tolist()):
            if _is_blank(value):
                continue
            samples.append((index + 1, str(value)))
            if len(samples) >= limit:
                break

        started = time.perf_counter()
        errors = 0
        self.csv_table.setRowCount(len(samples))
        for row, (record_number, original) in enumerate(samples):
            try:
                output = format_test_output(function(original))
                failed = False
            except Exception as exc:
                output = f"Ошибка: {type(exc).__name__}: {exc}"
                failed = True
                errors += 1
            number_item = QTableWidgetItem(str(record_number))
            number_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            number_item.setForeground(QBrush(QColor(_MUTED_COLOR)))
            input_item = QTableWidgetItem(original)
            input_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            input_item.setToolTip(original)
            result_item = QTableWidgetItem(output)
            result_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            result_item.setToolTip(output)
            _set_cell_color(result_item, _ERROR_COLOR if failed else _OK_COLOR)
            self.csv_table.setItem(row, 0, number_item)
            self.csv_table.setItem(row, 1, input_item)
            self.csv_table.setItem(row, 2, result_item)
            self.csv_table.setRowHeight(row, 30)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.csv_status.setText(
            f"Проверено значений: {len(samples)} · ошибок: {errors} · {elapsed_ms:.1f} мс."
            + (" Есть ошибки выполнения." if errors else "")
        )
        self.csv_status.setStyleSheet(
            f"color: {_ERROR_COLOR};" if errors else f"color: {_MUTED_COLOR};"
        )
        return errors == 0

    def _run_active_tests(self) -> None:
        if self.tabs.currentIndex() == 1:
            self._run_csv_tests(show_compile_dialog=True)
        else:
            self._run_value_tests(show_compile_dialog=True)

    def _on_tab_changed(self, *_args) -> None:
        if self.tabs.currentIndex() == 1 and self.data_frame is not None:
            self._schedule_auto(100)
        elif self.auto_check.isChecked() and not self._is_new:
            self._schedule_auto(100)

    # ------------------------------------------------------------------
    # Saving, switching and library actions
    # ------------------------------------------------------------------

    def _save_current(self) -> bool:
        self._auto_timer.stop()
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Проверьте имя", "Введите имя функции.")
            self.name_edit.setFocus()
            return False
        for index, function in enumerate(self.functions):
            if index != self._current_index and function.name.casefold() == name.casefold():
                QMessageBox.warning(
                    self,
                    "Имя уже используется",
                    f"Функция с именем «{name}» уже есть в библиотеке. Выберите другое имя.",
                )
                self.name_edit.setFocus()
                return False
        code = self.code_edit.toPlainText()
        try:
            validate_transform_code(code)
            compile_transform(code)
        except Exception as exc:
            QMessageBox.warning(self, "Проверьте код функции", str(exc))
            self.code_edit.setFocus()
            return False
        tests = tuple(value for value in self._collect_test_values() if value != "")
        function = UserFunction(
            name=name,
            code=code,
            description=self.desc_edit.text().strip(),
            tests=tests,
        )
        old_name: str | None = None
        if self._current_index is None:
            self.functions.append(function)
            index = len(self.functions) - 1
        else:
            index = self._current_index
            old_name = self.functions[index].name
            self.functions[index] = function
        if old_name is not None and old_name != name:
            self._statuses.pop(old_name, None)
        self._current_index = index
        self._is_new = False
        self._statuses[name] = self._compute_status(function)
        self.editor_title.setText(f"Функция: {name}")
        self._dirty = False
        self._notify_changed(select_name=name)
        self._set_clean_state()
        self.all_status_label.setText(f"Функция «{name}» сохранена.")
        return True

    def _revert_current(self) -> None:
        self._auto_timer.stop()
        if self._current_index is not None and not self._is_new:
            self._load_function(self._current_index)
        else:
            self._load_draft()

    def _resolve_unsaved(self) -> bool:
        if not self._dirty:
            return True
        name = self.name_edit.text().strip() or "Новая функция"
        box = QMessageBox(self)
        box.setWindowTitle("Несохранённые изменения")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"Функция «{name}» изменена. Сохранить изменения?")
        save_button = box.addButton("Сохранить", QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton("Не сохранять", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_button:
            return self._save_current()
        if clicked is discard_button:
            return True
        return False

    def _new_function(self) -> None:
        if not self._resolve_unsaved():
            return
        self._load_draft()
        self.all_status_label.setText("Новая функция: заполните имя, код и примеры.")

    def _duplicate_current(self) -> None:
        if self._current_index is None:
            return
        base = self.name_edit.text().strip() or self.functions[self._current_index].name
        candidate = f"{base}_copy"
        existing = {function.name.casefold() for function in self.functions}
        counter = 2
        while candidate.casefold() in existing:
            candidate = f"{base}_copy_{counter}"
            counter += 1
        self._auto_timer.stop()
        self._loading_editor = True
        try:
            self._current_index = None
            self._is_new = True
            self.editor_title.setText("Новая функция (копия)")
            self.name_edit.setText(candidate)
        finally:
            self._loading_editor = False
        self._clear_value_results("Копия создана — проверьте код и сохраните функцию.")
        self._dirty = True
        self.dirty_label.setText("● Копия ещё не сохранена")
        self.dirty_label.setStyleSheet(f"color: {_WARN_COLOR}; font-weight: 600;")
        self._refresh_list()
        self._update_action_buttons()
        self.all_status_label.setText("Копия открыта в редакторе. Нажмите «Сохранить».")
        self.name_edit.setFocus()

    def _delete_current(self) -> None:
        if self._current_index is None or self._is_new:
            return
        index = self._current_index
        name = self.functions[index].name
        answer = QMessageBox.question(
            self,
            "Удалить функцию?",
            f"Функция «{name}» будет удалена из библиотеки. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        del self.functions[index]
        self._statuses.pop(name, None)
        self._dirty = False
        next_name = (
            self.functions[min(index, len(self.functions) - 1)].name if self.functions else None
        )
        self._notify_changed(select_name=next_name)
        if self.functions:
            next_index = min(index, len(self.functions) - 1)
            self._load_function(next_index)
        else:
            self._load_draft()
        self.all_status_label.setText(f"Функция «{name}» удалена.")

    def _notify_changed(self, select_name: str | None = None) -> None:
        try:
            self.on_changed(list(self.functions))
        except Exception as exc:
            QMessageBox.critical(self, "Не удалось сохранить библиотеку", str(exc))
        self._refresh_list(select_name)

    def _import_library(self) -> None:
        if not self._resolve_unsaved():
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Импорт библиотеки Python-функций",
            str(self.library_path.parent),
            "Библиотека функций (*.json);;Все файлы (*)",
        )
        if not filename:
            return
        try:
            imported = load_library_file(Path(filename))
        except FunctionLibraryError as exc:
            QMessageBox.critical(self, "Не удалось импортировать библиотеку", str(exc))
            return
        if self.functions:
            answer = QMessageBox.question(
                self,
                "Заменить библиотеку?",
                "Текущие функции будут заменены функциями из выбранного файла. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.functions = imported
        self._current_index = None
        self._is_new = True
        self._dirty = False
        self._compute_all_statuses()
        first_name = imported[0].name if imported else None
        self._notify_changed(select_name=first_name)
        if imported:
            self._load_function(0)
        else:
            self._load_draft()
        self.all_status_label.setText(f"Импортировано функций: {len(imported)}.")

    def _export_library(self) -> None:
        if not self.functions:
            QMessageBox.information(self, "Экспорт библиотеки", "В библиотеке пока нет функций.")
            return
        if not self._resolve_unsaved():
            return
        default_dir = self.library_path.parent if self.library_path.parent.exists() else Path.home()
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт библиотеки Python-функций",
            str(default_dir / "python_functions_export.json"),
            "Библиотека функций (*.json);;Все файлы (*)",
        )
        if not filename:
            return
        target = Path(filename)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        try:
            save_library_file(self.functions, target)
        except FunctionLibraryError as exc:
            QMessageBox.critical(self, "Не удалось экспортировать библиотеку", str(exc))
            return
        self.all_status_label.setText(
            f"Экспортировано функций: {len(self.functions)} → {target.name}"
        )
        QMessageBox.information(
            self,
            "Экспорт библиотеки",
            f"Функций экспортировано: {len(self.functions)}\n{target}",
        )

    def _test_all(self) -> None:
        if not self.functions:
            QMessageBox.information(self, "Проверка функций", "В библиотеке нет функций.")
            return
        if not self._resolve_unsaved():
            return
        self._auto_timer.stop()
        checked_functions = 0
        total_tests = 0
        errors: list[str] = []
        started = time.perf_counter()
        for function in self.functions:
            try:
                results = run_function_tests(function)
            except Exception as exc:
                self._statuses[function.name] = "error"
                errors.append(f"{function.name}: ошибка компиляции — {exc}")
                continue
            checked_functions += 1
            total_tests += len(results)
            function_errors = [result for result in results if result.error is not None]
            if function_errors:
                self._statuses[function.name] = "error"
                for result in function_errors:
                    errors.append(f"{function.name}: «{result.value}» → {result.output}")
            elif results:
                self._statuses[function.name] = "ok"
            else:
                self._statuses[function.name] = "untested"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        current_name = (
            self.functions[self._current_index].name if self._current_index is not None else None
        )
        self._refresh_list(current_name)
        summary = (
            f"Функций в библиотеке: {len(self.functions)}\n"
            f"Успешно скомпилировано: {checked_functions}\n"
            f"Проверено тестовых значений: {total_tests}\n"
            f"Время: {elapsed_ms:.1f} мс"
        )
        if not errors:
            QMessageBox.information(self, "Проверка функций", summary + "\nОшибок не найдено.")
        else:
            shown = errors[:12]
            if len(errors) > len(shown):
                shown.append(f"…и ещё {len(errors) - len(shown)}")
            QMessageBox.warning(
                self,
                "Проверка функций",
                summary + f"\nОшибок: {len(errors)}\n\n" + "\n".join(shown),
            )

    def _close_dialog(self) -> None:
        self._auto_timer.stop()
        if self._resolve_unsaved():
            super().accept()

    def reject(self) -> None:
        self._auto_timer.stop()
        if self._resolve_unsaved():
            super().reject()
