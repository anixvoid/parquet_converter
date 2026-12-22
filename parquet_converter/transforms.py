"""Pure Python column transformations.

Every public function in this module accepts a :class:`pandas.Series` (one
column) and returns a new ``Series`` with the transformed values.  Missing and
blank values are preserved by the cleaning functions, so a transformation never
accidentally turns ``NULL`` or an empty string into text.

The same functions power the graphical constructor and can be used directly
from Python code::

    from parquet_converter import transforms

    df["phone"] = transforms.digits_to_int(df["phone"])
    df["street"] = transforms.remove_sequences(df["street"], ["ул.", "г."])
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import pandas as pd

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _is_blank(value: Any) -> bool:
    if _is_missing(value):
        return True
    return str(value).strip() == ""


def _text(value: Any) -> str:
    return "" if _is_missing(value) else str(value)


def _map_non_missing(series: pd.Series, function: Callable[[str], Any]) -> pd.Series:
    """Apply ``function`` to every non-NULL value (whitespace is kept)."""

    def apply(value: Any) -> Any:
        if _is_missing(value):
            return value
        return function(_text(value))

    return series.map(apply)


def _map_non_blank(series: pd.Series, function: Callable[[str], Any]) -> pd.Series:
    """Apply ``function`` to non-empty values, preserving NULL and blank cells."""

    def apply(value: Any) -> Any:
        if _is_blank(value):
            return value
        return function(_text(value))

    return series.map(apply)


def _normalise_sequences(sequences: str | Iterable[str]) -> list[str]:
    if isinstance(sequences, str):
        items = [line for line in sequences.splitlines() if line != ""]
    else:
        items = [str(item) for item in sequences if str(item) != ""]
    if not items:
        raise ValueError("Укажите хотя бы одну последовательность для удаления.")
    unique = list(dict.fromkeys(items))
    # Longer sequences are removed first: "ул. " should win over "ул.".
    return sorted(unique, key=len, reverse=True)


# ---------------------------------------------------------------------------
# Cleaning / character selection
# ---------------------------------------------------------------------------


def keep_digits(series: pd.Series) -> pd.Series:
    """Keep only ASCII digits 0-9, e.g. ``+7 (495) 123-45-67`` → ``74951234567``."""
    return _map_non_blank(series, lambda value: re.sub(r"[^0-9]", "", value))


def keep_letters(series: pd.Series) -> pd.Series:
    """Keep only Unicode letters, removing digits, spaces, punctuation and symbols."""
    return _map_non_blank(series, lambda value: re.sub(r"[\W\d_]", "", value))


def keep_alphanumeric(series: pd.Series) -> pd.Series:
    """Keep only Unicode letters and digits."""
    return _map_non_blank(series, lambda value: re.sub(r"[\W_]", "", value))


def digits_to_int(series: pd.Series) -> pd.Series:
    """Keep only digits and convert the result to nullable ``Int64``.

    Values such as ``+7 (495) 123-45-67`` become ``74951234567``.  Empty
    values, values without digits and too-large numbers become ``pd.NA``.
    """
    cleaned = keep_digits(series)

    def convert(value: Any) -> Any:
        if _is_missing(value):
            return pd.NA
        text = _text(value)
        if not re.fullmatch(r"[0-9]+", text):
            return pd.NA
        try:
            return int(text)
        except (ValueError, OverflowError):
            return pd.NA

    return pd.Series(
        pd.array([convert(value) for value in cleaned], dtype="Int64"),
        index=series.index,
        name=series.name,
    )


def remove_spaces(series: pd.Series) -> pd.Series:
    """Remove all whitespace characters (spaces, tabs, line breaks)."""
    return _map_non_blank(series, lambda value: re.sub(r"\s+", "", value))


def remove_punctuation(series: pd.Series) -> pd.Series:
    """Remove punctuation characters (Unicode categories beginning with ``P``)."""
    return _map_non_blank(
        series,
        lambda value: "".join(
            char for char in value if not unicodedata.category(char).startswith("P")
        ),
    )


def keep_only_chars(series: pd.Series, chars: str) -> pd.Series:
    """Keep only characters listed in ``chars`` and drop everything else."""
    allowed = set(chars)
    return _map_non_blank(series, lambda value: "".join(ch for ch in value if ch in allowed))


def remove_chars(series: pd.Series, chars: str) -> pd.Series:
    """Remove every character listed in ``chars``."""
    removed = set(chars)
    return _map_non_blank(series, lambda value: "".join(ch for ch in value if ch not in removed))


def remove_sequences(
    series: pd.Series,
    sequences: str | Iterable[str],
    case_sensitive: bool = True,
) -> pd.Series:
    """Remove literal sequences from values.

    ``sequences`` may be a list of strings or a multi-line string (one sequence
    per line).  Spaces inside a sequence are significant, so ``"ул. "`` removes
    the prefix together with its trailing space.  Longer sequences are applied
    first, which avoids leaving fragments when one sequence contains another.
    """
    items = _normalise_sequences(sequences)
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.compile("|".join(re.escape(item) for item in items), flags)
    return _map_non_blank(series, lambda value: pattern.sub("", value))


def remove_regex(series: pd.Series, pattern: str) -> pd.Series:
    """Remove everything matching the regular expression ``pattern``."""
    if not pattern:
        raise ValueError("Регулярное выражение не может быть пустым.")
    regex = re.compile(pattern)
    return _map_non_blank(series, lambda value: regex.sub("", value))


# ---------------------------------------------------------------------------
# Text, prefixes/suffixes and replacement
# ---------------------------------------------------------------------------


def strip_text(series: pd.Series) -> pd.Series:
    """Strip leading and trailing whitespace (whitespace-only cells become empty)."""
    return _map_non_missing(series, lambda value: value.strip())


def lowercase(series: pd.Series) -> pd.Series:
    """Convert non-empty values to lower case."""
    return _map_non_blank(series, lambda value: value.lower())


def uppercase(series: pd.Series) -> pd.Series:
    """Convert non-empty values to upper case."""
    return _map_non_blank(series, lambda value: value.upper())


def capitalize(series: pd.Series) -> pd.Series:
    """Capitalise the first character and lower-case the rest."""
    return _map_non_blank(series, lambda value: value.capitalize())


def normalize_spaces(series: pd.Series) -> pd.Series:
    """Collapse consecutive whitespace and strip the edges of each value."""
    return _map_non_blank(series, lambda value: " ".join(value.split()))


def add_prefix(series: pd.Series, text: str) -> pd.Series:
    """Prepend ``text`` to every non-empty value."""
    return _map_non_blank(series, lambda value: text + value)


def add_suffix(series: pd.Series, text: str) -> pd.Series:
    """Append ``text`` to every non-empty value."""
    return _map_non_blank(series, lambda value: value + text)


def remove_prefix(series: pd.Series, text: str, case_sensitive: bool = True) -> pd.Series:
    """Remove ``text`` from the beginning of values that start with it."""
    if text == "":
        return series.map(lambda value: value)

    def transform(value: str) -> str:
        left = value if case_sensitive else value.casefold()
        right = text if case_sensitive else text.casefold()
        return value[len(text) :] if left.startswith(right) else value

    return _map_non_blank(series, transform)


def remove_suffix(series: pd.Series, text: str, case_sensitive: bool = True) -> pd.Series:
    """Remove ``text`` from the end of values that end with it."""
    if text == "":
        return series.map(lambda value: value)

    def transform(value: str) -> str:
        left = value if case_sensitive else value.casefold()
        right = text if case_sensitive else text.casefold()
        return value[: len(value) - len(text)] if left.endswith(right) else value

    return _map_non_blank(series, transform)


def replace_literal(
    series: pd.Series,
    find: str,
    replacement: str = "",
    case_sensitive: bool = True,
) -> pd.Series:
    """Replace all literal occurrences of ``find`` with ``replacement``."""
    if find == "":
        raise ValueError("Строка для замены не может быть пустой.")
    flags = 0 if case_sensitive else re.IGNORECASE
    regex = re.compile(re.escape(find), flags)
    return _map_non_blank(series, lambda value: regex.sub(lambda _match: replacement, value))


def replace_regex(
    series: pd.Series,
    pattern: str,
    replacement: str = "",
    case_sensitive: bool = True,
) -> pd.Series:
    """Replace matches of a regular expression (backreferences are supported)."""
    if pattern == "":
        raise ValueError("Регулярное выражение не может быть пустым.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"Некорректное регулярное выражение: {exc}") from exc
    return _map_non_blank(series, lambda value: regex.sub(replacement, value))


def apply_python_function(series: pd.Series, function: Callable[[str], Any]) -> pd.Series:
    """Apply an arbitrary Python callable to every non-empty value of a column."""
    return _map_non_blank(series, function)


# ---------------------------------------------------------------------------
# Registry for programmatic access
# ---------------------------------------------------------------------------

TRANSFORMS: dict[str, Callable[..., pd.Series]] = {
    "keep_digits": keep_digits,
    "keep_letters": keep_letters,
    "keep_alphanumeric": keep_alphanumeric,
    "digits_to_int": digits_to_int,
    "remove_spaces": remove_spaces,
    "remove_punctuation": remove_punctuation,
    "keep_only_chars": keep_only_chars,
    "remove_chars": remove_chars,
    "remove_sequences": remove_sequences,
    "remove_regex": remove_regex,
    "strip_text": strip_text,
    "lowercase": lowercase,
    "uppercase": uppercase,
    "capitalize": capitalize,
    "normalize_spaces": normalize_spaces,
    "add_prefix": add_prefix,
    "add_suffix": add_suffix,
    "remove_prefix": remove_prefix,
    "remove_suffix": remove_suffix,
    "replace_literal": replace_literal,
    "replace_regex": replace_regex,
}


def apply_transform(series: pd.Series, name: str, **parameters: Any) -> pd.Series:
    """Apply a registered transformation by name.

    Examples
    --------
    >>> apply_transform(df["phone"], "keep_digits")  # doctest: +SKIP
    >>> apply_transform(df["street"], "remove_sequences", sequences=["ул.", "г."])  # doctest: +SKIP
    """
    try:
        function = TRANSFORMS[name]
    except KeyError as exc:
        available = ", ".join(sorted(TRANSFORMS))
        raise ValueError(f"Неизвестное преобразование «{name}». Доступны: {available}.") from exc
    return function(series, **parameters)


# ---------------------------------------------------------------------------
# Ready-to-use Python functions for the GUI
# ---------------------------------------------------------------------------


DEFAULT_PYTHON_FUNCTION = """def transform(value):
    # value — непустая строка; верните новое значение
    return value
