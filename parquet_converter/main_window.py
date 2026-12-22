"""Main window for the CSV → Parquet converter."""

from __future__ import annotations

import codecs
import copy
import os
import re
from collections.abc import Sequence
from datetime import date, datetime
from numbers import Number
from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSettings,
    QStandardPaths,
    Qt,
    QTimer,
)
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .core import (
    AUTO,
    COMPRESSION_VALUES,
    DELIMITER_OPTIONS,
    ENCODING_OPTIONS,
    TYPE_OPTIONS,
    CastWarning,
    CleanOperation,
    ColumnConfig,
    ConversionSettings,
    CsvChunkLoader,
    CsvOptions,
    FilterOperation,
    MergeOperation,
    Operation,
    OperationError,
    PrefixSuffixOperation,
    PythonFunctionOperation,
    ReplaceOperation,
    SettingsError,
    SourceSettings,
    SplitOperation,
    TrimOperation,
    apply_operations,
    load_settings_file,
    project_columns,
    save_settings_file,
    validate_configs,
    write_parquet,
)
from .dialogs import (
    CleanDialog,
    ExportDialog,
    FilterDialog,
    MergeDialog,
    PrefixSuffixDialog,
    PythonFunctionDialog,
    ReplaceDialog,
    SplitDialog,
    TrimDialog,
)
from .function_studio import PythonFunctionLibraryDialog
from .python_functions import (
    FunctionLibraryError,
    UserFunction,
    load_library_file,
    save_library_file,
)

