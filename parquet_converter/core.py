"""Core data-loading, transformation and Parquet-export logic.

The UI layer is intentionally kept out of this module: everything here can be
used (and tested) without Qt installed.
"""

from __future__ import annotations

import ast
import builtins
import csv
import datetime as dt_module
import json
import math
import re
import string
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from . import transforms as tx

# ---------------------------------------------------------------------------
# Public constants used by the UI
# ---------------------------------------------------------------------------

AUTO = "auto"

ENCODING_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Автоопределение", AUTO),
    ("UTF-8 (с BOM)", "utf-8-sig"),
    ("UTF-8", "utf-8"),
    ("Windows-1251", "cp1251"),
    ("KOI8-R", "koi8-r"),
    ("UTF-16", "utf-16"),
    ("Latin-1", "latin-1"),
)

DELIMITER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Автоопределение", AUTO),
    ("Запятая  ,", ","),
    ("Точка с запятой  ;", ";"),
    ("Табуляция  ⇥", "\t"),
    ("Вертикальная черта  |", "|"),
)

TYPE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Строка", "string"),
    ("Целое число", "int64"),
    ("Число", "float64"),
    ("Дата", "date"),
    ("Дата и время", "datetime"),
    ("Логическое", "bool"),
    ("Автоопределение", "auto"),
)

TYPE_LABELS = {value: label for label, value in TYPE_OPTIONS}

FILTER_OPERATORS: tuple[tuple[str, str], ...] = (
    ("Пусто (NULL / пустая строка)", "empty"),
    ("Не пусто", "not_empty"),
    ("Равно", "equals"),
    ("Не равно", "not_equals"),
    ("Содержит", "contains"),
    ("Не содержит", "not_contains"),
    ("Начинается с", "starts_with"),
    ("Заканчивается на", "ends_with"),
    ("Больше (число)", "gt"),
    ("Меньше (число)", "lt"),
)

FILTER_LABELS = {operator: label for label, operator in FILTER_OPERATORS}
FILTERS_WITHOUT_VALUE = {"empty", "not_empty"}
FILTERS_NUMERIC = {"gt", "lt"}

PREFIX_MODES: tuple[tuple[str, str], ...] = (
    ("Добавить префикс", "add_prefix"),
    ("Удалить префикс", "remove_prefix"),
    ("Добавить суффикс", "add_suffix"),
    ("Удалить суффикс", "remove_suffix"),
)
PREFIX_LABELS = {mode: label for label, mode in PREFIX_MODES}

SPLIT_MODES: tuple[tuple[str, str], ...] = (
    ("По разделителю", "delimiter"),
    ("По ширине (без разделителя)", "width"),
    ("По регулярному выражению", "regex"),
)
SPLIT_LABELS = {mode: label for label, mode in SPLIT_MODES}

CLEAN_MODES: tuple[tuple[str, str], ...] = (
    ("Только цифры 0–9 (например, для телефона)", "digits"),
    ("Только буквы", "letters"),
    ("Только буквы и цифры", "alnum"),
    ("Убрать пробелы и табуляцию", "no_spaces"),
    ("Убрать знаки пунктуации", "no_punctuation"),
    ("Удалить последовательности (например, ул., г., +7)", "remove_sequences"),
    ("Оставить только указанные символы", "only_chars"),
    ("Удалить указанные символы", "remove_chars"),
    ("Удалить по регулярному выражению", "regex_remove"),
)
CLEAN_LABELS = {mode: label for label, mode in CLEAN_MODES}
CLEAN_VALUE_REQUIRED = {
    "remove_sequences",
    "only_chars",
    "remove_chars",
    "regex_remove",
}

COMPRESSION_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Snappy — быстро (по умолчанию)", "snappy"),
    ("Zstandard — лучшее сжатие", "zstd"),
    ("Gzip — совместимость", "gzip"),
    ("Brotli — максимальное сжатие", "brotli"),
    ("Без сжатия", "none"),
)
COMPRESSION_VALUES = {value for _label, value in COMPRESSION_OPTIONS}

SETTINGS_FORMAT = "csv2parquet-settings"
SETTINGS_VERSION = 1


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class CsvOptions:
    path: Path
    encoding: str = AUTO
    delimiter: str = AUTO
    has_header: bool = True
    skip_rows: int = 0
    chunk_rows: int = 1_000


class CsvChunkLoader:
    """Read a CSV file in chunks while preserving all values as text.

    Values are deliberately loaded as strings and with ``keep_default_na=False``
    so that the converter never invents data types or treats values such as
    ``NA`` as missing before the user has configured the schema.
    """

    def __init__(self, options: CsvOptions):
        self.options = options
        self.resolved_encoding = ""
        self.resolved_delimiter = ""
        self._reader: Any = None
        self._columns: list[str] = []
        self._exhausted = False
        self._started = False

    @property
    def columns(self) -> list[str]:
        return list(self._columns)

    @property
    def exhausted(self) -> bool:
        return self._exhausted

    def _resolve(self) -> None:
        path = self.options.path
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Файл не найден: {path}")

        self.resolved_encoding = (
            detect_encoding(path) if self.options.encoding == AUTO else self.options.encoding
        )
        self.resolved_delimiter = (
            detect_delimiter(path, self.resolved_encoding)
            if self.options.delimiter == AUTO
            else self.options.delimiter
        )
        if self.resolved_delimiter in ("", None):
            self.resolved_delimiter = ","
        if len(self.resolved_delimiter) != 1:
            raise ValueError(
                "Разделитель должен состоять ровно из одного символа "
                f"(получено: {self.resolved_delimiter!r})."
            )

    def _make_reader(self) -> Any:
        kwargs: dict[str, Any] = {
            "sep": self.resolved_delimiter,
            "encoding": self.resolved_encoding,
            "dtype": str,
            "keep_default_na": False,
            "header": 0 if self.options.has_header else None,
            "skiprows": max(0, self.options.skip_rows),
            "chunksize": max(1, self.options.chunk_rows),
            "quotechar": '"',
            "engine": "c",
            "on_bad_lines": "warn",
        }
        return pd.read_csv(self.options.path, **kwargs)

    def start(self) -> pd.DataFrame:
        self.close()
        self._columns = []
        self._resolve()
        self._reader = self._make_reader()
        self._started = True
        self._exhausted = False
        chunk = self._next_non_empty_chunk()
        if chunk is None:
            self._columns = self._read_header_only()
            self._exhausted = True
            return pd.DataFrame(columns=self._columns, dtype=object)
        self._columns = list(chunk.columns)
        return chunk

    def close(self) -> None:
        reader = self._reader
        self._reader = None
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass

    def __enter__(self) -> CsvChunkLoader:
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.close()

    def _read_header_only(self) -> list[str]:
        if not self.options.has_header:
            return []
        try:
            header = pd.read_csv(
                self.options.path,
                sep=self.resolved_delimiter,
                encoding=self.resolved_encoding,
                header=0,
                skiprows=max(0, self.options.skip_rows),
                nrows=0,
                quotechar='"',
                engine="c",
            )
            return _clean_columns([str(c) for c in header.columns])
        except Exception:
            return []

    def _next_non_empty_chunk(self) -> pd.DataFrame | None:
        if self._reader is None:
            return None
        for chunk in self._reader:
            if chunk.empty:
                continue
            chunk = _normalise_chunk(chunk, self.options.has_header)
            if len(chunk) < max(1, self.options.chunk_rows):
                self._exhausted = True
                self.close()
            return chunk
        self._exhausted = True
        self.close()
        return None

    def next_chunk(self) -> pd.DataFrame | None:
        if not self._started:
            return self.start()
        if self._exhausted:
            return None
        chunk = self._next_non_empty_chunk()
        if chunk is None:
            return None
        if self._columns and list(chunk.columns) != self._columns:
            chunk.columns = self._columns
        return chunk

    def load_all(self) -> pd.DataFrame:
        chunks: list[pd.DataFrame] = []
        chunk = self.next_chunk()
        while chunk is not None:
            chunks.append(chunk)
            chunk = self.next_chunk()
        if not chunks:
            return pd.DataFrame(columns=self._columns, dtype=object)
        return pd.concat(chunks, ignore_index=True)