"""


@dataclass(frozen=True, slots=True)
class PythonPreset:
    title: str
    code: str


PYTHON_FUNCTION_PRESETS: tuple[PythonPreset, ...] = (
    PythonPreset(
        "Только цифры 0–9 (телефон)",
        """def transform(value):
    return re.sub(r"[^0-9]", "", value)
""",
    ),
    PythonPreset(
        "Удалить последовательности (ул., г., д., пр-т)",
        """def transform(value):
    for token in ("ул.", "г.", "д.", "пр-т"):
        value = value.replace(token, "")
    return " ".join(value.split())
""",
    ),
    PythonPreset(
        "Удалить знаки пунктуации",
        """def transform(value):
    return "".join(
        ch for ch in value
        if not unicodedata.category(ch).startswith("P")
    )
""",
    ),
    PythonPreset(
        "Оставить буквы и цифры",
        """def transform(value):
    return re.sub(r"[\\W_]", "", value)
""",
    ),
    PythonPreset(
        "Нормализовать пробелы",
        """def transform(value):
    return " ".join(value.split())
""",
    ),
    PythonPreset(
        "Нижний регистр",
        """def transform(value):
    return value.lower()
""",
    ),
    PythonPreset(
        "Верхний регистр",
        """def transform(value):
    return value.upper()
""",
    ),
    PythonPreset(
        "Телефон в целое число",
        """def transform(value):
    digits = re.sub(r"[^0-9]", "", value)
    return int(digits) if digits else None
""",
    ),
)