# ---------------------------------------------------------------------------
# Preview table model
# ---------------------------------------------------------------------------


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _display_value(value: Any) -> str:
    if _is_missing(value):
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, pd.Timestamp):
        if value.time() == datetime.min.time():
            return value.strftime("%d.%m.%Y")
        return value.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class PreviewTableModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._frame = pd.DataFrame()

    def set_frame(self, frame: pd.DataFrame) -> None:
        self.beginResetModel()
        self._frame = frame.reset_index(drop=True)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._frame)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._frame.columns)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        value = self._frame.iat[index.row(), index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return _display_value(value)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if _is_missing(value):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if isinstance(value, (Number, date, datetime, pd.Timestamp)):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and _is_missing(value):
            return QBrush(QColor("#9aa5b5"))
        if role == Qt.ItemDataRole.ToolTipRole:
            text = _display_value(value)
            if len(text) > 40:
                return text
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self._frame.columns):
                return str(self._frame.columns[section])
            return None
        return str(section + 1)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CSV → Parquet · Конструктор данных")
        self.setMinimumSize(1100, 700)
        self.resize(1480, 930)

        self.settings = QSettings("ParquetTools", "CsvToParquet")
        self.sample_path = Path(__file__).resolve().parent / "data" / "addresses.csv"

        self.raw = pd.DataFrame()
        self.processed = pd.DataFrame()
        self.current_output = pd.DataFrame()
        self.configs: list[ColumnConfig] = []
        self.operations: list[Operation] = []
        self.loader: CsvChunkLoader | None = None
        self.warnings: list[CastWarning] = []
        self.validation_errors: list[str] = []
        self.pipeline_error: str | None = None
        self.operation_error_index: int | None = None
        self.current_path: Path | None = None
        self._pending_preset: ConversionSettings | None = None
        self._library_path = self._default_library_path()
        self.user_functions: list[UserFunction] = []
        self._library_load_error: str | None = None
        self._load_user_functions()

        self._populating_columns = False
        self._config_timer = QTimer(self)
        self._config_timer.setSingleShot(True)
        self._config_timer.setInterval(220)
        self._config_timer.timeout.connect(self._apply_config_edits)

        self.preview_model = PreviewTableModel(self)

        self._build_ui()
        self._setup_connections()
        self._restore_settings()
        self._sync_source_buttons()
        self._update_state_labels()
        self._update_python_library_button()

        QTimer.singleShot(80, self._startup_load)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._build_menus()
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 10)
        layout.setSpacing(12)

        layout.addWidget(self._build_header())

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self._build_left_panel())
        self.main_splitter.addWidget(self._build_right_panel())
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([510, 970])
        layout.addWidget(self.main_splitter, 1)

        status = self.statusBar()
        status.setSizeGripEnabled(False)
        status.showMessage("Готово")

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("Файл")
        self.act_open_csv = QAction("Открыть CSV…", self)
        self.act_open_csv.setShortcut(QKeySequence("Ctrl+O"))
        self.act_open_csv.triggered.connect(self._choose_file)
        file_menu.addAction(self.act_open_csv)

        self.act_demo_data = QAction("Демо-данные", self)
        self.act_demo_data.triggered.connect(self._load_demo)
        file_menu.addAction(self.act_demo_data)

        file_menu.addSeparator()
        self.act_export = QAction("Экспортировать Parquet…", self)
        self.act_export.setShortcut(QKeySequence("Ctrl+E"))
        self.act_export.setEnabled(False)
        self.act_export.triggered.connect(self._export_parquet)
        file_menu.addAction(self.act_export)

        file_menu.addSeparator()
        self.act_quit = QAction("Выход", self)
        self.act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        self.act_quit.triggered.connect(self.close)
        file_menu.addAction(self.act_quit)

        settings_menu = self.menuBar().addMenu("Настройки")
        self.act_save_settings = QAction("Сохранить настройки…", self)
        self.act_save_settings.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.act_save_settings.triggered.connect(self._save_settings_dialog)
        settings_menu.addAction(self.act_save_settings)

        self.act_load_settings = QAction("Загрузить настройки…", self)
        self.act_load_settings.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.act_load_settings.triggered.connect(self._load_settings_dialog)
        settings_menu.addAction(self.act_load_settings)

        settings_menu.addSeparator()
        self.act_function_library = QAction("Библиотека Python-функций…", self)
        self.act_function_library.setShortcut(QKeySequence("Ctrl+Shift+F"))
        self.act_function_library.triggered.connect(lambda: self._manage_python_functions(self))
        settings_menu.addAction(self.act_function_library)

        help_menu = self.menuBar().addMenu("Справка")
        self.act_about = QAction("О программе", self)
        self.act_about.triggered.connect(self._show_about)
        help_menu.addAction(self.act_about)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(4, 0, 4, 0)
        header_layout.setSpacing(12)

        logo = QLabel("P")
        logo.setObjectName("Logo")
        logo.setFixedSize(46, 46)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(logo)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("CSV → Parquet")
        title.setObjectName("AppTitle")
        subtitle = QLabel("Выбор части файла, настройка схемы, фильтры и преобразования")
        subtitle.setObjectName("AppSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header_layout.addLayout(titles)
        header_layout.addStretch(1)

        self.dataset_badge = QLabel("Данные не загружены")
        self.dataset_badge.setObjectName("Badge")
        header_layout.addWidget(self.dataset_badge)

        self.btn_demo = QPushButton("Демо-данные")
        self.btn_demo.setToolTip("Открыть встроенный пример CSV с адресами")
        header_layout.addWidget(self.btn_demo)

        self.btn_open = QPushButton("Открыть CSV")
        self.btn_open.setProperty("primary", True)
        self.btn_open.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton))
        header_layout.addWidget(self.btn_open)

        self.btn_export = QPushButton("Экспортировать Parquet")
        self.btn_export.setProperty("success", True)
        self.btn_export.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self._set_export_enabled(False)
        header_layout.addWidget(self.btn_export)

        return header

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        layout.addWidget(self._build_source_card())
        layout.addWidget(self._build_columns_card(), 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(450)
        scroll.setMaximumWidth(650)
        scroll.setWidget(panel)
        return scroll

    def _build_source_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 13, 15, 13)
        layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        number = QLabel("1")
        number.setObjectName("SectionNumber")
        title = QLabel("Источник данных")
        title.setObjectName("SectionTitle")
        header.addWidget(number)
        header.addWidget(title)
        header.addStretch(1)
        self.file_name_badge = QLabel("CSV")
        self.file_name_badge.setObjectName("Badge")
        self.file_name_badge.setMaximumWidth(130)
        header.addWidget(self.file_name_badge)
        layout.addLayout(header)

        file_row = QHBoxLayout()
        file_row.setSpacing(7)
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("Файл не выбран")
        self.btn_browse = QPushButton("Обзор…")
        file_row.addWidget(self.path_edit, 1)
        file_row.addWidget(self.btn_browse)
        layout.addLayout(file_row)

        form_host = QWidget()
        form = QVBoxLayout(form_host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(7)

        encoding_row = QHBoxLayout()
        encoding_row.setSpacing(8)
        encoding_label = QLabel("Кодировка")
        encoding_label.setFixedWidth(146)
        self.encoding_combo = QComboBox()
        for label, value in ENCODING_OPTIONS:
            self.encoding_combo.addItem(label, value)
        self.encoding_combo.addItem("Другая кодировка…", "custom")
        encoding_row.addWidget(encoding_label)
        encoding_row.addWidget(self.encoding_combo, 1)
        form.addLayout(encoding_row)

        delimiter_row = QHBoxLayout()
        delimiter_row.setSpacing(8)
        delimiter_label = QLabel("Формат разметки")
        delimiter_label.setFixedWidth(146)
        delimiter_label.setToolTip("Разделитель полей в CSV-файле")
        self.delimiter_combo = QComboBox()
        for label, value in DELIMITER_OPTIONS:
            self.delimiter_combo.addItem(label, value)
        self.delimiter_combo.addItem("Другой символ…", "custom")
        delimiter_row.addWidget(delimiter_label)
        delimiter_row.addWidget(self.delimiter_combo, 1)
        form.addLayout(delimiter_row)

        rows_row = QHBoxLayout()
        rows_row.setSpacing(8)
        rows_label = QLabel("Первая часть, строк")
        rows_label.setFixedWidth(146)
        rows_label.setToolTip("Сколько строк CSV загрузить в начале")
        self.chunk_spin = QSpinBox()
        self.chunk_spin.setRange(1, 1_000_000)
        self.chunk_spin.setValue(1_000)
        self.chunk_spin.setSingleStep(100)
        self.chunk_spin.setSuffix(" строк")
        rows_row.addWidget(rows_label)
        rows_row.addWidget(self.chunk_spin, 1)
        form.addLayout(rows_row)

        skip_row = QHBoxLayout()
        skip_row.setSpacing(8)
        skip_label = QLabel("Пропустить строк")
        skip_label.setFixedWidth(146)
        skip_label.setToolTip("Строки перед заголовком (служебные примечания)")
        self.skip_spin = QSpinBox()
        self.skip_spin.setRange(0, 10_000_000)
        self.skip_spin.setSuffix(" строк")
        skip_row.addWidget(skip_label)
        skip_row.addWidget(self.skip_spin, 1)
        form.addLayout(skip_row)

        self.header_check = QCheckBox("Первая строка — заголовки столбцов")
        self.header_check.setChecked(True)
        form.addWidget(self.header_check)
        layout.addWidget(form_host)

        buttons = QHBoxLayout()
        buttons.setSpacing(7)
        self.btn_load = QPushButton("Загрузить")
        self.btn_load.setProperty("primary", True)
        self.btn_load.setToolTip("Перечитать файл с указанными настройками")
        self.btn_more = QPushButton("Догрузить")
        self.btn_more.setToolTip("Добавить ещё одну часть строк")
        self.btn_all = QPushButton("Все")
        self.btn_all.setToolTip("Загрузить оставшиеся строки файла")
        buttons.addWidget(self.btn_load, 1)
        buttons.addWidget(self.btn_more)
        buttons.addWidget(self.btn_all)
        layout.addLayout(buttons)

        self.source_info = QLabel("Файл не выбран.")
        self.source_info.setObjectName("Muted")
        self.source_info.setWordWrap(True)
        layout.addWidget(self.source_info)

        settings_row = QHBoxLayout()
        settings_row.setSpacing(7)
        self.btn_load_settings = QPushButton("Загрузить настройки…")
        self.btn_load_settings.setToolTip(
            "Загрузить настройки конвертации из JSON-файла (Ctrl+Shift+O)"
        )
        self.btn_save_settings = QPushButton("Сохранить настройки…")
        self.btn_save_settings.setToolTip(
            "Сохранить настройки конвертации в JSON-файл (Ctrl+Shift+S)"
        )
        settings_row.addWidget(self.btn_load_settings, 1)
        settings_row.addWidget(self.btn_save_settings, 1)
        layout.addLayout(settings_row)
        return card

    def _build_columns_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 13, 15, 13)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        number = QLabel("2")
        number.setObjectName("SectionNumber")
        title = QLabel("Столбцы и типы")
        title.setObjectName("SectionTitle")
        header.addWidget(number)
        header.addWidget(title)
        header.addStretch(1)
        self.selected_badge = QLabel("0 из 0")
        self.selected_badge.setObjectName("Badge")
        header.addWidget(self.selected_badge)
        layout.addLayout(header)

        hint = QLabel(
            "Отметьте нужные столбцы, задайте новые имена и типы. "
            "Порядок строк — это порядок столбцов в Parquet."
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.column_table = QTableWidget(0, 4)
        self.column_table.setHorizontalHeaderLabels(
            ["✓", "Исходный столбец", "Новое имя", "Тип данных"]
        )
        self.column_table.verticalHeader().setDefaultSectionSize(36)
        self.column_table.verticalHeader().setMinimumWidth(28)
        self.column_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.column_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.column_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.column_table.setAlternatingRowColors(True)
        self.column_table.setShowGrid(False)
        self.column_table.setMinimumHeight(200)
        table_header = self.column_table.horizontalHeader()
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        table_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.column_table.setColumnWidth(0, 32)
        self.column_table.setColumnWidth(1, 140)
        self.column_table.setColumnWidth(3, 132)
        layout.addWidget(self.column_table, 1)

        table_buttons = QHBoxLayout()
        table_buttons.setSpacing(4)
        self.btn_select_all = QPushButton("Все")
        self.btn_select_none = QPushButton("Ничего")
        self.btn_col_up = QPushButton("↑ Выше")
        self.btn_col_down = QPushButton("↓ Ниже")
        self.btn_col_reset = QPushButton("Сбросить")
        for button in (
            self.btn_select_all,
            self.btn_select_none,
            self.btn_col_up,
            self.btn_col_down,
        ):
            button.setProperty("flat", True)
        self.btn_col_reset.setProperty("flat", True)
        self.btn_col_reset.setToolTip("Вернуть исходные имена, типы и порядок столбцов")
        for button in (
            self.btn_select_all,
            self.btn_select_none,
            self.btn_col_up,
            self.btn_col_down,
        ):
            table_buttons.addWidget(button)
        table_buttons.addStretch(1)
        table_buttons.addWidget(self.btn_col_reset)
        layout.addLayout(table_buttons)

        self.columns_info = QLabel("Данные ещё не загружены.")
        self.columns_info.setObjectName("Muted")
        self.columns_info.setWordWrap(True)
        layout.addWidget(self.columns_info)
        return card

    def _build_right_panel(self) -> QWidget:
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_preview_card())
        splitter.addWidget(self._build_operations_card())
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([560, 320])
        self.preview_splitter = splitter
        return splitter

    def _build_preview_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 13, 15, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        number = QLabel("3")
        number.setObjectName("SectionNumber")
        title = QLabel("Предпросмотр")
        title.setObjectName("SectionTitle")
        header.addWidget(number)
        header.addWidget(title)
        header.addSpacing(4)

        self.preview_mode = QComboBox()
        self.preview_mode.addItem("Итог: выбранные столбцы", "result")
        self.preview_mode.addItem("После обработки", "processed")
        self.preview_mode.addItem("Исходные данные", "raw")
        self.preview_mode.setToolTip("Какие данные показывать в таблице")
        header.addWidget(self.preview_mode)
        header.addStretch(1)

        limit_label = QLabel("Показывать")
        limit_label.setObjectName("Muted")
        header.addWidget(limit_label)
        self.preview_limit = QSpinBox()
        self.preview_limit.setRange(50, 20_000)
        self.preview_limit.setSingleStep(100)
        self.preview_limit.setValue(500)
        self.preview_limit.setSuffix(" строк")
        self.preview_limit.setFixedWidth(115)
        header.addWidget(self.preview_limit)
        layout.addLayout(header)

        self.preview_stack = QStackedWidget()
        placeholder = QWidget()
        placeholder_layout = QVBoxLayout(placeholder)
        placeholder_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_placeholder = QLabel(
            "Откройте CSV-файл или загрузите демонстрационные данные."
        )
        self.preview_placeholder.setObjectName("EmptyHint")
        self.preview_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_placeholder.setWordWrap(True)
        placeholder_layout.addWidget(self.preview_placeholder)
        self.preview_stack.addWidget(placeholder)

        self.preview_table = QTableView()
        self.preview_table.setModel(self.preview_model)
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setSortingEnabled(False)
        self.preview_table.setWordWrap(False)
        self.preview_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.preview_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        self.preview_table.horizontalHeader().setDefaultSectionSize(145)
        self.preview_table.horizontalHeader().setMinimumSectionSize(70)
        self.preview_stack.addWidget(self.preview_table)
        layout.addWidget(self.preview_stack, 1)

        self.preview_notice = QLabel()
        self.preview_notice.setObjectName("WarningLabel")
        self.preview_notice.setWordWrap(True)
        self.preview_notice.hide()
        layout.addWidget(self.preview_notice)

        self.preview_info = QLabel("Нет данных")
        self.preview_info.setObjectName("Muted")
        layout.addWidget(self.preview_info)
        return card

    def _build_operations_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 13, 15, 12)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.setSpacing(8)
        number = QLabel("4")
        number.setObjectName("SectionNumber")
        title = QLabel("Фильтры и преобразования")
        title.setObjectName("SectionTitle")
        header.addWidget(number)
        header.addWidget(title)
        header.addStretch(1)

        self.btn_demo_scenario = QPushButton("Демо-сценарий")
        self.btn_demo_scenario.setProperty("flat", True)
        self.btn_demo_scenario.setToolTip(
            "Заполнить пример: фильтр пустых улиц, удаление последовательности «ул. », "
            "разделение ФИО, объединение адреса, очистка телефона до цифр и типы данных"
        )
        self.btn_demo_scenario.setEnabled(False)
        header.addWidget(self.btn_demo_scenario)

        self.btn_add_operation = QToolButton()
        self.btn_add_operation.setText("＋  Добавить операцию")
        self.btn_add_operation.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_add_operation.setEnabled(False)
        self.operation_menu = QMenu(self.btn_add_operation)
        self.act_add_filter = self.operation_menu.addAction("Фильтр строк…")
        self.act_add_prefix = self.operation_menu.addAction("Префикс / суффикс…")
        self.act_add_clean = self.operation_menu.addAction("Очистка значений…")
        self.act_add_python = self.operation_menu.addAction("Функция Python…")
        self.act_add_replace = self.operation_menu.addAction("Заменить текст…")
        self.act_add_trim = self.operation_menu.addAction("Убрать пробелы…")
        self.operation_menu.addSeparator()
        self.act_add_split = self.operation_menu.addAction("Разделить столбец…")
        self.act_add_merge = self.operation_menu.addAction("Объединить столбцы…")
        self.btn_add_operation.setMenu(self.operation_menu)
        header.addWidget(self.btn_add_operation)
        layout.addLayout(header)

        self.operations_hint = QLabel(
            "Операций пока нет. Добавьте фильтр или преобразование — "
            "например, удалите префикс «ул. » у названий улиц."
        )
        self.operations_hint.setObjectName("EmptyHint")
        self.operations_hint.setWordWrap(True)
        layout.addWidget(self.operations_hint)

        self.operation_list = QListWidget()
        self.operation_list.setAlternatingRowColors(False)
        self.operation_list.setMinimumHeight(95)
        self.operation_list.setToolTip(
            "Операции применяются сверху вниз. Дважды щёлкните для изменения."
        )
        layout.addWidget(self.operation_list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.btn_python_library = QPushButton("Python-функции")
        self.btn_python_library.setProperty("accent", True)
        self.btn_python_library.setToolTip(
            "Открыть библиотеку Python-функций: создание, редактирование и проверка "
            "на примерах и данных CSV (Ctrl+Shift+F)"
        )
        self.btn_edit_operation = QPushButton("Изменить")
        self.btn_remove_operation = QPushButton("Удалить")
        self.btn_op_up = QPushButton("↑")
        self.btn_op_down = QPushButton("↓")
        self.btn_clear_operations = QPushButton("Очистить")
        for button in (
            self.btn_edit_operation,
            self.btn_remove_operation,
            self.btn_op_up,
            self.btn_op_down,
            self.btn_clear_operations,
        ):
            button.setProperty("flat", True)
        self.btn_op_up.setToolTip("Применить операцию раньше")
        self.btn_op_down.setToolTip("Применить операцию позже")
        self.btn_clear_operations.setProperty("danger", True)
        buttons.addWidget(self.btn_python_library)
        buttons.addSpacing(3)
        buttons.addWidget(self.btn_edit_operation)
        buttons.addWidget(self.btn_remove_operation)
        buttons.addWidget(self.btn_op_up)
        buttons.addWidget(self.btn_op_down)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_clear_operations)
        layout.addLayout(buttons)

        self.operation_error = QLabel()
        self.operation_error.setObjectName("ErrorLabel")
        self.operation_error.setWordWrap(True)
        self.operation_error.hide()
        layout.addWidget(self.operation_error)
        return card

    # ------------------------------------------------------------------
    # Signal wiring
    # ------------------------------------------------------------------

    def _setup_connections(self) -> None:
        self.btn_open.clicked.connect(self._choose_file)
        self.btn_demo.clicked.connect(self._load_demo)
        self.btn_browse.clicked.connect(self._choose_file)
        self.btn_load_settings.clicked.connect(self._load_settings_dialog)
        self.btn_save_settings.clicked.connect(self._save_settings_dialog)
        self.btn_export.clicked.connect(self._export_parquet)
        self.btn_load.clicked.connect(lambda: self._load_csv(reset_operations=False))
        self.btn_more.clicked.connect(self._load_more)
        self.btn_all.clicked.connect(self._load_all)
        self.encoding_combo.activated.connect(self._encoding_activated)
        self.delimiter_combo.activated.connect(self._delimiter_activated)

        self.column_table.itemChanged.connect(self._column_item_changed)
        self.column_table.currentCellChanged.connect(self._update_column_buttons)
        self.btn_select_all.clicked.connect(lambda: self._set_all_columns(True))
        self.btn_select_none.clicked.connect(lambda: self._set_all_columns(False))
        self.btn_col_up.clicked.connect(lambda: self._move_column(-1))
        self.btn_col_down.clicked.connect(lambda: self._move_column(1))
        self.btn_col_reset.clicked.connect(self._reset_columns)

        self.preview_mode.currentIndexChanged.connect(lambda: self._refresh_preview(resize=True))
        self.preview_limit.valueChanged.connect(lambda: self._refresh_preview(resize=False))

        self.operation_list.currentRowChanged.connect(self._update_operation_buttons)
        self.operation_list.itemDoubleClicked.connect(lambda _item: self._edit_operation())
        self.btn_demo_scenario.clicked.connect(self._apply_demo_scenario)
        self.btn_python_library.clicked.connect(lambda: self._manage_python_functions(self))
        self.btn_add_operation.menu().triggered.connect(self._operation_action)
        self.btn_edit_operation.clicked.connect(self._edit_operation)
        self.btn_remove_operation.clicked.connect(self._remove_operation)
        self.btn_op_up.clicked.connect(lambda: self._move_operation(-1))
        self.btn_op_down.clicked.connect(lambda: self._move_operation(1))
        self.btn_clear_operations.clicked.connect(self._clear_operations)

        delete_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self._delete_shortcut_pressed)
        self.delete_shortcut = delete_shortcut

    # ------------------------------------------------------------------
    # Startup / settings
    # ------------------------------------------------------------------

    def _restore_settings(self) -> None:
        geometry = self.settings.value("window/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        main_state = self.settings.value("window/main_splitter")
        if main_state:
            self.main_splitter.restoreState(main_state)
        preview_state = self.settings.value("window/preview_splitter")
        if preview_state:
            self.preview_splitter.restoreState(preview_state)

    def _save_settings(self) -> None:
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/main_splitter", self.main_splitter.saveState())
        self.settings.setValue("window/preview_splitter", self.preview_splitter.saveState())

    def closeEvent(self, event) -> None:
        self._save_settings()
        if self.loader is not None:
            self.loader.close()
        super().closeEvent(event)

    def _startup_load(self) -> None:
        if self.sample_path.exists():
            self.path_edit.setText(str(self.sample_path))
            self._load_csv(reset_operations=True, startup=True)
        else:
            self.preview_placeholder.setText("Откройте CSV-файл, чтобы начать работу.")
            self.statusBar().showMessage("Файл не выбран")

    # ------------------------------------------------------------------
    # Source loading
    # ------------------------------------------------------------------

    def _choose_file(self) -> None:
        start_dir = str(self.settings.value("io/last_csv_dir", ""))
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть CSV",
            start_dir,
            "CSV / TSV (*.csv *.tsv *.txt);;Все файлы (*)",
        )
        if not filename:
            return
        path = Path(filename)
        same_file = self.current_path is not None and path == self.current_path
        pending_preset = self._pending_preset is not None
        if self.operations and not same_file and not pending_preset:
            answer = QMessageBox.question(
                self,
                "Сменить файл?",
                "При открытии другого файла операции и настройки столбцов "
                "будут сброшены. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.path_edit.setText(str(path))
        self.settings.setValue("io/last_csv_dir", str(path.parent))
        self._load_csv(reset_operations=not same_file and not pending_preset)

    def _load_demo(self) -> None:
        if not self.sample_path.exists():
            QMessageBox.warning(
                self,
                "Демо-данные",
                f"Файл примера не найден:\n{self.sample_path}",
            )
            return
        self.path_edit.setText(str(self.sample_path))
        self.encoding_combo.setCurrentIndex(0)
        self.delimiter_combo.setCurrentIndex(0)
        self.chunk_spin.setValue(1_000)
        self.skip_spin.setValue(0)
        self.header_check.setChecked(True)
        self._load_csv(reset_operations=True, startup=True)

    def _load_csv(self, reset_operations: bool, startup: bool = False) -> bool:
        pending_preset = self._pending_preset
        path_text = self.path_edit.text().strip()
        if not path_text:
            QMessageBox.warning(self, "Нет файла", "Сначала выберите CSV-файл.")
            return False
        path = Path(path_text)
        encoding = self.encoding_combo.currentData() or AUTO
        delimiter = self.delimiter_combo.currentData() or AUTO
        if encoding == "custom" or delimiter == "custom":
            QMessageBox.warning(
                self,
                "Проверьте формат",
                "Выберите конкретную кодировку и разделитель.",
            )
            return False

        options = CsvOptions(
            path=path,
            encoding=encoding,
            delimiter=delimiter,
            has_header=self.header_check.isChecked(),
            skip_rows=self.skip_spin.value(),
            chunk_rows=self.chunk_spin.value(),
        )

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            loader = CsvChunkLoader(options)
            chunk = loader.start()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(
                self,
                "Не удалось открыть CSV",
                f"{exc}\n\nПроверьте кодировку, разделитель и параметры файла.",
            )
            self.source_info.setText(f"Ошибка загрузки: {exc}")
            return False
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

        old_loader = self.loader
        self.loader = loader
        if old_loader is not None:
            old_loader.close()
        self.current_path = path
        self.raw = chunk.reset_index(drop=True)
        if reset_operations:
            self.operations = []
            self.configs = []
        self._pending_preset = None
        self.settings.setValue("io/last_csv_dir", str(path.parent))
        self.path_edit.setText(str(path))
        self._config_timer.stop()
        self._reprocess()
        restore_preset = (
            pending_preset if (pending_preset is not None and not reset_operations) else None
        )
        if restore_preset is not None:
            if restore_preset.source.load_all:
                if self.loader is not None and not self.loader.exhausted:
                    self._load_all()
            elif restore_preset.source.loaded_rows > len(self.raw):
                self._load_until_rows(restore_preset.source.loaded_rows)
            self._apply_preview_settings(restore_preset)
        self._update_source_info()
        self._sync_source_buttons()
        if startup:
            self.statusBar().showMessage("Демонстрационные данные загружены")
        elif restore_preset is not None:
            self.statusBar().showMessage(
                f"Настройки применены: загружено {len(self.raw):,} строк".replace(",", " ")
            )
        else:
            self.statusBar().showMessage(f"Загружено {len(self.raw):,} строк".replace(",", " "))
        return True

    def _load_more(self) -> None:
        if self.loader is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            chunk = self.loader.next_chunk()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Ошибка загрузки", str(exc))
            return
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        if chunk is None or chunk.empty:
            self.statusBar().showMessage("Все строки файла уже загружены")
            self._update_source_info()
            self._sync_source_buttons()
            return
        self.raw = pd.concat([self.raw, chunk], ignore_index=True)
        self._reprocess()
        self._update_source_info()
        self._sync_source_buttons()
        self.statusBar().showMessage(
            f"Догружено {len(chunk):,} строк; всего {len(self.raw):,}".replace(",", " ")
        )

    def _load_all(self) -> None:
        if self.loader is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            remaining = self.loader.load_all()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Ошибка загрузки", str(exc))
            return
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        if remaining is not None and not remaining.empty:
            self.raw = pd.concat([self.raw, remaining], ignore_index=True)
        self._reprocess()
        self._update_source_info()
        self._sync_source_buttons()
        self.statusBar().showMessage(f"Загружены все строки: {len(self.raw):,}".replace(",", " "))

    def _load_until_rows(self, target_rows: int) -> None:
        """Load additional chunks until at least ``target_rows`` rows are loaded."""
        if self.loader is None or target_rows <= len(self.raw):
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        loaded_any = False
        try:
            while (
                self.loader is not None
                and not self.loader.exhausted
                and len(self.raw) < target_rows
            ):
                chunk = self.loader.next_chunk()
                if chunk is None or chunk.empty:
                    break
                self.raw = pd.concat([self.raw, chunk], ignore_index=True)
                loaded_any = True
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Ошибка загрузки", str(exc))
            return
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        if loaded_any:
            self._reprocess()
            self._update_source_info()
            self._sync_source_buttons()

    def _encoding_activated(self, _index: int) -> None:
        if self.encoding_combo.currentData() != "custom":
            return
        value, ok = QInputDialog.getText(
            self,
            "Другая кодировка",
            "Имя кодировки Python (например, cp866):",
            QLineEdit.EchoMode.Normal,
            "",
        )
        if not ok or not value.strip():
            self.encoding_combo.setCurrentIndex(0)
            return
        value = value.strip()
        try:
            codecs.lookup(value)
        except LookupError:
            QMessageBox.warning(self, "Кодировка", f"Неизвестная кодировка: {value}")
            self.encoding_combo.setCurrentIndex(0)
            return
        existing = self.encoding_combo.findData(value)
        if existing < 0:
            self.encoding_combo.insertItem(self.encoding_combo.count() - 1, f"Своя: {value}", value)
            existing = self.encoding_combo.findData(value)
        self.encoding_combo.setCurrentIndex(existing)

    def _delimiter_activated(self, _index: int) -> None:
        if self.delimiter_combo.currentData() != "custom":
            return
        value, ok = QInputDialog.getText(
            self,
            "Свой разделитель",
            "Введите один символ-разделитель (можно ввести \\t для табуляции):",
        )
        if not ok or value == "":
            self.delimiter_combo.setCurrentIndex(0)
            return
        value = value.replace("\\t", "\t")
        if len(value) != 1:
            QMessageBox.warning(
                self,
                "Разделитель",
                "Разделитель должен состоять ровно из одного символа.",
            )
            self.delimiter_combo.setCurrentIndex(0)
            return
        existing = self.delimiter_combo.findData(value)
        display = "Табуляция ⇥" if value == "\t" else f"Свой символ  {value}"
        if existing < 0:
            self.delimiter_combo.insertItem(self.delimiter_combo.count() - 1, display, value)
            existing = self.delimiter_combo.findData(value)
        self.delimiter_combo.setCurrentIndex(existing)

    # ------------------------------------------------------------------
    # Conversion settings (JSON)
    # ------------------------------------------------------------------

    @staticmethod
    def _select_combo_value(combo: QComboBox, value: str, *, delimiter: bool = False) -> None:
        value = value or AUTO
        if value == "custom":
            value = AUTO
        index = combo.findData(value)
        if index < 0:
            if delimiter:
                if value == "\t":
                    display = "Табуляция ⇥"
                elif value == " ":
                    display = "Пробел"
                else:
                    display = f"Свой символ  {value}"
            else:
                display = f"Своя: {value}"
            custom_index = combo.findData("custom")
            insert_at = custom_index if custom_index >= 0 else combo.count()
            combo.insertItem(insert_at, display, value)
            index = combo.findData(value)
        combo.setCurrentIndex(max(0, index))

    def _build_conversion_settings(self, compression: str | None = None) -> ConversionSettings:
        self._collect_configs_from_table()
        path_text = self.path_edit.text().strip()
        if path_text:
            try:
                path_text = str(Path(path_text).expanduser().absolute())
            except OSError:
                pass
        encoding = self.encoding_combo.currentData() or AUTO
        delimiter = self.delimiter_combo.currentData() or AUTO
        if encoding == "custom":
            encoding = AUTO
        if delimiter == "custom":
            delimiter = AUTO
        if compression is None:
            stored = self.settings.value("export/compression", "snappy")
            compression = (
                stored if isinstance(stored, str) and stored in COMPRESSION_VALUES else "snappy"
            )
        preview_mode = self.preview_mode.currentData() or "result"
        if preview_mode not in {"result", "processed", "raw"}:
            preview_mode = "result"
        return ConversionSettings(
            source=SourceSettings(
                file=path_text,
                encoding=str(encoding),
                delimiter=str(delimiter),
                has_header=self.header_check.isChecked(),
                skip_rows=self.skip_spin.value(),
                chunk_rows=self.chunk_spin.value(),
                loaded_rows=len(self.raw) if len(self.raw.columns) else 0,
                load_all=bool(self.loader is not None and self.loader.exhausted),
            ),
            operations=copy.deepcopy(self.operations),
            columns=[
                ColumnConfig(
                    source=config.source,
                    output=config.output,
                    dtype=config.dtype,
                    enabled=config.enabled,
                )
                for config in self.configs
            ],
            compression=str(compression),
            preview_mode=str(preview_mode),
            preview_limit=self.preview_limit.value(),
        )

    def _save_settings_to_file(self, path: Path, compression: str | None = None) -> Path:
        target = Path(path)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        save_settings_file(self._build_conversion_settings(compression), target)
        return target

    def _save_settings_dialog(self) -> None:
        source_dir = self.current_path.parent if self.current_path is not None else Path.home()
        last_dir = Path(self.settings.value("io/last_settings_dir", str(source_dir)))
        stem = self.current_path.stem if self.current_path else "dataset"
        default_path = last_dir / f"{stem}.settings.json"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить настройки конвертации",
            str(default_path),
            "Настройки JSON (*.json);;Все файлы (*)",
        )
        if not filename:
            return
        try:
            target = self._save_settings_to_file(Path(filename))
        except (SettingsError, OSError) as exc:
            QMessageBox.critical(
                self,
                "Не удалось сохранить настройки",
                str(exc),
            )
            return
        self.settings.setValue("io/last_settings_dir", str(target.parent))
        self.statusBar().showMessage(f"Настройки сохранены: {target}")
        QMessageBox.information(
            self,
            "Настройки сохранены",
            f"Файл настроек:\n{target}\n\n"
            f"Операций: {len(self.operations)}\n"
            f"Столбцов: {len(self.configs)}",
        )

    def _load_settings_dialog(self) -> None:
        start_dir = str(
            self.settings.value(
                "io/last_settings_dir",
                str(self.current_path.parent) if self.current_path else "",
            )
        )
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Загрузить настройки конвертации",
            start_dir,
            "Настройки JSON (*.json);;Все файлы (*)",
        )
        if not filename:
            return
        if self.operations and self._pending_preset is None:
            answer = QMessageBox.question(
                self,
                "Заменить настройки?",
                "Текущие операции и настройки столбцов будут заменены "
                "настройками из выбранного файла. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._load_settings_from_file(Path(filename))

    @staticmethod
    def _resolve_settings_source(settings: ConversionSettings, settings_path: Path) -> Path | None:
        raw = settings.source.file.strip()
        if not raw:
            return None
        source = Path(raw).expanduser()
        if not source.is_absolute():
            candidate = settings_path.parent / source
            if candidate.exists():
                source = candidate
        return source

    def _discard_current_source(self) -> None:
        self._config_timer.stop()
        if self.loader is not None:
            self.loader.close()
        self.loader = None
        self.current_path = None
        self.raw = pd.DataFrame()
        self.processed = pd.DataFrame()
        self.current_output = pd.DataFrame()
        self.warnings = []
        self.validation_errors = []
        self.pipeline_error = None
        self.operation_error_index = None
        self._pending_preset = None
        self._preview_stack_placeholder("Данные не загружены.")
        self.preview_info.setText("Нет данных")
        self._set_preview_notice(None, "warning")
        self._show_operation_error(None)
        self._set_export_enabled(False)
        self.file_name_badge.setText("CSV")
        self.file_name_badge.setToolTip("")

    def _apply_preview_settings(self, settings: ConversionSettings) -> None:
        self.preview_limit.blockSignals(True)
        self.preview_limit.setValue(
            max(
                self.preview_limit.minimum(),
                min(settings.preview_limit, self.preview_limit.maximum()),
            )
        )
        self.preview_limit.blockSignals(False)
        index = self.preview_mode.findData(settings.preview_mode)
        self.preview_mode.blockSignals(True)
        self.preview_mode.setCurrentIndex(index if index >= 0 else 0)
        self.preview_mode.blockSignals(False)
        self._refresh_preview(resize=True)

    def _enter_pending_preset(self, settings: ConversionSettings, reason: str) -> None:
        self._pending_preset = settings
        self._populate_columns_table()
        self._populate_operations()
        self._clear_output(reason)
        self._sync_source_buttons()
        self.source_info.setText(
            "Файл из настроек не найден. Нажмите «Обзор…» и выберите CSV — "
            "операции и столбцы будут применены автоматически."
        )

    def _load_settings_from_file(self, path: Path, show_message: bool = True) -> bool:
        path = Path(path)
        try:
            settings = load_settings_file(path)
        except SettingsError as exc:
            QMessageBox.critical(
                self,
                "Не удалось загрузить настройки",
                str(exc),
            )
            return False

        self._discard_current_source()
        source = self._resolve_settings_source(settings, path)
        if source is not None:
            settings.source.file = str(source)
        self.path_edit.setText(settings.source.file)
        self._select_combo_value(self.encoding_combo, settings.source.encoding)
        self._select_combo_value(self.delimiter_combo, settings.source.delimiter, delimiter=True)
        self.header_check.setChecked(bool(settings.source.has_header))
        self.skip_spin.setValue(
            max(self.skip_spin.minimum(), min(settings.source.skip_rows, self.skip_spin.maximum()))
        )
        self.chunk_spin.setValue(
            max(
                self.chunk_spin.minimum(),
                min(settings.source.chunk_rows, self.chunk_spin.maximum()),
            )
        )
        self.operations = list(settings.operations)
        self.configs = list(settings.columns)
        if settings.compression in COMPRESSION_VALUES:
            self.settings.setValue("export/compression", settings.compression)
        self._pending_preset = settings
        self._populate_columns_table()
        self._populate_operations()

        loaded = False
        if source is not None and source.is_file():
            loaded = self._load_csv(reset_operations=False)
        if loaded:
            self.settings.setValue("io/last_settings_dir", str(path.parent))
            self.statusBar().showMessage(f"Настройки загружены: {path.name}")
            if self.pipeline_error:
                QMessageBox.warning(
                    self,
                    "Настройки загружены с замечаниями",
                    "Настройки загружены, но при обработке данных возникла ошибка:\n\n"
                    + self.pipeline_error,
                )
            return True

        if source is None:
            reason = "В настройках не указан исходный CSV-файл."
        elif not source.is_file():
            reason = f"Файл из настроек не найден: {source}"
        else:
            reason = f"Не удалось загрузить CSV из настроек: {source}"
        self._enter_pending_preset(settings, reason)
        self.settings.setValue("io/last_settings_dir", str(path.parent))
        if show_message:
            QMessageBox.information(
                self,
                "Настройки загружены",
                reason + "\n\nОперации и настройки столбцов сохранены. Выберите CSV-файл "
                "кнопкой «Обзор…» или «Открыть CSV» — они будут применены автоматически.",
            )
        return False

    @staticmethod
    def _default_library_path() -> Path:
        override = os.environ.get("CSV_PARQUET_LIBRARY_PATH", "").strip()
        if override:
            return Path(override).expanduser()
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        base = Path(location) if location else Path.home() / ".csv_parquet_converter"
        return base / "python_functions.json"

    def _load_user_functions(self) -> None:
        self.user_functions = []
        self._library_load_error = None
        if not self._library_path.is_file():
            return
        try:
            self.user_functions = load_library_file(self._library_path)
        except FunctionLibraryError as exc:
            self._library_load_error = str(exc)

    def _update_user_functions(self, functions: list[UserFunction]) -> None:
        self.user_functions = list(functions)
        try:
            save_library_file(self.user_functions, self._library_path)
        except FunctionLibraryError as exc:
            QMessageBox.critical(
                self,
                "Не удалось сохранить библиотеку функций",
                str(exc),
            )
        self._update_python_library_button()

    def _update_python_library_button(self) -> None:
        count = len(self.user_functions)
        self.btn_python_library.setText(f"Python-функции ({count})" if count else "Python-функции")

    def _manage_python_functions(self, parent: QWidget | None = None) -> list[UserFunction]:
        dialog_parent = parent if parent is not None else self
        if self._library_load_error:
            QMessageBox.warning(
                dialog_parent,
                "Библиотека Python-функций",
                "Не удалось прочитать файл библиотеки функций:\n"
                f"{self._library_load_error}\n\n"
                "Библиотека будет создана заново при следующем сохранении.",
            )
            self._library_load_error = None
        dialog = PythonFunctionLibraryDialog(
            list(self.user_functions),
            self._library_path,
            self._update_user_functions,
            dialog_parent,
            data_frame=self.raw,
        )
        dialog.exec()
        self._update_python_library_button()
        self.statusBar().showMessage(
            f"Библиотека Python-функций: {len(self.user_functions)} функций"
        )
        return list(self.user_functions)

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "О программе",
            "<h3>CSV → Parquet · Конструктор данных</h3>"
            "<p>Версия 1.4</p>"
            "<p>Интерактивная подготовка CSV и экспорт в Parquet: выбор части файла, "
            "схема столбцов, типы данных, фильтры, очистка символов и последовательностей, "
            "преобразования и Python-функции для столбцов, разделение и объединение.</p>"
            "<p>Собственные Python-функции можно создавать, проверять на примерах и "
            "хранить в библиотеке для повторного использования.</p>"
            "<p>Настройки конвертации сохраняются и загружаются в формате JSON, "
            "а также могут сохраняться рядом с итоговым Parquet-файлом.</p>"
            "<p>Стек: Python, PySide6, pandas, pyarrow.</p>",
        )

    def _update_source_info(self) -> None:
        if self.loader is None:
            self.source_info.setText("Файл не выбран.")
            return
        encoding = self.loader.resolved_encoding or "—"
        delimiter = self.loader.resolved_delimiter or "—"
        delimiter_display = (
            "Tab" if delimiter == "\t" else "пробел" if delimiter == " " else delimiter
        )
        exhausted = (
            " · все строки загружены" if self.loader.exhausted else " · загружена часть файла"
        )
        self.source_info.setText(
            f"Определено: {encoding} · разделитель «{delimiter_display}»"
            f" · загружено {len(self.raw):,} строк{exhausted}".replace(",", " ")
        )
        self.file_name_badge.setText(self.current_path.name if self.current_path else "CSV")
        self.file_name_badge.setToolTip(str(self.current_path or ""))

    def _sync_source_buttons(self) -> None:
        path_text = self.path_edit.text().strip()
        self.btn_load.setEnabled(bool(path_text) and Path(path_text).is_file())
        has_loader = self.loader is not None
        self.btn_more.setEnabled(has_loader and not self.loader.exhausted)
        self.btn_all.setEnabled(has_loader and not self.loader.exhausted)
        self.btn_add_operation.setEnabled(bool(self.raw.columns.tolist()))
        self.btn_demo_scenario.setEnabled(bool(self.raw.columns.tolist()))

    def _set_export_enabled(self, enabled: bool) -> None:
        self.btn_export.setEnabled(enabled)
        if hasattr(self, "act_export"):
            self.act_export.setEnabled(enabled)

    # ------------------------------------------------------------------
    # Pipeline refresh
    # ------------------------------------------------------------------

    def _reprocess(self) -> None:
        self._config_timer.stop()
        self._collect_configs_from_table()
        if self.raw is None or len(self.raw.columns) == 0:
            self.pipeline_error = None
            self.operation_error_index = None
            self.processed = pd.DataFrame()
            self.configs = []
            self._populate_columns_table()
            self._populate_operations()
            self._clear_output("В файле не найдено столбцов.")
            self._sync_source_buttons()
            return
        self.operation_error_index = None
        try:
            processed = apply_operations(self.raw, self.operations)
        except OperationError as exc:
            self.pipeline_error = str(exc)
            match = re.search(r"Операция (\d+)", str(exc))
            self.operation_error_index = max(0, int(match.group(1)) - 1) if match else None
            self.processed = pd.DataFrame()
            self.current_output = pd.DataFrame()
            self.warnings = []
            self.validation_errors = []
            self._populate_operations()
            self._update_operation_buttons()
            self._show_operation_error(str(exc))
            self._preview_stack_placeholder("Исправьте ошибку в операциях обработки.")
            self.preview_info.setText("Предпросмотр недоступен")
            self._set_preview_notice(str(exc), "error")
            self._set_export_enabled(False)
            self._update_state_labels()
            self._sync_source_buttons()
            return

        self.pipeline_error = None
        self.operation_error_index = None
        self._show_operation_error(None)
        self.processed = processed
        self._sync_configs(processed.columns)
        self._populate_columns_table()
        self._populate_operations()
        self._project_output()
        self._update_state_labels()
        self._sync_source_buttons()

    def _sync_configs(self, columns: Sequence[str]) -> None:
        existing = {config.source: config for config in self.configs}
        previous_sources = [config.source for config in self.configs]
        if len(previous_sources) == len(columns) and set(previous_sources) == set(columns):
            # The schema did not change (for example, a filter was added):
            # keep the user's custom column order.
            column_set = set(columns)
            self.configs = [config for config in self.configs if config.source in column_set]
            return
        # A split/merge changed the schema. Follow the new operation order while
        # preserving all settings that still apply to existing columns.
        self.configs = [
            existing.get(column, ColumnConfig(source=column, output=column)) for column in columns
        ]

    def _project_output(self) -> None:
        if self.pipeline_error:
            return
        if self._pending_preset is not None and len(self.processed.columns) == 0:
            # Settings are loaded, but the CSV file has not been chosen yet.
            self._collect_configs_from_table()
            self._update_state_labels()
            return
        self._collect_configs_from_table()
        self.validation_errors = validate_configs(self.configs)
        if self.validation_errors:
            self.current_output = pd.DataFrame()
            self.warnings = []
            self._refresh_preview(resize=False)
            self._show_config_errors()
            self._set_export_enabled(False)
            self._update_state_labels()
            return
        try:
            output, warnings = project_columns(self.processed, self.configs)
        except Exception as exc:
            self.current_output = pd.DataFrame()
            self.warnings = []
            self._set_preview_notice(str(exc), "error")
            self.preview_info.setText("Предпросмотр недоступен")
            self._set_export_enabled(False)
            return
        self.current_output = output
        self.warnings = warnings
        self._set_export_enabled(len(output.columns) > 0)
        self._refresh_preview(resize=False)
        self._show_config_errors()
        self._update_state_labels()

    def _clear_output(self, message: str) -> None:
        self.processed = pd.DataFrame()
        self.current_output = pd.DataFrame()
        self.warnings = []
        self.validation_errors = [message]
        self._preview_stack_placeholder(message)
        self.preview_info.setText("Нет данных")
        self._set_preview_notice(message, "error")
        self._show_operation_error(None)
        self._set_export_enabled(False)
        self._update_state_labels()

    def _show_config_errors(self) -> None:
        if self.validation_errors:
            self._set_preview_notice(
                "Проверьте настройки столбцов: " + " ".join(self.validation_errors),
                "error",
            )
        elif self.warnings:
            first = " ".join(warning.message() for warning in self.warnings[:2])
            suffix = (
                f" Ещё предупреждений: {len(self.warnings) - 2}." if len(self.warnings) > 2 else ""
            )
            self._set_preview_notice(
                f"Предупреждения преобразования типов: {first}{suffix}",
                "warning",
            )
        else:
            self._set_preview_notice(None, "warning")

    def _set_preview_notice(self, text: str | None, state: str) -> None:
        if not text:
            self.preview_notice.hide()
            return
        self.preview_notice.setObjectName("ErrorLabel" if state == "error" else "WarningLabel")
        self.preview_notice.setText(text)
        self.preview_notice.style().unpolish(self.preview_notice)
        self.preview_notice.style().polish(self.preview_notice)
        self.preview_notice.show()

    def _show_operation_error(self, text: str | None) -> None:
        if not text:
            self.operation_error.hide()
            return
        self.operation_error.setText(text)
        self.operation_error.show()

    # ------------------------------------------------------------------
    # Columns table
    # ------------------------------------------------------------------

    def _populate_columns_table(self) -> None:
        self._populating_columns = True
        try:
            self.column_table.blockSignals(True)
            self.column_table.setRowCount(len(self.configs))
            for row, config in enumerate(self.configs):
                check = QTableWidgetItem()
                check.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                check.setCheckState(
                    Qt.CheckState.Checked if config.enabled else Qt.CheckState.Unchecked
                )
                check.setToolTip("Включить столбец в итоговый файл")
                self.column_table.setItem(row, 0, check)

                source = QTableWidgetItem(config.source)
                source.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                source.setToolTip(config.source)
                self.column_table.setItem(row, 1, source)

                output = QTableWidgetItem(config.output)
                output.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
                output.setToolTip("Новое имя столбца в Parquet")
                self.column_table.setItem(row, 2, output)

                combo = QComboBox()
                for label, value in TYPE_OPTIONS:
                    combo.addItem(label, value)
                index = combo.findData(config.dtype)
                combo.setCurrentIndex(max(0, index))
                combo.setFrame(False)
                combo.setCursor(Qt.CursorShape.PointingHandCursor)
                combo.setStyleSheet(
                    "QComboBox { background: transparent; border: none; "
                    "padding: 2px 4px; } "
                    "QComboBox:hover { background: #f2f7ff; "
                    "border: 1px solid #dbe6f5; border-radius: 5px; }"
                )
                combo.currentIndexChanged.connect(
                    lambda _index, cfg=config, widget=combo: self._type_changed(cfg, widget)
                )
                self.column_table.setCellWidget(row, 3, combo)
                self.column_table.setRowHeight(row, 36)
            self.column_table.setVerticalHeaderLabels(
                [str(i + 1) for i in range(len(self.configs))]
            )
            if self.configs and self.column_table.currentRow() < 0:
                self.column_table.setCurrentCell(0, 0)
        finally:
            self.column_table.blockSignals(False)
            self._populating_columns = False
        self._update_column_buttons()
        self._update_columns_info()

    def _collect_configs_from_table(self) -> None:
        if self._populating_columns:
            return
        if self.column_table.rowCount() != len(self.configs):
            return
        for row, config in enumerate(self.configs):
            check = self.column_table.item(row, 0)
            output = self.column_table.item(row, 2)
            combo = self.column_table.cellWidget(row, 3)
            if check is not None:
                config.enabled = check.checkState() == Qt.CheckState.Checked
            if output is not None:
                config.output = output.text()
            if isinstance(combo, QComboBox):
                config.dtype = combo.currentData() or "string"

    def _column_item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating_columns:
            return
        if item.column() in (0, 2):
            self._config_timer.start()

    def _type_changed(self, config: ColumnConfig, combo: QComboBox) -> None:
        if self._populating_columns:
            return
        config.dtype = combo.currentData() or "string"
        self._config_timer.start()

    def _apply_config_edits(self) -> None:
        if self.pipeline_error:
            return
        self._collect_configs_from_table()
        self._project_output()

    def _update_columns_info(self) -> None:
        total = len(self.configs)
        enabled = sum(1 for config in self.configs if config.enabled)
        self.selected_badge.setText(f"{enabled} из {total}")
        if total:
            self.columns_info.setText(
                "Выбрано столбцов: "
                f"{enabled} из {total}. Перемещайте строки кнопками «Выше» / «Ниже»."
            )
        else:
            self.columns_info.setText("Данные ещё не загружены.")
        self.btn_col_up.setEnabled(self.column_table.currentRow() > 0)
        self.btn_col_down.setEnabled(
            0 <= self.column_table.currentRow() < self.column_table.rowCount() - 1
        )
        self.btn_col_reset.setEnabled(bool(self.configs))
        self.btn_select_all.setEnabled(bool(self.configs))
        self.btn_select_none.setEnabled(bool(self.configs))

    def _update_column_buttons(self, *_args) -> None:
        self._update_columns_info()

    def _set_all_columns(self, enabled: bool) -> None:
        if not self.configs:
            return
        self._populating_columns = True
        try:
            self.column_table.blockSignals(True)
            for row in range(self.column_table.rowCount()):
                item = self.column_table.item(row, 0)
                if item is not None:
                    item.setCheckState(
                        Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked
                    )
        finally:
            self.column_table.blockSignals(False)
            self._populating_columns = False
        for config in self.configs:
            config.enabled = enabled
        self._project_output()

    def _move_column(self, direction: int) -> None:
        row = self.column_table.currentRow()
        if row < 0:
            return
        new_row = row + direction
        if not 0 <= new_row < len(self.configs):
            return
        self._collect_configs_from_table()
        self.configs[row], self.configs[new_row] = (
            self.configs[new_row],
            self.configs[row],
        )
        self._populate_columns_table()
        self.column_table.setCurrentCell(new_row, 0)
        self._project_output()

    def _reset_columns(self) -> None:
        if not self.configs:
            return
        if len(self.processed.columns) == 0:
            QMessageBox.information(
                self,
                "Нет загруженных данных",
                "Сначала загрузите CSV-файл, затем настройки столбцов можно будет сбросить.",
            )
            return
        if self.pipeline_error:
            QMessageBox.warning(
                self,
                "Сначала исправьте операции",
                "Настройки столбцов нельзя сбросить, пока есть ошибка обработки.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Сбросить настройки столбцов?",
            "Имена, типы, порядок и видимость столбцов будут сброшены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.configs = [
            ColumnConfig(source=column, output=column) for column in self.processed.columns
        ]
        self._populate_columns_table()
        self._project_output()

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------

    def _preview_frame(self) -> pd.DataFrame | None:
        mode = self.preview_mode.currentData()
        if mode == "raw":
            return self.raw if self.raw is not None else pd.DataFrame()
        if mode == "processed":
            return self.processed
        return self.current_output

    def _refresh_preview(self, resize: bool = False) -> None:
        if self.pipeline_error:
            return
        frame = self._preview_frame()
        if frame is None or len(frame.columns) == 0:
            self._preview_stack_placeholder(
                "Нет данных для отображения. Проверьте настройки столбцов."
            )
            self.preview_info.setText("Нет данных")
            self._update_state_labels()
            return
        limit = self.preview_limit.value()
        visible = frame.head(limit).copy()
        self.preview_model.set_frame(visible)
        self.preview_stack.setCurrentIndex(1)
        mode_label = {
            "raw": "исходных",
            "processed": "после обработки",
            "result": "итоговых",
        }.get(self.preview_mode.currentData(), "")
        shown = len(visible)
        total = len(frame)
        if shown < total:
            count_text = f"Показано {shown:,} из {total:,} строк".replace(",", " ")
        else:
            count_text = f"{total:,} строк".replace(",", " ")
        self.preview_info.setText(
            f"{count_text} · {len(frame.columns)} столбцов · режим: {mode_label}"
        )
        if resize:
            QTimer.singleShot(0, self._resize_preview_columns)
        self._update_state_labels()

    def _resize_preview_columns(self) -> None:
        if self.preview_model.columnCount() == 0:
            return
        self.preview_table.resizeColumnsToContents()
        for column in range(self.preview_model.columnCount()):
            width = self.preview_table.columnWidth(column)
            self.preview_table.setColumnWidth(column, max(95, min(width, 280)))

    def _preview_stack_placeholder(self, text: str) -> None:
        self.preview_placeholder.setText(text)
        self.preview_stack.setCurrentIndex(0)
        self.preview_model.set_frame(pd.DataFrame())

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------

    def _available_columns(self) -> list[str]:
        if self.pipeline_error:
            return list(self.raw.columns)
        if len(self.processed.columns):
            return list(self.processed.columns)
        return list(self.raw.columns)

    def _operation_action(self, action) -> None:
        if action is self.act_add_filter:
            self._add_operation("filter")
        elif action is self.act_add_prefix:
            self._add_operation("prefix")
        elif action is self.act_add_clean:
            self._add_operation("clean")
        elif action is self.act_add_python:
            self._add_operation("python")
        elif action is self.act_add_replace:
            self._add_operation("replace")
        elif action is self.act_add_trim:
            self._add_operation("trim")
        elif action is self.act_add_split:
            self._add_operation("split")
        elif action is self.act_add_merge:
            self._add_operation("merge")

    def _create_dialog(
        self,
        kind: str,
        columns: Sequence[str],
        operation: Operation | None = None,
    ):
        if kind == "filter":
            return FilterDialog(
                columns,
                operation if isinstance(operation, FilterOperation) else None,
                self,
            )
        if kind == "prefix":
            return PrefixSuffixDialog(
                columns,
                operation if isinstance(operation, PrefixSuffixOperation) else None,
                self,
            )
        if kind == "clean":
            return CleanDialog(
                columns,
                operation if isinstance(operation, CleanOperation) else None,
                self,
            )
        if kind == "python":
            return PythonFunctionDialog(
                columns,
                operation if isinstance(operation, PythonFunctionOperation) else None,
                self,
                user_functions=self.user_functions,
                manage_functions=self._manage_python_functions,
            )
        if kind == "replace":
            return ReplaceDialog(
                columns,
                operation if isinstance(operation, ReplaceOperation) else None,
                self,
            )
        if kind == "trim":
            return TrimDialog(
                columns,
                operation if isinstance(operation, TrimOperation) else None,
                self,
            )
        if kind == "split":
            return SplitDialog(
                columns,
                operation if isinstance(operation, SplitOperation) else None,
                self,
            )
        if kind == "merge":
            return MergeDialog(
                columns,
                operation if isinstance(operation, MergeOperation) else None,
                self,
            )
        raise ValueError(f"Unknown operation kind: {kind}")

    def _add_operation(self, kind: str) -> None:
        columns = self._available_columns()
        if not columns:
            QMessageBox.information(
                self,
                "Нет столбцов",
                "Сначала загрузите CSV-файл.",
            )
            return
        dialog = self._create_dialog(kind, columns)
        if dialog.exec() == dialog.DialogCode.Accepted and dialog.operation is not None:
            self.operations.append(dialog.operation)
            self._reprocess()
            self.operation_list.setCurrentRow(len(self.operations) - 1)
            self.statusBar().showMessage(f"Операция добавлена: {dialog.operation.summary()}")

    def _columns_before(self, index: int) -> list[str]:
        try:
            before = apply_operations(self.raw, self.operations[:index])
            return list(before.columns)
        except Exception:
            return self._available_columns()

    def _edit_operation(self) -> None:
        if not self.raw.columns.tolist():
            return
        row = self.operation_list.currentRow()
        if not 0 <= row < len(self.operations):
            return
        operation = self.operations[row]
        dialog = self._create_dialog(
            operation.kind,
            self._columns_before(row),
            operation,
        )
        if dialog.exec() == dialog.DialogCode.Accepted and dialog.operation is not None:
            self.operations[row] = dialog.operation
            self._reprocess()
            self.operation_list.setCurrentRow(row)
            self.statusBar().showMessage(f"Операция изменена: {dialog.operation.summary()}")

    def _remove_operation(self) -> None:
        if not self.raw.columns.tolist():
            return
        row = self.operation_list.currentRow()
        if not 0 <= row < len(self.operations):
            return
        del self.operations[row]
        self._reprocess()
        if self.operations:
            self.operation_list.setCurrentRow(min(row, len(self.operations) - 1))
        self.statusBar().showMessage("Операция удалена")

    def _move_operation(self, direction: int) -> None:
        if not self.raw.columns.tolist():
            return
        row = self.operation_list.currentRow()
        if row < 0:
            return
        new_row = row + direction
        if not 0 <= new_row < len(self.operations):
            return
        self.operations[row], self.operations[new_row] = (
            self.operations[new_row],
            self.operations[row],
        )
        self._reprocess()
        self.operation_list.setCurrentRow(new_row)
        self.statusBar().showMessage("Порядок операций изменён")

    def _clear_operations(self) -> None:
        if not self.operations or not self.raw.columns.tolist():
            return
        answer = QMessageBox.question(
            self,
            "Очистить операции?",
            "Все фильтры и преобразования будут удалены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.operations = []
        self._reprocess()
        self.statusBar().showMessage("Все операции удалены")

    def _apply_demo_scenario(self) -> None:
        required = {"id", "city", "street", "phone", "full_name", "birth_date", "active"}
        missing = sorted(required - set(self.raw.columns))
        if missing:
            QMessageBox.information(
                self,
                "Демо-сценарий",
                "Для примера нужны столбцы: id, city, street, phone, full_name, "
                "birth_date, active.\n\nЗагрузите встроенный набор «Демо-данные» "
                "или откройте CSV с этими столбцами.",
            )
            return
        if self.operations:
            answer = QMessageBox.question(
                self,
                "Заменить операции?",
                "Текущие операции и настройки столбцов будут заменены "
                "демонстрационным сценарием. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        self.operations = [
            FilterOperation("street", "not_empty"),
            CleanOperation("street", "remove_sequences", "ул. ", case_sensitive=False),
            SplitOperation(
                "full_name",
                "delimiter",
                " ",
                ("surname", "first_name", "patronymic"),
                keep_source=False,
            ),
            MergeOperation(("city", "street"), ", ", "address"),
            CleanOperation("phone", "digits"),
        ]
        self.configs = []
        self._reprocess()

        preferred_order = [
            "id",
            "address",
            "phone",
            "surname",
            "first_name",
            "patronymic",
            "birth_date",
            "active",
            "district",
            "house",
            "apartment",
            "comment",
        ]
        order_index = {name: index for index, name in enumerate(preferred_order)}
        self.configs.sort(key=lambda config: order_index.get(config.source, len(order_index)))

        rename = {
            "address": "Адрес",
            "phone": "Телефон",
            "surname": "Фамилия",
            "first_name": "Имя",
            "patronymic": "Отчество",
            "birth_date": "Дата рождения",
            "active": "Активен",
        }
        types = {
            "id": "int64",
            "apartment": "int64",
            "phone": "int64",
            "birth_date": "date",
            "active": "bool",
        }
        for config in self.configs:
            if config.source in rename:
                config.output = rename[config.source]
            if config.source in types:
                config.dtype = types[config.source]
        self._populate_columns_table()
        self._project_output()
        self.preview_mode.setCurrentIndex(0)
        self.statusBar().showMessage(
            "Демонстрационный сценарий применён: 5 операций, телефон очищен до целого"
        )

    def _delete_shortcut_pressed(self) -> None:
        if self.operation_list.hasFocus():
            self._remove_operation()

    def _populate_operations(self) -> None:
        current = self.operation_list.currentRow()
        self.operation_list.blockSignals(True)
        self.operation_list.clear()
        for index, operation in enumerate(self.operations):
            item = QListWidgetItem(f"{index + 1:02d}   {operation.summary()}")
            item.setToolTip(operation.summary() + "\n\nДважды щёлкните, чтобы изменить операцию.")
            item.setData(Qt.ItemDataRole.UserRole, operation)
            if self.operation_error_index == index:
                item.setForeground(QBrush(QColor("#b91c1c")))
                item.setToolTip(item.toolTip() + "\nОшибка применения операции.")
            self.operation_list.addItem(item)
        if 0 <= current < self.operation_list.count():
            self.operation_list.setCurrentRow(current)
        self.operation_list.blockSignals(False)
        self.operations_hint.setVisible(not self.operations)
        self.operation_list.setVisible(bool(self.operations))
        self._update_operation_buttons()

    def _update_operation_buttons(self, *_args) -> None:
        row = self.operation_list.currentRow()
        has_selection = 0 <= row < len(self.operations)
        has_data = bool(self.raw.columns.tolist())
        self.btn_edit_operation.setEnabled(has_selection and has_data)
        self.btn_remove_operation.setEnabled(has_selection and has_data)
        self.btn_op_up.setEnabled(has_selection and has_data and row > 0)
        self.btn_op_down.setEnabled(has_selection and has_data and row < len(self.operations) - 1)
        self.btn_clear_operations.setEnabled(bool(self.operations) and has_data)

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def _export_parquet(self) -> None:
        if self.raw is None or len(self.raw.columns) == 0:
            return
        self._config_timer.stop()
        self._apply_config_edits()
        if self.pipeline_error:
            QMessageBox.warning(
                self,
                "Ошибка обработки",
                "Сначала исправьте ошибку в операциях:\n\n" + self.pipeline_error,
            )
            return
        if self.validation_errors:
            QMessageBox.warning(
                self,
                "Проверьте столбцы",
                "\n".join(self.validation_errors),
            )
            return
        if self.current_output is None or len(self.current_output.columns) == 0:
            QMessageBox.warning(
                self,
                "Нет данных",
                "Не выбран ни один столбец для экспорта.",
            )
            return

        source_dir = self.current_path.parent if self.current_path is not None else Path.home()
        default_dir = Path(self.settings.value("io/last_export_dir", str(source_dir)))
        stem = self.current_path.stem if self.current_path else "dataset"
        default_path = default_dir / f"{stem}_converted.parquet"
        stored_compression = self.settings.value("export/compression", "snappy")
        compression = (
            stored_compression
            if isinstance(stored_compression, str) and stored_compression in COMPRESSION_VALUES
            else "snappy"
        )
        stored_save_json = self.settings.value("export/save_settings_json", True)
        if isinstance(stored_save_json, bool):
            save_json_default = stored_save_json
        else:
            save_json_default = str(stored_save_json).strip().lower() in {"1", "true", "yes"}

        dialog = ExportDialog(
            default_path=default_path,
            row_count=len(self.current_output),
            column_count=len(self.current_output.columns),
            warnings=self.warnings,
            initial_compression=compression,
            fully_loaded=self.loader.exhausted if self.loader is not None else True,
            initial_save_settings=save_json_default,
            parent=self,
        )
        if dialog.exec() != dialog.DialogCode.Accepted or dialog.path is None:
            return

        metadata = {
            "source_file": str(self.current_path or ""),
            "source_encoding": self.loader.resolved_encoding if self.loader else "",
            "source_delimiter": self.loader.resolved_delimiter if self.loader else "",
            "loaded_rows": str(len(self.raw)),
            "operations": " | ".join(op.summary() for op in self.operations),
            "created_by": "CSV to Parquet Converter / PySide6",
        }
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            write_parquet(
                self.current_output,
                self.configs,
                dialog.path,
                compression=dialog.compression,
                metadata=metadata,
            )
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(
                self,
                "Не удалось сохранить Parquet",
                f"{exc}\n\nУбедитесь, что установлен пакет pyarrow.",
            )
            return
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

        self.settings.setValue("io/last_export_dir", str(dialog.path.parent))
        self.settings.setValue("export/compression", dialog.compression)

        save_json = bool(getattr(dialog, "save_settings", False))
        settings_saved_path: Path | None = None
        settings_error: str | None = None
        if save_json:
            settings_path = getattr(dialog, "settings_path", None) or dialog.path.with_suffix(
                ".settings.json"
            )
            try:
                settings_saved_path = self._save_settings_to_file(
                    settings_path, compression=dialog.compression
                )
            except Exception as exc:  # keep the already written Parquet file
                settings_error = str(exc)
        self.settings.setValue("export/save_settings_json", save_json)

        self.statusBar().showMessage(f"Сохранено: {dialog.path}")
        size = dialog.path.stat().st_size if dialog.path.exists() else 0
        size_text = f"{size / 1024:.1f} КБ" if size < 1024**2 else f"{size / 1024**2:.2f} МБ"
        row_count_text = f"{len(self.current_output):,}".replace(",", " ")
        json_line = ""
        if settings_saved_path is not None:
            json_line = f"\nНастройки JSON: {settings_saved_path}"
        elif settings_error is not None:
            json_line = f"\n\nНастройки JSON сохранить не удалось:\n{settings_error}"
        QMessageBox.information(
            self,
            "Экспорт завершён",
            f"Файл сохранён:\n{dialog.path}\n\n"
            f"Строк: {row_count_text}\n"
            f"Столбцов: {len(self.current_output.columns)}\n"
            f"Размер: {size_text}"
            f"{json_line}",
        )

    # ------------------------------------------------------------------
    # State labels
    # ------------------------------------------------------------------

    def _update_state_labels(self) -> None:
        rows = len(self.raw) if self.raw is not None else 0
        columns = len(self.raw.columns) if self.raw is not None else 0
        if rows or columns:
            self.dataset_badge.setText(f"{rows:,} строк · {columns} столбцов".replace(",", " "))
        elif self._pending_preset is not None:
            self.dataset_badge.setText("Файл не найден · настройки загружены")
        else:
            self.dataset_badge.setText("Данные не загружены")
        self._update_columns_info()