def detect_encoding(path: Path, sample_size: int = 262_144) -> str:
    """A dependency-free encoding detector for the encodings common in CSV."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(sample_size)
    except OSError:
        return "utf-8"

    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"

    # Do not cut a multi-byte UTF-8 character at the sample boundary.
    newline = raw.rfind(b"\n")
    if newline > 0:
        raw = raw[: newline + 1]

    for encoding in ("utf-8", "cp1251", "koi8-r"):
        try:
            raw.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "latin-1"


def detect_delimiter(path: Path, encoding: str) -> str:
    """Detect a one-character delimiter from the first non-empty lines."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(262_144)
        text = raw.decode(encoding, errors="replace")
    except OSError:
        return ","

    sample = "\n".join(line for line in text.splitlines()[:30] if line.strip())
    if not sample:
        return ","

    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        if dialect.delimiter in ",;\t|":
            return dialect.delimiter
    except csv.Error:
        pass

    lines = sample.splitlines()[:20]
    best: tuple[int, str] | None = None
    for delimiter in (",", ";", "\t", "|"):
        field_counts: list[int] = []
        for line in lines:
            try:
                row = next(csv.reader([line], delimiter=delimiter))
                if len(row) > 1:
                    field_counts.append(len(row))
            except csv.Error:
                continue
        if not field_counts:
            continue
        if len(set(field_counts)) == 1:
            score = field_counts[0]
            if best is None or score > best[0]:
                best = (score, delimiter)
    return best[1] if best else ","


