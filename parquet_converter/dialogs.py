"""Operation and export dialogs for the CSV → Parquet application."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .core import (
    CLEAN_MODES,
    CLEAN_VALUE_REQUIRED,
    COMPRESSION_OPTIONS,
    FILTER_OPERATORS,
    FILTERS_WITHOUT_VALUE,
    PREFIX_MODES,
    SPLIT_MODES,
    CastWarning,
    CleanOperation,
    FilterOperation,
    MergeOperation,
    Operation,
    PrefixSuffixOperation,
    PythonFunctionOperation,
    ReplaceOperation,
    SplitOperation,
    TrimOperation,
    compile_transform,
    validate_transform_code,
)
from .python_functions import (
    UserFunction,
)
from .transforms import (
    DEFAULT_PYTHON_FUNCTION,
    PYTHON_FUNCTION_PRESETS,
)


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _make_buttons(dialog: QDialog, ok_text: str, ok_property: str = "primary") -> QDialogButtonBox:
    box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
    )
    cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
    confirm = box.button(QDialogButtonBox.StandardButton.Ok)
    cancel.setText("Отмена")
    confirm.setText(ok_text)
    confirm.setProperty(ok_property, True)
    _repolish(confirm)
    box.rejected.connect(dialog.reject)
    box.accepted.connect(dialog.accept)
    return box


def _section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("SectionTitle")
    return label


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Muted")
    label.setWordWrap(True)
    return label


def _columns_combo(columns: Sequence[str], current: str | None = None) -> QComboBox:
    combo = QComboBox()
    combo.addItems(list(columns))
    if current and current in columns:
        combo.setCurrentText(current)
    return combo


class BaseOperationDialog(QDialog):
    def __init__(
        self,
        title: str,
        subtitle: str,
        columns: Sequence[str],
        operation: Operation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setModal(True)
        self.setMinimumWidth(500)
        self.operation: Operation | None = None
        self._columns = list(columns)
        self._existing = operation
        self._ok_text = "Сохранить" if operation else "Добавить"

        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(20, 18, 20, 16)
        self.root.setSpacing(12)
        self.root.addWidget(_section_label(title))
        self.root.addWidget(_hint(subtitle))

        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(0, 2, 0, 0)
        self.form.setHorizontalSpacing(14)
        self.form.setVerticalSpacing(10)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.root.addWidget(self.form_host)
        self.root.addStretch(1)
        self.root.addWidget(_make_buttons(self, self._ok_text))

    def accept(self) -> None:
        try:
            operation = self.build_operation()
        except ValueError as exc:
            QMessageBox.warning(self, "Проверьте параметры", str(exc))
            return
        self.operation = operation
        super().accept()

    def build_operation(self) -> Operation:
        raise NotImplementedError

    @staticmethod
    def _require(value: str, message: str) -> str:
        if not value.strip():
            raise ValueError(message)
        return value

    def _column(self) -> str:
        column = self.form_column.currentText() if hasattr(self, "form_column") else ""
        if not column:
            raise ValueError("Выберите столбец.")
        return column


class FilterDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: FilterOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Фильтр строк",
            "Оставьте только строки, которые подходят под выбранное условие. "
            "Фильтр применяется в общем порядке операций.",
            columns,
            operation,
            parent,
        )
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.operator = QComboBox()
        for label, value in FILTER_OPERATORS:
            self.operator.addItem(label, value)
        if operation:
            index = self.operator.findData(operation.operator)
            if index >= 0:
                self.operator.setCurrentIndex(index)

        self.value = QLineEdit()
        self.value.setPlaceholderText("Значение для сравнения")
        self.case_sensitive = QCheckBox("Учитывать регистр")
        self.case_sensitive.setChecked(operation.case_sensitive if operation else False)

        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Условие", self.operator)
        self.form.addRow("Значение", self.value)
        self.form.addRow("", self.case_sensitive)

        if operation and operation.operator not in FILTERS_WITHOUT_VALUE:
            self.value.setText(operation.value)

        self.operator.currentIndexChanged.connect(self._sync_operator)
        self._sync_operator()

    def _sync_operator(self) -> None:
        operator = self.operator.currentData()
        no_value = operator in FILTERS_WITHOUT_VALUE
        self.value.setEnabled(not no_value)
        self.value.setPlaceholderText(
            "Например: 100" if operator in ("gt", "lt") else "Значение для сравнения"
        )
        self.case_sensitive.setEnabled(not no_value and operator not in ("gt", "lt"))

    def build_operation(self) -> FilterOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        operator = self.operator.currentData()
        value = self.value.text()
        if operator not in FILTERS_WITHOUT_VALUE and not value:
            raise ValueError("Введите значение для выбранного условия.")
        if operator in ("gt", "lt"):
            try:
                float(value.replace(" ", "").replace(",", "."))
            except ValueError as exc:
                raise ValueError("Для числового условия введите число.") from exc
        return FilterOperation(
            column=column,
            operator=operator,
            value=value,
            case_sensitive=self.case_sensitive.isChecked(),
        )


class PrefixSuffixDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: PrefixSuffixOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Префикс и суффикс",
            "Добавьте или удалите часть текста в выбранном столбце. Пустые значения не изменяются.",
            columns,
            operation,
            parent,
        )
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.mode = QComboBox()
        for label, value in PREFIX_MODES:
            self.mode.addItem(label, value)
        if operation:
            index = self.mode.findData(operation.mode)
            if index >= 0:
                self.mode.setCurrentIndex(index)

        self.text = QLineEdit(operation.text if operation else "")
        self.text.setPlaceholderText("Например: ул. ")
        self.case_sensitive = QCheckBox("Учитывать регистр при удалении")
        self.case_sensitive.setChecked(operation.case_sensitive if operation else True)

        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Действие", self.mode)
        self.form.addRow("Текст", self.text)
        self.form.addRow("", self.case_sensitive)
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self._sync_mode()

    def _sync_mode(self) -> None:
        mode = self.mode.currentData()
        removal = mode in ("remove_prefix", "remove_suffix")
        self.case_sensitive.setEnabled(removal)
        if mode == "add_prefix":
            self.text.setPlaceholderText("Например: ул. ")
        elif mode == "add_suffix":
            self.text.setPlaceholderText("Например: ., д. 5")
        elif mode == "remove_prefix":
            self.text.setPlaceholderText("Например: ул. ")
        else:
            self.text.setPlaceholderText("Например: (доп.)")

    def build_operation(self) -> PrefixSuffixOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        mode = self.mode.currentData()
        text = self.text.text()
        if not text:
            raise ValueError("Введите текст префикса или суффикса.")
        return PrefixSuffixOperation(
            column=column,
            mode=mode,
            text=text,
            case_sensitive=self.case_sensitive.isChecked(),
        )


class ReplaceDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: ReplaceOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Замена текста",
            "Найдите текст или регулярное выражение в столбце и замените его на новое значение.",
            columns,
            operation,
            parent,
        )
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.find = QLineEdit(operation.find if operation else "")
        self.find.setPlaceholderText("Что найти")
        self.replacement = QLineEdit(operation.replacement if operation else "")
        self.replacement.setPlaceholderText("Чем заменить (можно оставить пустым)")
        self.use_regex = QCheckBox("Использовать регулярное выражение")
        self.use_regex.setChecked(operation.use_regex if operation else False)
        self.case_sensitive = QCheckBox("Учитывать регистр")
        self.case_sensitive.setChecked(operation.case_sensitive if operation else True)

        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Найти", self.find)
        self.form.addRow("Заменить на", self.replacement)
        self.form.addRow("", self.use_regex)
        self.form.addRow("", self.case_sensitive)

    def build_operation(self) -> ReplaceOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        find = self.find.text()
        if not find:
            raise ValueError("Введите строку для поиска.")
        if self.use_regex.isChecked():
            try:
                re.compile(find)
            except re.error as exc:
                raise ValueError(f"Некорректное регулярное выражение: {exc}") from exc
        return ReplaceOperation(
            column=column,
            find=find,
            replacement=self.replacement.text(),
            use_regex=self.use_regex.isChecked(),
            case_sensitive=self.case_sensitive.isChecked(),
        )


class CleanDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: CleanOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Очистка значений",
            "Удалите из значений лишние символы или последовательности. Очистка "
            "выполняется до назначения итогового типа данных, поэтому, например, "
            "телефон можно превратить в целое число.",
            columns,
            operation,
            parent,
        )
        self.setMinimumWidth(560)
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.mode = QComboBox()
        for label, value in CLEAN_MODES:
            self.mode.addItem(label, value)
        if operation:
            index = self.mode.findData(operation.mode)
            if index >= 0:
                self.mode.setCurrentIndex(index)

        self.value = QLineEdit()
        self.sequences_edit = QPlainTextEdit()
        self.sequences_edit.setObjectName("CodeEditor")
        self.sequences_edit.setMinimumHeight(96)
        self.sequences_edit.setMaximumHeight(140)
        self.sequences_edit.setPlaceholderText("ул.\nг.\nд.\n+7")
        self.sequences_edit.setTabChangesFocus(True)
        if operation and operation.mode == "remove_sequences":
            self.sequences_edit.setPlainText(operation.value)
        elif operation:
            self.value.setText(operation.value)

        self.param_host = QWidget()
        param_layout = QVBoxLayout(self.param_host)
        param_layout.setContentsMargins(0, 0, 0, 0)
        param_layout.addWidget(self.value)
        param_layout.addWidget(self.sequences_edit)

        self.value_label = QLabel("Параметр")
        self.case_sensitive = QCheckBox("Учитывать регистр")
        self.case_sensitive.setChecked(operation.case_sensitive if operation else True)
        self.hint = _hint("")
        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Очистка", self.mode)
        self.form.addRow(self.value_label, self.param_host)
        self.form.addRow("", self.case_sensitive)
        self.form.addRow("", self.hint)

        self.mode.currentIndexChanged.connect(self._sync_mode)
        self._sync_mode()

    def _sync_mode(self) -> None:
        mode = self.mode.currentData()
        is_sequences = mode == "remove_sequences"
        needs_value = mode in CLEAN_VALUE_REQUIRED
        self.value.setVisible(not is_sequences)
        self.sequences_edit.setVisible(is_sequences)
        self.param_host.setVisible(needs_value)
        self.value_label.setVisible(needs_value)
        self.case_sensitive.setVisible(is_sequences)
        self.case_sensitive.setEnabled(is_sequences)

        hints = {
            "digits": (
                "Все символы, кроме цифр 0–9, будут удалены: "
                "+7 (495) 123-45-67 → 74951234567. Затем назначьте столбцу "
                "тип «Целое число» в блоке «Столбцы и типы»."
            ),
            "letters": (
                "Будут удалены цифры, пробелы, знаки препинания и другие символы, кроме букв."
            ),
            "alnum": (
                "Будут удалены пробелы, знаки препинания и другие символы, кроме букв и цифр."
            ),
            "no_spaces": "Пробелы, табуляция и переносы строк будут удалены.",
            "no_punctuation": (
                "Будут удалены знаки пунктуации: точки, запятые, скобки, "
                "дефисы и другие подобные символы."
            ),
            "remove_sequences": (
                "Укажите по одной последовательности на строку — все её вхождения "
                "будут удалены. Пробелы учитываются: «ул. » и «ул.» — разные варианты. "
                "Например: ул. / г. / д. / +7"
            ),
            "only_chars": "Перечислите символы, которые нужно оставить. Например: 0123456789+",
            "remove_chars": "Перечислите символы, которые нужно удалить. Например: ()- ",
            "regex_remove": (
                "Укажите регулярное выражение для удаления. "
                r"Например: \D удалит все нецифровые символы."
            ),
        }
        labels = {
            "remove_sequences": "Последовательности",
            "only_chars": "Оставить символы",
            "remove_chars": "Удалить символы",
            "regex_remove": "Регулярное выражение",
        }
        placeholders = {
            "only_chars": "Например: 0123456789+",
            "remove_chars": "Например: ()- ",
            "regex_remove": r"Например: \D",
        }
        self.value_label.setText(labels.get(mode, "Параметр"))
        self.value.setPlaceholderText(placeholders.get(mode, ""))
        self.hint.setText(hints.get(mode, ""))

    def build_operation(self) -> CleanOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        mode = self.mode.currentData()
        if mode == "remove_sequences":
            value = self.sequences_edit.toPlainText()
            if not [line for line in value.splitlines() if line != ""]:
                raise ValueError("Укажите хотя бы одну последовательность (по одной на строку).")
        elif mode in CLEAN_VALUE_REQUIRED:
            value = self.value.text()
            if value == "":
                raise ValueError("Заполните параметр очистки (символы или выражение).")
        else:
            value = ""
        if mode == "regex_remove":
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"Некорректное регулярное выражение: {exc}") from exc
        return CleanOperation(
            column=column,
            mode=mode,
            value=value,
            case_sensitive=self.case_sensitive.isChecked(),
        )


class PythonFunctionDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: PythonFunctionOperation | None = None,
        parent: QWidget | None = None,
        user_functions: Sequence[UserFunction] = (),
        manage_functions: Callable[[QWidget], Sequence[UserFunction] | None] | None = None,
    ):
        super().__init__(
            "Преобразование функцией Python",
            "Функция transform(value) вызывается для каждого непустого значения "
            "выбранного столбца. Пустые значения не изменяются. Результат можно "
            "привести к нужному типу в блоке «Столбцы и типы».",
            columns,
            operation,
            parent,
        )
        self.setMinimumWidth(680)
        self.user_functions = list(user_functions)
        self.manage_functions = manage_functions

        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.template = QComboBox()

        template_row = QWidget()
        template_layout = QHBoxLayout(template_row)
        template_layout.setContentsMargins(0, 0, 0, 0)
        template_layout.setSpacing(6)
        template_layout.addWidget(self.template, 1)
        self.manage_btn = QPushButton("Мои функции…")
        self.manage_btn.setProperty("flat", True)
        self.manage_btn.setToolTip(
            "Создать, изменить или протестировать собственные Python-функции"
        )
        self.manage_btn.setVisible(manage_functions is not None)
        self.manage_btn.clicked.connect(self._manage_functions_clicked)
        template_layout.addWidget(self.manage_btn)

        self.code_edit = QPlainTextEdit()
        self.code_edit.setObjectName("CodeEditor")
        self.code_edit.setMinimumHeight(225)
        self.code_edit.setFont(QFont("Consolas", 10))
        self.code_edit.setTabChangesFocus(False)

        self._populate_template_combo()
        if operation is not None:
            code = operation.code
            self.code_edit.setPlainText(code)
            self._select_template_for_code(code)
        else:
            default_code = PYTHON_FUNCTION_PRESETS[0].code
            self.code_edit.setPlainText(default_code)
            self._select_template_for_code(default_code)

        self.hint = _hint(
            "Готовые шаблоны и ваши функции из библиотеки. Доступны re, math, "
            "unicodedata, datetime, string и базовые встроенные функции Python. "
            "Импорт других модулей запрещён. Код выполняется локально."
        )
        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Шаблон / моя функция", template_row)
        self.form.addRow("Код", self.code_edit)
        self.form.addRow("", self.hint)
        self.template.activated.connect(self._template_changed)

    def _populate_template_combo(self) -> None:
        current_code = self.code_edit.toPlainText() if hasattr(self, "code_edit") else None
        self.template.blockSignals(True)
        self.template.clear()
        self.template.addItem("Свой код", None)
        for function in self.user_functions:
            label = f"Моя: {function.name}"
            if function.description:
                label += f" — {function.description}"
            if len(label) > 64:
                label = label[:63] + "…"
            self.template.addItem(label, function.code)
            self.template.setItemData(
                self.template.count() - 1,
                function.description or function.name,
                Qt.ItemDataRole.ToolTipRole,
            )
        for preset in PYTHON_FUNCTION_PRESETS:
            self.template.addItem(f"Шаблон: {preset.title}", preset.code)
        self.template.blockSignals(False)
        if current_code is not None:
            self._select_template_for_code(current_code)

    def _select_template_for_code(self, code: str) -> None:
        index = next(
            (
                position
                for position in range(1, self.template.count())
                if self.template.itemData(position) == code
            ),
            0,
        )
        self.template.setCurrentIndex(index)

    def _manage_functions_clicked(self) -> None:
        if self.manage_functions is None:
            return
        functions = self.manage_functions(self)
        if functions is None:
            return
        self.user_functions = list(functions)
        current_code = self.code_edit.toPlainText()
        self._populate_template_combo()
        self._select_template_for_code(current_code)

    def _template_changed(self, index: int) -> None:
        code = self.template.itemData(index)
        if code is None:
            if not self.code_edit.toPlainText().strip():
                self.code_edit.setPlainText(DEFAULT_PYTHON_FUNCTION)
            return
        self.code_edit.setPlainText(code)

    def build_operation(self) -> PythonFunctionOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        code = self.code_edit.toPlainText()
        validate_transform_code(code)
        # Compile now to catch errors in top-level code while the dialog is open.
        compile_transform(code)
        return PythonFunctionOperation(column=column, code=code)


class SplitDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: SplitOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Разделить столбец",
            "Создайте несколько столбцов из одного. Можно разделять по "
            "разделителю, по фиксированной ширине (без разделителя) или "
            "по регулярному выражению.",
            columns,
            operation,
            parent,
        )
        self._names_auto = operation is None
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.mode = QComboBox()
        for label, value in SPLIT_MODES:
            self.mode.addItem(label, value)
        if operation:
            index = self.mode.findData(operation.mode)
            if index >= 0:
                self.mode.setCurrentIndex(index)

        self.parameter_stack = QStackedWidget()
        delimiter_page = QWidget()
        delimiter_layout = QVBoxLayout(delimiter_page)
        delimiter_layout.setContentsMargins(0, 0, 0, 0)
        self.delimiter = QLineEdit()
        self.delimiter.setPlaceholderText("Например: пробел, ; или /")
        delimiter_layout.addWidget(self.delimiter)
        delimiter_layout.addWidget(
            _hint("Разделитель — это обычный текст, не регулярное выражение.")
        )

        width_page = QWidget()
        width_layout = QVBoxLayout(width_page)
        width_layout.setContentsMargins(0, 0, 0, 0)
        self.width = QSpinBox()
        self.width.setRange(1, 10_000)
        self.width.setValue(10)
        self.width.setSuffix(" симв.")
        width_layout.addWidget(self.width)
        width_layout.addWidget(_hint("Каждая новая часть содержит указанное число символов."))

        regex_page = QWidget()
        regex_layout = QVBoxLayout(regex_page)
        regex_layout.setContentsMargins(0, 0, 0, 0)
        self.regex = QLineEdit()
        self.regex.setPlaceholderText(r"Например: \s+")
        regex_layout.addWidget(self.regex)
        regex_layout.addWidget(_hint("Регулярное выражение задаёт места разрыва строки."))

        self.parameter_stack.addWidget(delimiter_page)
        self.parameter_stack.addWidget(width_page)
        self.parameter_stack.addWidget(regex_page)

        self.parts = QSpinBox()
        self.parts.setRange(2, 50)
        self.parts.setValue(len(operation.new_columns) if operation else 2)
        self.parts.setSuffix(" столбца")

        names_row = QWidget()
        names_layout = QHBoxLayout(names_row)
        names_layout.setContentsMargins(0, 0, 0, 0)
        self.names = QLineEdit()
        self.names.setPlaceholderText("Через запятую")
        self.names_btn = QPushButton("Сформировать")
        self.names_btn.setProperty("flat", True)
        names_layout.addWidget(self.names, 1)
        names_layout.addWidget(self.names_btn)

        self.keep_source = QCheckBox("Оставить исходный столбец")
        self.keep_source.setChecked(operation.keep_source if operation else False)
        self.trim_parts = QCheckBox("Убрать пробелы у новых значений")
        self.trim_parts.setChecked(operation.trim_parts if operation else True)

        self.form.addRow("Столбец", self.form_column)
        self.form.addRow("Способ", self.mode)
        self.form.addRow("Параметр", self.parameter_stack)
        self.form.addRow("Количество", self.parts)
        self.form.addRow("Новые столбцы", names_row)
        self.form.addRow("", self.keep_source)
        self.form.addRow("", self.trim_parts)

        if operation:
            self.delimiter.setText(operation.parameter if operation.mode == "delimiter" else " ")
            if operation.mode == "width":
                try:
                    self.width.setValue(int(operation.parameter))
                except ValueError:
                    pass
            if operation.mode == "regex":
                self.regex.setText(operation.parameter)
            self.names.setText(", ".join(operation.new_columns))
        else:
            self.delimiter.setText(" " if "name" in self.form_column.currentText().lower() else ";")

        self.form_column.currentIndexChanged.connect(self._maybe_regenerate)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.parts.valueChanged.connect(self._maybe_regenerate)
        self.names.textEdited.connect(self._names_edited)
        self.names_btn.clicked.connect(self._force_regenerate)
        self._mode_changed()
        self._maybe_regenerate()

    def _names_edited(self, _text: str) -> None:
        self._names_auto = False

    def _mode_changed(self) -> None:
        mode = self.mode.currentData()
        self.parameter_stack.setCurrentIndex({"delimiter": 0, "width": 1, "regex": 2}.get(mode, 0))
        if self._names_auto:
            self._force_regenerate()

    def _maybe_regenerate(self) -> None:
        if self._names_auto:
            self._force_regenerate()

    def _force_regenerate(self) -> None:
        source = self.form_column.currentText().strip() or "столбец"
        base = re.sub(r"[^\w]+", "_", source, flags=re.UNICODE).strip("_") or "часть"
        self.names.setText(", ".join(f"{base}_{i}" for i in range(1, self.parts.value() + 1)))
        self._names_auto = True

    def build_operation(self) -> SplitOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        mode = self.mode.currentData()
        parts = self.parts.value()
        names = [name.strip() for name in self.names.text().split(",")]
        if len(names) != parts or any(not name for name in names):
            raise ValueError(f"Укажите ровно {parts} названия новых столбцов через запятую.")
        conflicts = [name for name in names if name in self._columns]
        if conflicts:
            raise ValueError("Названия уже существуют: " + ", ".join(conflicts) + ".")
        if mode == "delimiter":
            parameter = self.delimiter.text()
            if parameter == "":
                raise ValueError("Введите разделитель.")
        elif mode == "width":
            parameter = str(self.width.value())
        else:
            parameter = self.regex.text()
            if parameter == "":
                raise ValueError("Введите регулярное выражение.")
            try:
                re.compile(parameter)
            except re.error as exc:
                raise ValueError(f"Некорректное регулярное выражение: {exc}") from exc
        return SplitOperation(
            column=column,
            mode=mode,
            parameter=parameter,
            new_columns=tuple(names),
            keep_source=self.keep_source.isChecked(),
            trim_parts=self.trim_parts.isChecked(),
        )


class MergeDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: MergeOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Объединить столбцы",
            "Соберите один столбец из нескольких. Разделитель можно оставить "
            "пустым, чтобы склеить значения без него.",
            columns,
            operation,
            parent,
        )
        self._auto_name = operation is None
        self._building = True

        ordered = list(columns)
        if operation:
            ordered = [c for c in operation.columns if c in ordered] + [
                c for c in ordered if c not in operation.columns
            ]

        self.column_list = QListWidget()
        self.column_list.setMinimumHeight(155)
        for column in ordered:
            item = QListWidgetItem(column)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if operation and column in operation.columns
                else Qt.CheckState.Unchecked
            )
            self.column_list.addItem(item)
        if operation:
            # Ensure the source columns are in the exact original merge order.
            for wanted_index, name in enumerate(operation.columns):
                for row in range(self.column_list.count()):
                    if self.column_list.item(row).text() == name:
                        item = self.column_list.takeItem(row)
                        self.column_list.insertItem(wanted_index, item)
                        break

        order_buttons = QHBoxLayout()
        order_buttons.setContentsMargins(0, 0, 0, 0)
        self.up_btn = QPushButton("Выше")
        self.down_btn = QPushButton("Ниже")
        self.up_btn.clicked.connect(lambda: self._move_item(-1))
        self.down_btn.clicked.connect(lambda: self._move_item(1))
        order_buttons.addWidget(self.up_btn)
        order_buttons.addWidget(self.down_btn)
        order_buttons.addStretch(1)

        self.new_name = QLineEdit(operation.new_name if operation else "")
        self.new_name.setPlaceholderText("Например: адрес")
        self.delimiter = QLineEdit(operation.delimiter if operation else ", ")
        self.delimiter.setPlaceholderText("Можно оставить пустым")
        self.keep_sources = QCheckBox("Оставить исходные столбцы")
        self.keep_sources.setChecked(operation.keep_sources if operation else False)

        self.form.addRow("Столбцы", self.column_list)
        self.form.addRow("", order_buttons)
        self.form.addRow("Название", self.new_name)
        self.form.addRow("Разделитель", self.delimiter)
        self.form.addRow("", self.keep_sources)

        self.column_list.itemChanged.connect(self._selection_changed)
        self.column_list.currentRowChanged.connect(self._update_order_buttons)
        self.new_name.textEdited.connect(self._name_edited)
        self._building = False
        self._selection_changed()
        self._update_order_buttons()

    def _name_edited(self, _text: str) -> None:
        self._auto_name = False

    def _update_order_buttons(self, *_args) -> None:
        row = self.column_list.currentRow()
        self.up_btn.setEnabled(row > 0)
        self.down_btn.setEnabled(0 <= row < self.column_list.count() - 1)

    def _move_item(self, direction: int) -> None:
        row = self.column_list.currentRow()
        if row < 0:
            return
        new_row = row + direction
        if 0 <= new_row < self.column_list.count():
            item = self.column_list.takeItem(row)
            self.column_list.insertItem(new_row, item)
            self.column_list.setCurrentRow(new_row)

    def _checked_columns(self) -> list[str]:
        return [
            self.column_list.item(row).text()
            for row in range(self.column_list.count())
            if self.column_list.item(row).checkState() == Qt.CheckState.Checked
        ]

    def _selection_changed(self, _item: QListWidgetItem | None = None) -> None:
        if self._building:
            return
        checked = self._checked_columns()
        if self._auto_name and checked:
            parts = [re.sub(r"\s+", "_", value.strip()) for value in checked[:2]]
            self.new_name.setText("_".join(parts))
        self._update_order_buttons()

    def build_operation(self) -> MergeOperation:
        columns = self._checked_columns()
        if len(columns) < 2:
            raise ValueError("Отметьте минимум два столбца.")
        new_name = self.new_name.text().strip()
        if not new_name:
            raise ValueError("Введите название нового столбца.")
        if new_name in self._columns:
            raise ValueError(f"Столбец «{new_name}» уже существует.")
        return MergeOperation(
            columns=tuple(columns),
            delimiter=self.delimiter.text(),
            new_name=new_name,
            keep_sources=self.keep_sources.isChecked(),
        )


class TrimDialog(BaseOperationDialog):
    def __init__(
        self,
        columns: Sequence[str],
        operation: TrimOperation | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Убрать пробелы",
            "Удалите пробелы и переносы строк в начале и конце значений.",
            columns,
            operation,
            parent,
        )
        self.form_column = _columns_combo(columns, operation.column if operation else None)
        self.form.addRow("Столбец", self.form_column)

    def build_operation(self) -> TrimOperation:
        column = self.form_column.currentText()
        if not column:
            raise ValueError("Выберите столбец.")
        return TrimOperation(column=column)


class ExportDialog(QDialog):
    def __init__(
        self,
        default_path: Path,
        row_count: int,
        column_count: int,
        warnings: Sequence[CastWarning],
        initial_compression: str = "snappy",
        fully_loaded: bool = True,
        initial_save_settings: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Экспорт в Parquet")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setModal(True)
        self.setMinimumWidth(540)
        self.path: Path | None = None
        self.compression = initial_compression
        self.save_settings = initial_save_settings
        self.settings_path: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        root.addWidget(_section_label("Экспорт в Parquet"))
        root.addWidget(
            _hint(
                "Будет сохранён текущий итоговый набор данных: выбранные "
                "столбцы, порядок, имена, типы и результаты обработки."
            )
        )
        if not fully_loaded:
            not_loaded = QLabel(
                "Файл загружен не полностью. Экспортируются только загруженные "
                "строки — при необходимости нажмите «Все» в блоке источника."
            )
            not_loaded.setObjectName("WarningLabel")
            not_loaded.setWordWrap(True)
            root.addWidget(not_loaded)

        summary = QFrame()
        summary_layout = QHBoxLayout(summary)
        summary_layout.setContentsMargins(12, 9, 12, 9)
        summary_layout.setSpacing(18)
        rows = QLabel(f"<b>{row_count:,}</b> строк".replace(",", " "))
        columns = QLabel(f"<b>{column_count}</b> столбцов")
        summary_layout.addWidget(rows)
        summary_layout.addWidget(columns)
        summary_layout.addStretch(1)
        root.addWidget(summary)

        form_host = QWidget()
        form = QFormLayout(form_host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)

        path_row = QWidget()
        path_layout = QHBoxLayout(path_row)
        path_layout.setContentsMargins(0, 0, 0, 0)
        self.path_edit = QLineEdit(str(default_path))
        self.browse_btn = QPushButton("Обзор…")
        self.browse_btn.clicked.connect(self._browse)
        path_layout.addWidget(self.path_edit, 1)
        path_layout.addWidget(self.browse_btn)
        form.addRow("Файл", path_row)

        self.compression_combo = QComboBox()
        for label, value in COMPRESSION_OPTIONS:
            self.compression_combo.addItem(label, value)
        index = self.compression_combo.findData(initial_compression)
        if index >= 0:
            self.compression_combo.setCurrentIndex(index)
        form.addRow("Сжатие", self.compression_combo)
        root.addWidget(form_host)

        self.save_settings_check = QCheckBox(
            "Сохранить настройки конвертации в JSON рядом с Parquet"
        )
        self.save_settings_check.setChecked(initial_save_settings)
        self.settings_hint = _hint("")
        root.addWidget(self.save_settings_check)
        root.addWidget(self.settings_hint)
        self.path_edit.textChanged.connect(self._update_settings_hint)
        self.save_settings_check.toggled.connect(self._update_settings_hint)
        self._update_settings_hint()

        if warnings:
            warning_box = QFrame()
            warning_layout = QVBoxLayout(warning_box)
            warning_layout.setContentsMargins(10, 8, 10, 8)
            warning_layout.setSpacing(4)
            warning_title = QLabel("Предупреждения при преобразовании типов")
            warning_title.setStyleSheet("font-weight: 600; color: #92400e;")
            warning_layout.addWidget(warning_title)
            warning_text = QPlainTextEdit()
            warning_text.setReadOnly(True)
            warning_text.setMaximumHeight(105)
            warning_text.setPlainText("\n".join(f"• {warning.message()}" for warning in warnings))
            warning_layout.addWidget(warning_text)
            root.addWidget(warning_box)

        root.addStretch(1)
        root.addWidget(_make_buttons(self, "Экспортировать", "success"))

    def _browse(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить Parquet",
            self.path_edit.text(),
            "Parquet (*.parquet);;Все файлы (*)",
        )
        if filename:
            self.path_edit.setText(filename)

    def _paths(self) -> tuple[Path | None, Path | None]:
        text = self.path_edit.text().strip()
        if not text:
            return None, None
        path = Path(text)
        if path.suffix.lower() != ".parquet":
            path = path.with_suffix(".parquet")
        settings_path = path.with_suffix(".settings.json")
        return path, settings_path

    def _update_settings_hint(self, *_args) -> None:
        _path, settings_path = self._paths()
        if not self.save_settings_check.isChecked():
            self.settings_hint.setText("Настройки конвертации в JSON сохраняться не будут.")
        elif settings_path is not None:
            self.settings_hint.setText(f"Файл настроек: {settings_path}")
        else:
            self.settings_hint.setText("")

    def accept(self) -> None:
        text = self.path_edit.text().strip()
        if not text:
            QMessageBox.warning(self, "Проверьте путь", "Укажите путь к файлу.")
            return
        path, settings_path = self._paths()
        assert path is not None
        save_settings = self.save_settings_check.isChecked()
        existing: list[str] = []
        if path.exists():
            existing.append(str(path))
        if save_settings and settings_path is not None and settings_path.exists():
            existing.append(str(settings_path))
        if existing:
            answer = QMessageBox.question(
                self,
                "Файл уже существует",
                "Будут перезаписаны:\n" + "\n".join(existing) + "\n\nПродолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.path = path
        self.compression = self.compression_combo.currentData()
        self.save_settings = save_settings
        self.settings_path = settings_path if save_settings else None
        super().accept()