def _clean_columns(columns: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(columns, start=1):
        name = str(raw).replace("\ufeff", "").strip()
        if not name:
            name = f"Столбец {index}"
        if name in seen:
            seen[name] += 1
            candidate = f"{name}_{seen[name]}"
            while candidate in seen:
                seen[name] += 1
                candidate = f"{name}_{seen[name]}"
            seen[candidate] = 0
            name = candidate
        else:
            seen[name] = 0
        cleaned.append(name)
    return cleaned


def _normalise_chunk(chunk: pd.DataFrame, has_header: bool) -> pd.DataFrame:
    chunk = chunk.copy()
    if has_header:
        chunk.columns = _clean_columns([str(c) for c in chunk.columns])
    else:
        chunk.columns = [f"Столбец {i}" for i in range(1, len(chunk.columns) + 1)]
    chunk = chunk.reset_index(drop=True)
    return chunk


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


class OperationError(ValueError):
    """Raised when an operation cannot be applied."""


class Operation(ABC):
    kind: str = ""

    @abstractmethod
    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        raise NotImplementedError

    @abstractmethod
    def summary(self) -> str:
        raise NotImplementedError

    def affected_columns(self) -> set[str]:
        return set()


def _quote(value: str, limit: int = 32) -> str:
    value = str(value)
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return f"«{value}»"


def _text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def _blank(value: Any) -> bool:
    return _text(value).strip() == ""


def _normalise_number(value: Any) -> str | None:
    if _blank(value):
        return None
    text = _text(value).strip()
    text = text.replace("\u00a0", "").replace("\u202f", "").replace(" ", "").replace("\u2212", "-")
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    return text


def _numeric_series(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.map(_normalise_number), errors="coerce", downcast=None)


@dataclass(slots=True)
class FilterOperation(Operation):
    column: str
    operator: str
    value: str = ""
    case_sensitive: bool = False
    kind: str = field(default="filter", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        if self.operator not in FILTER_LABELS:
            raise OperationError("Неизвестный оператор фильтра.")
        if self.operator not in FILTERS_WITHOUT_VALUE and self.value == "":
            raise OperationError("Для выбранного условия укажите значение.")

        texts = frame[self.column].map(_text)
        if self.operator == "empty":
            mask = texts.map(lambda value: value.strip() == "")
        elif self.operator == "not_empty":
            mask = texts.map(lambda value: value.strip() != "")
        elif self.operator in FILTERS_NUMERIC:
            numbers = _numeric_series(texts)
            try:
                threshold = float(_normalise_number(self.value) or "")
            except ValueError as exc:
                raise OperationError("Значение числового фильтра должно быть числом.") from exc
            if self.operator == "gt":
                mask = numbers > threshold
            else:
                mask = numbers < threshold
        else:
            needle = self.value
            if not self.case_sensitive:
                texts = texts.str.casefold()
                needle = needle.casefold()
            if self.operator == "equals":
                mask = texts == needle
            elif self.operator == "not_equals":
                mask = texts != needle
            elif self.operator == "contains":
                mask = texts.str.contains(needle, regex=False, na=False)
            elif self.operator == "not_contains":
                mask = ~texts.str.contains(needle, regex=False, na=False)
            elif self.operator == "starts_with":
                mask = texts.str.startswith(needle, na=False)
            elif self.operator == "ends_with":
                mask = texts.str.endswith(needle, na=False)
            else:  # pragma: no cover - guarded above
                raise OperationError("Неизвестный оператор фильтра.")

        result = frame.loc[mask].reset_index(drop=True)
        return result

    def summary(self) -> str:
        label = FILTER_LABELS.get(self.operator, self.operator)
        if self.operator in FILTERS_WITHOUT_VALUE:
            return f"Фильтр: {_quote(self.column)} — {label.lower()}"
        mode = "" if self.case_sensitive else " (без учёта регистра)"
        return f"Фильтр: {_quote(self.column)} {label.lower()} {_quote(self.value)}{mode}"

    def affected_columns(self) -> set[str]:
        return {self.column}


@dataclass(slots=True)
class TrimOperation(Operation):
    column: str
    kind: str = field(default="trim", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        result = frame.copy()
        result[self.column] = tx.strip_text(result[self.column])
        return result

    def summary(self) -> str:
        return f"Убрать пробелы по краям: {_quote(self.column)}"

    def affected_columns(self) -> set[str]:
        return {self.column}


@dataclass(slots=True)
class PrefixSuffixOperation(Operation):
    column: str
    mode: str
    text: str
    case_sensitive: bool = True
    kind: str = field(default="prefix_suffix", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        if self.text == "" and self.mode in ("add_prefix", "add_suffix"):
            raise OperationError("Укажите префикс или суффикс.")
        if self.mode not in PREFIX_LABELS:
            raise OperationError("Неизвестный вид изменения.")

        result = frame.copy()
        series = result[self.column]
        if self.mode == "add_prefix":
            result[self.column] = tx.add_prefix(series, self.text)
        elif self.mode == "add_suffix":
            result[self.column] = tx.add_suffix(series, self.text)
        elif self.mode == "remove_prefix":
            result[self.column] = tx.remove_prefix(
                series, self.text, case_sensitive=self.case_sensitive
            )
        elif self.mode == "remove_suffix":
            result[self.column] = tx.remove_suffix(
                series, self.text, case_sensitive=self.case_sensitive
            )
        return result

    def summary(self) -> str:
        label = PREFIX_LABELS.get(self.mode, self.mode)
        return f"{label}: {_quote(self.column)} ← {_quote(self.text)}"

    def affected_columns(self) -> set[str]:
        return {self.column}


@dataclass(slots=True)
class ReplaceOperation(Operation):
    column: str
    find: str
    replacement: str = ""
    use_regex: bool = False
    case_sensitive: bool = True
    kind: str = field(default="replace", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        if self.find == "":
            raise OperationError("Строка для замены не может быть пустой.")

        result = frame.copy()
        series = result[self.column]
        try:
            if self.use_regex:
                result[self.column] = tx.replace_regex(
                    series,
                    self.find,
                    self.replacement,
                    case_sensitive=self.case_sensitive,
                )
            else:
                result[self.column] = tx.replace_literal(
                    series,
                    self.find,
                    self.replacement,
                    case_sensitive=self.case_sensitive,
                )
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        return result

    def summary(self) -> str:
        suffix = " (regex)" if self.use_regex else ""
        return (
            f"Заменить в {_quote(self.column)}: {_quote(self.find)} → "
            f"{_quote(self.replacement)}{suffix}"
        )

    def affected_columns(self) -> set[str]:
        return {self.column}


@dataclass(slots=True)
class CleanOperation(Operation):
    """Remove unwanted characters or literal sequences from a column."""

    column: str
    mode: str
    value: str = ""
    case_sensitive: bool = True
    kind: str = field(default="clean", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        if self.mode not in CLEAN_LABELS:
            raise OperationError("Неизвестный способ очистки.")
        if self.mode in CLEAN_VALUE_REQUIRED and self.value == "":
            raise OperationError(
                "Заполните параметр очистки (символы, последовательности или выражение)."
            )
        if self.mode == "remove_sequences":
            if not [line for line in self.value.splitlines() if line != ""]:
                raise OperationError("Укажите хотя бы одну последовательность для удаления.")

        series = frame[self.column]
        result = frame.copy()
        try:
            if self.mode == "digits":
                result[self.column] = tx.keep_digits(series)
            elif self.mode == "letters":
                result[self.column] = tx.keep_letters(series)
            elif self.mode == "alnum":
                result[self.column] = tx.keep_alphanumeric(series)
            elif self.mode == "no_spaces":
                result[self.column] = tx.remove_spaces(series)
            elif self.mode == "no_punctuation":
                result[self.column] = tx.remove_punctuation(series)
            elif self.mode == "only_chars":
                result[self.column] = tx.keep_only_chars(series, self.value)
            elif self.mode == "remove_chars":
                result[self.column] = tx.remove_chars(series, self.value)
            elif self.mode == "remove_sequences":
                result[self.column] = tx.remove_sequences(
                    series,
                    self.value.splitlines(),
                    case_sensitive=self.case_sensitive,
                )
            elif self.mode == "regex_remove":
                result[self.column] = tx.remove_regex(series, self.value)
        except (ValueError, re.error) as exc:
            raise OperationError(str(exc)) from exc
        return result

    def summary(self) -> str:
        label = CLEAN_LABELS.get(self.mode, self.mode).lower()
        if self.mode == "digits":
            return f"Очистить {_quote(self.column)}: только цифры 0–9"
        if self.mode == "regex_remove":
            return f"Очистить {_quote(self.column)}: удалить по regex {_quote(self.value)}"
        if self.mode == "remove_sequences":
            sequences = [line for line in self.value.splitlines() if line != ""]
            shown = ", ".join(_quote(item, 18) for item in sequences[:3])
            if len(sequences) > 3:
                shown += f" и ещё {len(sequences) - 3}"
            return f"Очистить {_quote(self.column)}: удалить последовательности {shown}"
        if self.mode in ("only_chars", "remove_chars"):
            return f"Очистить {_quote(self.column)}: {label} {_quote(self.value)}"
        return f"Очистить {_quote(self.column)}: {label}"

    def affected_columns(self) -> set[str]:
        return {self.column}


_PYTHON_ALLOWED_MODULES = ("re", "math", "unicodedata", "datetime", "string")


def _safe_import(
    name: str,
    globals_: dict[str, Any] | None = None,
    locals_: dict[str, Any] | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    root = name.split(".")[0]
    if level == 0 and root in _PYTHON_ALLOWED_MODULES:
        return builtins.__import__(name, globals_, locals_, fromlist, level)
    allowed = ", ".join(_PYTHON_ALLOWED_MODULES)
    raise ImportError(f"Импорт модуля «{name}» запрещён. Доступны модули: {allowed}.")


def _python_builtins() -> dict[str, Any]:
    return {
        "__import__": _safe_import,
        "abs": abs,
        "all": all,
        "any": any,
        "bin": bin,
        "bool": bool,
        "chr": chr,
        "dict": dict,
        "divmod": divmod,
        "enumerate": enumerate,
        "filter": filter,
        "float": float,
        "format": format,
        "frozenset": frozenset,
        "hex": hex,
        "int": int,
        "isinstance": isinstance,
        "iter": iter,
        "len": len,
        "list": list,
        "map": map,
        "max": max,
        "min": min,
        "next": next,
        "oct": oct,
        "ord": ord,
        "pow": pow,
        "print": print,
        "range": range,
        "repr": repr,
        "reversed": reversed,
        "round": round,
        "set": set,
        "slice": slice,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "tuple": tuple,
        "zip": zip,
        "Exception": Exception,
        "ValueError": ValueError,
        "TypeError": TypeError,
        "KeyError": KeyError,
        "IndexError": IndexError,
    }


def validate_transform_code(code: str) -> None:
    """Check Python function syntax without executing the code."""
    if not code.strip():
        raise OperationError("Код Python-функции не может быть пустым.")
    try:
        tree = ast.parse(code, filename="<python-transform>", mode="exec")
    except SyntaxError as exc:
        line = f" (строка {exc.lineno})" if exc.lineno else ""
        raise OperationError(f"Синтаксическая ошибка в коде Python{line}: {exc.msg}.") from exc
    has_transform = any(
        isinstance(node, ast.FunctionDef) and node.name == "transform" for node in tree.body
    )
    if not has_transform:
        raise OperationError("Определите функцию transform(value) на верхнем уровне кода.")


def compile_transform(code: str) -> Callable[[str], Any]:
    """Compile user code and return its ``transform(value)`` function.

    The code runs locally in a restricted namespace: only whitelisted modules
    (``re``, ``math``, ``unicodedata``, ``datetime``, ``string``) can be
    imported, and dangerous built-ins such as ``open``/``eval``/``exec`` are
    not provided.  This is a convenience restriction, not a security boundary
    for untrusted code.
    """
    validate_transform_code(code)
    namespace: dict[str, Any] = {
        "__builtins__": _python_builtins(),
        "re": re,
        "math": math,
        "unicodedata": unicodedata,
        "datetime": dt_module,
        "string": string,
        "transform": None,
    }
    try:
        exec(compile(code, "<python-transform>", "exec"), namespace)
    except Exception as exc:
        raise OperationError(
            f"Ошибка при выполнении кода Python-функции: {type(exc).__name__}: {exc}"
        ) from exc
    function = namespace.get("transform")
    if not callable(function):
        raise OperationError("Функция transform(value) не определена или не является вызываемой.")
    return function


@dataclass(slots=True)
class PythonFunctionOperation(Operation):
    """Apply a user-defined Python function ``transform(value)`` to a column."""

    column: str
    code: str
    kind: str = field(default="python", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        function = compile_transform(self.code)
        result = frame.copy()
        try:
            result[self.column] = tx.apply_python_function(result[self.column], function)
        except Exception as exc:
            raise OperationError(
                f"Ошибка в Python-функции transform для столбца {_quote(self.column)}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        return result

    def summary(self) -> str:
        return f"Python-функция: {_quote(self.column)}"

    def affected_columns(self) -> set[str]:
        return {self.column}


@dataclass(slots=True)
class SplitOperation(Operation):
    column: str
    mode: str
    parameter: str
    new_columns: tuple[str, ...]
    keep_source: bool = False
    trim_parts: bool = True
    kind: str = field(default="split", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.column not in frame.columns:
            raise OperationError(f"Столбец {_quote(self.column)} не найден.")
        names = [name.strip() for name in self.new_columns]
        if not names or any(not name for name in names):
            raise OperationError("Укажите названия новых столбцов.")
        if len(set(names)) != len(names):
            raise OperationError("Названия новых столбцов должны быть уникальны.")
        conflicts = [name for name in names if name in frame.columns]
        if conflicts:
            raise OperationError("Названия новых столбцов уже существуют: " + ", ".join(conflicts))
        if self.mode in ("delimiter", "regex") and self.parameter == "":
            raise OperationError("Укажите разделитель или регулярное выражение.")
        if self.mode == "width":
            try:
                width = int(self.parameter)
            except ValueError as exc:
                raise OperationError("Ширина должна быть положительным числом.") from exc
            if width <= 0:
                raise OperationError("Ширина должна быть положительным числом.")
        regex = None
        if self.mode == "regex":
            try:
                regex = re.compile(self.parameter)
            except re.error as exc:
                raise OperationError(f"Некорректное регулярное выражение: {exc}") from exc
        if self.mode not in SPLIT_LABELS:
            raise OperationError("Неизвестный способ разделения.")

        parts_count = len(names)
        rows: list[list[Any]] = []
        for value in frame[self.column]:
            text = _text(value)
            if text.strip() == "":
                rows.append([None] * parts_count)
                continue
            if self.mode == "delimiter":
                parts = text.split(self.parameter, parts_count - 1)
            elif self.mode == "regex":
                assert regex is not None
                parts = regex.split(text, maxsplit=parts_count - 1)
            else:
                width = int(self.parameter)
                parts = [text[i * width : (i + 1) * width] for i in range(parts_count)]
            parts = parts[:parts_count]
            if len(parts) < parts_count:
                parts.extend([None] * (parts_count - len(parts)))
            if self.trim_parts:
                parts = [part.strip() if isinstance(part, str) else part for part in parts]
            parts = [None if part == "" else part for part in parts]
            rows.append(parts)

        position = frame.columns.get_loc(self.column)
        result = frame.drop(columns=[self.column]) if not self.keep_source else frame.copy()
        insert_at = position + (1 if self.keep_source else 0)
        for offset, name in enumerate(names):
            result.insert(
                insert_at + offset,
                name,
                pd.Series([row[offset] for row in rows], index=result.index),
            )
        return result

    def summary(self) -> str:
        if self.mode == "delimiter":
            detail = f"по {_quote(self.parameter)}"
        elif self.mode == "regex":
            detail = f"по regex {_quote(self.parameter)}"
        else:
            detail = f"по {self.parameter} симв."
        return f"Разделить {_quote(self.column)} {detail} → {len(self.new_columns)} столб."

    def affected_columns(self) -> set[str]:
        return {self.column, *self.new_columns}


@dataclass(slots=True)
class MergeOperation(Operation):
    columns: tuple[str, ...]
    delimiter: str
    new_name: str
    keep_sources: bool = False
    kind: str = field(default="merge", init=False)

    def apply(self, frame: pd.DataFrame) -> pd.DataFrame:
        missing = [column for column in self.columns if column not in frame.columns]
        if missing:
            raise OperationError("Столбцы не найдены: " + ", ".join(missing))
        if len(self.columns) < 2:
            raise OperationError("Для объединения выберите минимум два столбца.")
        new_name = self.new_name.strip()
        if not new_name:
            raise OperationError("Укажите название нового столбца.")
        if new_name in frame.columns:
            raise OperationError(f"Столбец {_quote(new_name)} уже существует.")

        def join(row: pd.Series) -> Any:
            values = [_text(row[column]) for column in self.columns if not _blank(row[column])]
            return self.delimiter.join(values) if values else None

        position = min(frame.columns.get_loc(column) for column in self.columns)
        result = frame.copy()
        result.insert(
            position,
            new_name,
            result.apply(join, axis=1),
        )
        if not self.keep_sources:
            result = result.drop(columns=list(self.columns))
        return result

    def summary(self) -> str:
        columns = " + ".join(_quote(column, 18) for column in self.columns)
        return f"Объединить {columns} → {_quote(self.new_name)}"

    def affected_columns(self) -> set[str]:
        return {*self.columns, self.new_name}


def apply_operations(frame: pd.DataFrame, operations: Iterable[Operation]) -> pd.DataFrame:
    result = frame.copy()
    for index, operation in enumerate(operations, start=1):
        try:
            result = operation.apply(result)
        except Exception as exc:
            raise OperationError(f"Операция {index} ({operation.summary()}): {exc}") from exc
    return result


# ---------------------------------------------------------------------------
# Type casting and final projection
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ColumnConfig:
    source: str
    output: str
    dtype: str = "string"
    enabled: bool = True

    def export_name(self) -> str:
        return self.output.strip() or self.source


@dataclass(slots=True)
class CastWarning:
    column: str
    dtype: str
    invalid_count: int
    examples: list[str]

    def message(self) -> str:
        examples = ", ".join(self.examples[:4])
        return (
            f"{_quote(self.column)}: {self.invalid_count} знач. не удалось "
            f"преобразовать в «{TYPE_LABELS.get(self.dtype, self.dtype)}»"
            + (f" (например: {examples})" if examples else "")
            + ". Они записаны как NULL."
        )


@dataclass(slots=True)
class PipelineResult:
    processed: pd.DataFrame
    output: pd.DataFrame
    warnings: list[CastWarning]


def validate_configs(configs: Sequence[ColumnConfig]) -> list[str]:
    errors: list[str] = []
    enabled = [config for config in configs if config.enabled]
    if not enabled:
        errors.append("Не выбран ни один столбец для экспорта.")
    names: dict[str, str] = {}
    for config in enabled:
        name = config.export_name()
        if not name:
            errors.append(f"У столбца «{config.source}» пустое имя.")
        if name in names:
            errors.append(
                f"Имя «{name}» используется дважды (столбцы «{names[name]}» и «{config.source}»)."
            )
        else:
            names[name] = config.source
        if config.dtype not in TYPE_LABELS:
            errors.append(f"Неизвестный тип данных у столбца «{config.source}».")
    return errors


def infer_type(series: pd.Series) -> str:
    values = [text for text in series.map(_text) if text.strip()]
    if not values:
        return "string"
    if all(re.fullmatch(r"[+-]?\d+", value.strip()) for value in values):
        return "int64"
    folded = {value.strip().casefold() for value in values}
    if folded <= _TRUE_VALUES | _FALSE_VALUES:
        return "bool"
    numbers = [_normalise_number(value) for value in values]
    if all(number is not None and _is_float(number) for number in numbers):
        return "float64"
    if all(_looks_like_date(value) for value in values):
        parsed = pd.to_datetime(values, errors="coerce", dayfirst=True, format="mixed")
        if parsed.notna().all():
            return "date"
    return "string"


def _is_float(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _looks_like_date(value: str) -> bool:
    value = value.strip()
    return bool(
        re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", value)
        or re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T].*)?", value)
        or re.fullmatch(r"\d{1,2}\s+[А-Яа-яЁёA-Za-z]+\s+\d{4}", value)
    )


_TRUE_VALUES = {"true", "1", "yes", "y", "да", "истина", "on", "+"}
_FALSE_VALUES = {"false", "0", "no", "n", "нет", "ложь", "off", "-"}


def _is_na_scalar(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def cast_series(series: pd.Series, dtype: str) -> tuple[pd.Series, CastWarning | None]:
    if dtype == "auto":
        dtype = infer_type(series)
    if dtype == "string":
        return (
            series.map(lambda value: None if _is_na_scalar(value) else str(value)),
            None,
        )
    if dtype in ("int64", "float64"):
        return _cast_numeric(series, dtype)
    if dtype == "bool":
        return _cast_bool(series)
    if dtype in ("date", "datetime"):
        return _cast_datetime(series, dtype)
    raise ValueError(f"Неизвестный тип данных: {dtype}")


def _cast_numeric(series: pd.Series, dtype: str) -> tuple[pd.Series, CastWarning | None]:
    values: list[Any] = []
    invalid: list[str] = []
    for value in series:
        normalised = _normalise_number(value)
        if normalised is None:
            values.append(None)
            continue
        try:
            number = float(normalised)
            if not math.isfinite(number):
                raise ValueError
            if dtype == "int64" and not number.is_integer():
                raise ValueError
            values.append(int(number) if dtype == "int64" else number)
        except ValueError:
            invalid.append(_text(value))
            values.append(None)
    if dtype == "int64":
        result = pd.Series(pd.array(values, dtype="Int64"), index=series.index)
    else:
        result = pd.Series(pd.array(values, dtype="Float64"), index=series.index)
    warning = None
    if invalid:
        warning = CastWarning(
            column=str(series.name or ""),
            dtype=dtype,
            invalid_count=len(invalid),
            examples=invalid[:5],
        )
    return result, warning


def _cast_bool(series: pd.Series) -> tuple[pd.Series, CastWarning | None]:
    values: list[Any] = []
    invalid: list[str] = []
    for value in series:
        text = _text(value).strip().casefold()
        if text == "":
            values.append(None)
        elif text in _TRUE_VALUES:
            values.append(True)
        elif text in _FALSE_VALUES:
            values.append(False)
        else:
            invalid.append(_text(value))
            values.append(None)
    result = pd.Series(pd.array(values, dtype="boolean"), index=series.index)
    warning = None
    if invalid:
        warning = CastWarning(
            column=str(series.name or ""),
            dtype="bool",
            invalid_count=len(invalid),
            examples=invalid[:5],
        )
    return result, warning


def _cast_datetime(series: pd.Series, dtype: str) -> tuple[pd.Series, CastWarning | None]:
    texts = series.map(lambda value: None if _blank(value) else _text(value).strip())
    parsed = pd.to_datetime(texts, errors="coerce", dayfirst=True, format="mixed")
    invalid_mask = texts.notna() & parsed.isna()
    invalid = [str(text) for text in texts[invalid_mask]]
    if dtype == "date":
        parsed = parsed.dt.normalize()
    warning = None
    if invalid:
        warning = CastWarning(
            column=str(series.name or ""),
            dtype=dtype,
            invalid_count=len(invalid),
            examples=invalid[:5],
        )
    return parsed, warning


def project_columns(
    frame: pd.DataFrame, configs: Sequence[ColumnConfig]
) -> tuple[pd.DataFrame, list[CastWarning]]:
    errors = validate_configs(configs)
    if errors:
        raise OperationError("\n".join(errors))

    data: dict[str, pd.Series] = {}
    warnings: list[CastWarning] = []
    for config in configs:
        if not config.enabled or config.source not in frame.columns:
            continue
        name = config.export_name()
        casted, warning = cast_series(frame[config.source], config.dtype)
        casted.name = name
        data[name] = casted.reset_index(drop=True)
        if warning is not None:
            warning.column = name
            warnings.append(warning)
    output = pd.DataFrame(data)
    output = output.reset_index(drop=True)
    return output, warnings


def build_pipeline(
    raw: pd.DataFrame,
    operations: Sequence[Operation],
    configs: Sequence[ColumnConfig],
) -> PipelineResult:
    processed = apply_operations(raw, operations)
    output, warnings = project_columns(processed, configs)
    return PipelineResult(processed=processed, output=output, warnings=warnings)


# ---------------------------------------------------------------------------
# Parquet export
# ---------------------------------------------------------------------------


def _arrow_array(series: pd.Series, dtype: str):
    import pyarrow as pa

    if dtype == "string":
        values = [None if pd.isna(value) else str(value) for value in series]
        return pa.array(values, type=pa.string())
    if dtype == "int64":
        values = [None if pd.isna(value) else int(value) for value in series]
        return pa.array(values, type=pa.int64())
    if dtype == "float64":
        values = [None if pd.isna(value) else float(value) for value in series]
        return pa.array(values, type=pa.float64())
    if dtype == "bool":
        values = [None if pd.isna(value) else bool(value) for value in series]
        return pa.array(values, type=pa.bool_())
    if dtype == "date":
        values = [None if pd.isna(value) else value.date() for value in series]
        return pa.array(values, type=pa.date32())
    if dtype == "datetime":
        values = [None if pd.isna(value) else value.to_pydatetime() for value in series]
        return pa.array(values, type=pa.timestamp("ms"))
    raise ValueError(f"Неизвестный тип данных: {dtype}")


def dataframe_to_arrow(frame: pd.DataFrame, configs: Sequence[ColumnConfig]):
    import pyarrow as pa

    arrays = []
    names = []
    for config in configs:
        if not config.enabled:
            continue
        name = config.export_name()
        dtype = config.dtype
        if dtype == "auto":
            dtype = infer_type(frame[name]) if name in frame.columns else "string"
        arrays.append(_arrow_array(frame[name], dtype))
        names.append(name)
    return pa.Table.from_arrays(arrays, names=names)


def write_parquet(
    frame: pd.DataFrame,
    configs: Sequence[ColumnConfig],
    destination: Path,
    compression: str = "snappy",
    metadata: dict[str, str] | None = None,
) -> None:
    import pyarrow.parquet as pq

    table = dataframe_to_arrow(frame, configs)
    if metadata:
        existing = table.schema.metadata or {}
        merged = dict(existing)
        merged.update({str(key): str(value).encode("utf-8") for key, value in metadata.items()})
        table = table.replace_schema_metadata(merged)

    compression_arg: str | None = None if compression == "none" else compression
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        pq.write_table(
            table,
            temporary,
            compression=compression_arg,
            use_dictionary=True,
            row_group_size=65_536,
        )
        temporary.replace(destination)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Conversion settings: save/load as JSON
# ---------------------------------------------------------------------------


class SettingsError(ValueError):
    """Raised when a settings file cannot be read or contains invalid data."""


@dataclass(slots=True)
class SourceSettings:
    file: str = ""
    encoding: str = AUTO
    delimiter: str = AUTO
    has_header: bool = True
    skip_rows: int = 0
    chunk_rows: int = 1_000
    loaded_rows: int = 0
    load_all: bool = False


@dataclass(slots=True)
class ConversionSettings:
    source: SourceSettings = field(default_factory=SourceSettings)
    operations: list[Operation] = field(default_factory=list)
    columns: list[ColumnConfig] = field(default_factory=list)
    compression: str = "snappy"
    preview_mode: str = "result"
    preview_limit: int = 500


def operation_to_dict(operation: Operation) -> dict[str, Any]:
    if isinstance(operation, FilterOperation):
        return {
            "type": "filter",
            "column": operation.column,
            "operator": operation.operator,
            "value": operation.value,
            "case_sensitive": operation.case_sensitive,
        }
    if isinstance(operation, TrimOperation):
        return {"type": "trim", "column": operation.column}
    if isinstance(operation, PrefixSuffixOperation):
        return {
            "type": "prefix_suffix",
            "column": operation.column,
            "mode": operation.mode,
            "text": operation.text,
            "case_sensitive": operation.case_sensitive,
        }
    if isinstance(operation, ReplaceOperation):
        return {
            "type": "replace",
            "column": operation.column,
            "find": operation.find,
            "replacement": operation.replacement,
            "use_regex": operation.use_regex,
            "case_sensitive": operation.case_sensitive,
        }
    if isinstance(operation, CleanOperation):
        return {
            "type": "clean",
            "column": operation.column,
            "mode": operation.mode,
            "value": operation.value,
            "case_sensitive": operation.case_sensitive,
        }
    if isinstance(operation, PythonFunctionOperation):
        return {
            "type": "python",
            "column": operation.column,
            "code": operation.code,
        }
    if isinstance(operation, SplitOperation):
        return {
            "type": "split",
            "column": operation.column,
            "mode": operation.mode,
            "parameter": operation.parameter,
            "new_columns": list(operation.new_columns),
            "keep_source": operation.keep_source,
            "trim_parts": operation.trim_parts,
        }
    if isinstance(operation, MergeOperation):
        return {
            "type": "merge",
            "columns": list(operation.columns),
            "delimiter": operation.delimiter,
            "new_name": operation.new_name,
            "keep_sources": operation.keep_sources,
        }
    raise SettingsError(
        f"Не удалось сохранить операцию неизвестного типа: {type(operation).__name__}."
    )


def operation_from_dict(data: Any, index: int = 0) -> Operation:
    context = f"Операция {index + 1}"
    if not isinstance(data, dict):
        raise SettingsError(f"{context}: ожидается JSON-объект.")
    kind = _read_str(data, "type", context, allow_empty=False)

    if kind == "filter":
        operator = _read_str(data, "operator", context, allow_empty=False)
        if operator not in FILTER_LABELS:
            raise SettingsError(f"{context}: неизвестное условие фильтра «{operator}».")
        value = _read_str(data, "value", context, default="")
        if operator not in FILTERS_WITHOUT_VALUE and value == "":
            raise SettingsError(f"{context}: для условия фильтра не указано значение.")
        if operator in FILTERS_NUMERIC:
            try:
                float((_normalise_number(value) or "").strip())
            except ValueError as exc:
                raise SettingsError(
                    f"{context}: значение числового фильтра должно быть числом."
                ) from exc
        return FilterOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            operator=operator,
            value=value,
            case_sensitive=_read_bool(data, "case_sensitive", context, default=False),
        )
    if kind == "trim":
        return TrimOperation(column=_read_str(data, "column", context, allow_empty=False))

    if kind == "prefix_suffix":
        mode = _read_str(data, "mode", context, allow_empty=False)
        if mode not in PREFIX_LABELS:
            raise SettingsError(f"{context}: неизвестное действие «{mode}».")
        return PrefixSuffixOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            mode=mode,
            text=_read_str(data, "text", context, allow_empty=False),
            case_sensitive=_read_bool(data, "case_sensitive", context, default=True),
        )

    if kind == "replace":
        use_regex = _read_bool(data, "use_regex", context, default=False)
        find = _read_str(data, "find", context, allow_empty=False)
        if use_regex:
            try:
                re.compile(find)
            except re.error as exc:
                raise SettingsError(
                    f"{context}: некорректное регулярное выражение: {exc}."
                ) from exc
        return ReplaceOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            find=find,
            replacement=_read_str(data, "replacement", context, default=""),
            use_regex=use_regex,
            case_sensitive=_read_bool(data, "case_sensitive", context, default=True),
        )

    if kind == "clean":
        mode = _read_str(data, "mode", context, allow_empty=False)
        if mode not in CLEAN_LABELS:
            raise SettingsError(f"{context}: неизвестный способ очистки «{mode}».")
        value = _read_str(data, "value", context, default="")
        if mode in CLEAN_VALUE_REQUIRED and value == "":
            raise SettingsError(f"{context}: для выбранной очистки не задан параметр.")
        if mode == "remove_sequences" and not [line for line in value.splitlines() if line != ""]:
            raise SettingsError(f"{context}: укажите хотя бы одну удаляемую последовательность.")
        if mode == "regex_remove":
            try:
                re.compile(value)
            except re.error as exc:
                raise SettingsError(
                    f"{context}: некорректное регулярное выражение: {exc}."
                ) from exc
        return CleanOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            mode=mode,
            value=value,
            case_sensitive=_read_bool(data, "case_sensitive", context, default=True),
        )

    if kind == "python":
        code = _read_str(data, "code", context, allow_empty=False)
        try:
            validate_transform_code(code)
        except OperationError as exc:
            raise SettingsError(f"{context}: {exc}") from exc
        return PythonFunctionOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            code=code,
        )

    if kind == "split":
        mode = _read_str(data, "mode", context, allow_empty=False)
        if mode not in SPLIT_LABELS:
            raise SettingsError(f"{context}: неизвестный способ разделения «{mode}».")
        parameter = _read_str(data, "parameter", context)
        if mode in ("delimiter", "regex") and parameter == "":
            raise SettingsError(f"{context}: не задан разделитель или выражение.")
        if mode == "width":
            try:
                width = int(parameter)
            except ValueError as exc:
                raise SettingsError(f"{context}: ширина должна быть целым числом.") from exc
            if width <= 0:
                raise SettingsError(f"{context}: ширина должна быть положительным числом.")
        if mode == "regex":
            try:
                re.compile(parameter)
            except re.error as exc:
                raise SettingsError(
                    f"{context}: некорректное регулярное выражение: {exc}."
                ) from exc
        new_columns = _read_str_list(data, "new_columns", context, required=True)
        if not new_columns:
            raise SettingsError(f"{context}: не указаны новые столбцы.")
        if len(set(new_columns)) != len(new_columns):
            raise SettingsError(f"{context}: названия новых столбцов должны быть уникальны.")
        return SplitOperation(
            column=_read_str(data, "column", context, allow_empty=False),
            mode=mode,
            parameter=parameter,
            new_columns=tuple(new_columns),
            keep_source=_read_bool(data, "keep_source", context, default=False),
            trim_parts=_read_bool(data, "trim_parts", context, default=True),
        )

    if kind == "merge":
        columns = _read_str_list(data, "columns", context, required=True)
        if len(columns) < 2:
            raise SettingsError(f"{context}: для объединения нужно минимум два столбца.")
        new_name = _read_str(data, "new_name", context, allow_empty=False).strip()
        if not new_name:
            raise SettingsError(f"{context}: не указано имя нового столбца.")
        return MergeOperation(
            columns=tuple(columns),
            delimiter=_read_str(data, "delimiter", context, default=", "),
            new_name=new_name,
            keep_sources=_read_bool(data, "keep_sources", context, default=False),
        )

    raise SettingsError(f"{context}: неизвестный тип операции «{kind}».")


def settings_to_dict(settings: ConversionSettings) -> dict[str, Any]:
    source = settings.source
    return {
        "format": SETTINGS_FORMAT,
        "version": SETTINGS_VERSION,
        "source": {
            "file": source.file,
            "encoding": source.encoding,
            "delimiter": source.delimiter,
            "has_header": source.has_header,
            "skip_rows": source.skip_rows,
            "chunk_rows": source.chunk_rows,
            "loaded_rows": source.loaded_rows,
            "load_all": source.load_all,
        },
        "operations": [operation_to_dict(operation) for operation in settings.operations],
        "columns": [
            {
                "source": column.source,
                "output": column.output,
                "dtype": column.dtype,
                "enabled": column.enabled,
            }
            for column in settings.columns
        ],
        "preview": {
            "mode": settings.preview_mode,
            "limit": settings.preview_limit,
        },
        "export": {
            "compression": settings.compression,
        },
    }


def settings_from_dict(data: Any) -> ConversionSettings:
    if not isinstance(data, dict):
        raise SettingsError("Файл настроек должен содержать JSON-объект.")
    if data.get("format") != SETTINGS_FORMAT:
        raise SettingsError(
            "Это не файл настроек CSV → Parquet: отсутствует или неверен формат "
            f"«{SETTINGS_FORMAT}»."
        )
    version = _read_int(data, "version", "Файл настроек", default=1, minimum=1)
    if version > SETTINGS_VERSION:
        raise SettingsError(
            f"Файл настроек создан более новой версией программы (версия {version}, "
            f"поддерживается до {SETTINGS_VERSION})."
        )

    source_data = data.get("source", {})
    if not isinstance(source_data, dict):
        raise SettingsError("Раздел «source» должен быть JSON-объектом.")
    encoding = _read_str(source_data, "encoding", "Источник", default=AUTO) or AUTO
    delimiter = _read_str(source_data, "delimiter", "Источник", default=AUTO)
    if delimiter == "":
        delimiter = AUTO
    if delimiter != AUTO and len(delimiter) != 1:
        raise SettingsError("Источник: разделитель должен состоять из одного символа.")
    source = SourceSettings(
        file=_read_str(source_data, "file", "Источник", default=""),
        encoding=encoding,
        delimiter=delimiter,
        has_header=_read_bool(source_data, "has_header", "Источник", default=True),
        skip_rows=_read_int(source_data, "skip_rows", "Источник", default=0, minimum=0),
        chunk_rows=_read_int(source_data, "chunk_rows", "Источник", default=1_000, minimum=1),
        loaded_rows=_read_int(source_data, "loaded_rows", "Источник", default=0, minimum=0),
        load_all=_read_bool(source_data, "load_all", "Источник", default=False),
    )

    raw_operations = data.get("operations", [])
    if not isinstance(raw_operations, list):
        raise SettingsError("Раздел «operations» должен быть массивом.")
    operations: list[Operation] = []
    for index, raw_operation in enumerate(raw_operations):
        operations.append(operation_from_dict(raw_operation, index))

    raw_columns = data.get("columns", [])
    if not isinstance(raw_columns, list):
        raise SettingsError("Раздел «columns» должен быть массивом.")
    columns: list[ColumnConfig] = []
    for index, raw_column in enumerate(raw_columns):
        context = f"Столбец {index + 1}"
        if not isinstance(raw_column, dict):
            raise SettingsError(f"{context}: ожидается JSON-объект.")
        source_name = _read_str(raw_column, "source", context, allow_empty=False)
        dtype = _read_str(raw_column, "dtype", context, default="string")
        if dtype not in TYPE_LABELS:
            raise SettingsError(f"{context}: неизвестный тип данных «{dtype}».")
        columns.append(
            ColumnConfig(
                source=source_name,
                output=_read_str(raw_column, "output", context, default=source_name),
                dtype=dtype,
                enabled=_read_bool(raw_column, "enabled", context, default=True),
            )
        )

    preview_data = data.get("preview", {})
    if not isinstance(preview_data, dict):
        raise SettingsError("Раздел «preview» должен быть JSON-объектом.")
    preview_mode = _read_str(preview_data, "mode", "Предпросмотр", default="result")
    if preview_mode not in {"result", "processed", "raw"}:
        raise SettingsError(f"Предпросмотр: неизвестный режим «{preview_mode}».")
    preview_limit = _read_int(preview_data, "limit", "Предпросмотр", default=500, minimum=1)

    export_data = data.get("export", {})
    if not isinstance(export_data, dict):
        raise SettingsError("Раздел «export» должен быть JSON-объектом.")
    compression = _read_str(export_data, "compression", "Экспорт", default="snappy")
    if compression not in COMPRESSION_VALUES:
        raise SettingsError(f"Экспорт: неизвестный способ сжатия «{compression}».")

    return ConversionSettings(
        source=source,
        operations=operations,
        columns=columns,
        compression=compression,
        preview_mode=preview_mode,
        preview_limit=preview_limit,
    )


def save_settings_file(settings: ConversionSettings, destination: Path) -> None:
    payload = settings_to_dict(settings)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        temporary.replace(destination)
    except OSError as exc:
        raise SettingsError(f"Не удалось сохранить настройки: {exc}") from exc
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def load_settings_file(path: Path) -> ConversionSettings:
    source = Path(path)
    try:
        raw_text = source.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise SettingsError(f"Файл настроек не найден: {source}") from exc
    except UnicodeDecodeError as exc:
        raise SettingsError("Файл настроек должен быть в кодировке UTF-8.") from exc
    except OSError as exc:
        raise SettingsError(f"Не удалось прочитать файл настроек: {exc}") from exc
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SettingsError(
            f"Некорректный JSON: {exc.msg} (строка {exc.lineno}, столбец {exc.colno})."
        ) from exc
    return settings_from_dict(payload)


_MISSING = object()


def _read_str(
    data: dict[str, Any],
    key: str,
    context: str,
    default: Any = _MISSING,
    allow_empty: bool = True,
) -> str:
    value = data.get(key, _MISSING)
    if value is _MISSING:
        if default is _MISSING:
            raise SettingsError(f"{context}: отсутствует обязательное поле «{key}».")
        value = default
    if not isinstance(value, str):
        raise SettingsError(f"{context}: поле «{key}» должно быть строкой.")
    if not allow_empty and not value.strip():
        raise SettingsError(f"{context}: поле «{key}» не может быть пустым.")
    return value


def _read_bool(data: dict[str, Any], key: str, context: str, default: bool = False) -> bool:
    value = data.get(key, _MISSING)
    if value is _MISSING:
        return default
    if not isinstance(value, bool):
        raise SettingsError(f"{context}: поле «{key}» должно быть true или false.")
    return value


def _read_int(
    data: dict[str, Any],
    key: str,
    context: str,
    default: int = 0,
    minimum: int | None = None,
) -> int:
    value = data.get(key, _MISSING)
    if value is _MISSING:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"{context}: поле «{key}» должно быть целым числом.")
    if minimum is not None and value < minimum:
        raise SettingsError(f"{context}: поле «{key}» должно быть не меньше {minimum}.")
    return value


def _read_str_list(
    data: dict[str, Any],
    key: str,
    context: str,
    required: bool = False,
) -> list[str]:
    value = data.get(key, _MISSING)
    if value is _MISSING:
        if required:
            raise SettingsError(f"{context}: отсутствует обязательное поле «{key}».")
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise SettingsError(f"{context}: поле «{key}» должно быть массивом непустых строк.")
    return list(value)
