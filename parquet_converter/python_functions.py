"""User-defined Python functions: storage, validation and testing.

A function library is a JSON file with a list of named functions.  Each function
defines ``transform(value)`` and may carry sample test values.  The library is
used by the graphical constructor: functions created in the library manager are
available in the "Функция Python…" operation and are saved with conversion
settings as well.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import OperationError, compile_transform, validate_transform_code

LIBRARY_FORMAT = "csv2parquet-functions"
LIBRARY_VERSION = 1


class FunctionLibraryError(ValueError):
    """Raised when a function library file cannot be read or is invalid."""


@dataclass(slots=True)
class UserFunction:
    """A named user-defined function for processing column values."""

    name: str
    code: str
    description: str = ""
    tests: tuple[str, ...] = ()


@dataclass(slots=True)
class FunctionTestResult:
    value: str
    output: str
    error: str | None = None


def format_test_output(value: Any) -> str:
    if value is None:
        return "None (NULL)"
    if value == "":
        return '"" (пустая строка)'
    return str(value)


def run_function_tests(function: UserFunction) -> list[FunctionTestResult]:
    """Compile ``function.code`` and run it on all stored test values.

    The semantics match the converter: blank values are not passed to
    ``transform`` and remain unchanged; non-empty values are converted to text.
    Raises ``OperationError`` if the code cannot be compiled.
    """
    compiled = compile_transform(function.code)
    results: list[FunctionTestResult] = []
    for value in function.tests:
        if value.strip() == "":
            results.append(FunctionTestResult(value, "— (пустое значение не изменяется)", None))
            continue
        try:
            output = compiled(value)
            results.append(FunctionTestResult(value, format_test_output(output), None))
        except Exception as exc:  # error text is shown in the UI table
            message = f"{type(exc).__name__}: {exc}"
            results.append(FunctionTestResult(value, f"Ошибка: {message}", message))
    return results


def library_to_dict(functions: Sequence[UserFunction]) -> dict[str, Any]:
    return {
        "format": LIBRARY_FORMAT,
        "version": LIBRARY_VERSION,
        "functions": [
            {
                "name": function.name,
                "description": function.description,
                "code": function.code,
                "tests": list(function.tests),
            }
            for function in functions
        ],
    }


def library_from_dict(data: Any) -> list[UserFunction]:
    if not isinstance(data, dict):
        raise FunctionLibraryError("Файл библиотеки должен содержать JSON-объект.")
    if data.get("format") != LIBRARY_FORMAT:
        raise FunctionLibraryError(
            "Это не файл библиотеки Python-функций: отсутствует или неверен формат "
            f"«{LIBRARY_FORMAT}»."
        )
    version = data.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise FunctionLibraryError("Версия библиотеки должна быть целым числом.")
    if version > LIBRARY_VERSION:
        raise FunctionLibraryError(
            f"Библиотека создана более новой версией программы (версия {version}, "
            f"поддерживается до {LIBRARY_VERSION})."
        )
    raw_functions = data.get("functions")
    if not isinstance(raw_functions, list):
        raise FunctionLibraryError("Раздел «functions» должен быть массивом.")

    functions: list[UserFunction] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_functions):
        context = f"Функция {index + 1}"
        if not isinstance(raw, dict):
            raise FunctionLibraryError(f"{context}: ожидается JSON-объект.")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise FunctionLibraryError(f"{context}: не указано имя функции.")
        name = name.strip()
        key = name.casefold()
        if key in seen:
            raise FunctionLibraryError(f"{context}: имя «{name}» уже используется.")
        seen.add(key)

        description = raw.get("description", "")
        if not isinstance(description, str):
            raise FunctionLibraryError(f"{context}: описание должно быть строкой.")
        code = raw.get("code")
        if not isinstance(code, str) or not code.strip():
            raise FunctionLibraryError(f"{context}: не указан код функции.")
        try:
            validate_transform_code(code)
        except OperationError as exc:
            raise FunctionLibraryError(f"{context} («{name}»): {exc}") from exc

        raw_tests = raw.get("tests", [])
        if not isinstance(raw_tests, list) or any(not isinstance(item, str) for item in raw_tests):
            raise FunctionLibraryError(f"{context}: поле «tests» должно быть массивом строк.")
        functions.append(
            UserFunction(
                name=name,
                code=code,
                description=description.strip(),
                tests=tuple(raw_tests),
            )
        )
    return functions


def save_library_file(functions: Sequence[UserFunction], destination: Path) -> None:
    payload = library_to_dict(functions)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        temporary.replace(destination)
    except OSError as exc:
        raise FunctionLibraryError(f"Не удалось сохранить библиотеку функций: {exc}") from exc
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def load_library_file(path: Path) -> list[UserFunction]:
    source = Path(path)
    try:
        raw_text = source.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise FunctionLibraryError(f"Файл библиотеки не найден: {source}") from exc
    except UnicodeDecodeError as exc:
        raise FunctionLibraryError("Файл библиотеки должен быть в кодировке UTF-8.") from exc
    except OSError as exc:
        raise FunctionLibraryError(f"Не удалось прочитать файл библиотеки: {exc}") from exc
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise FunctionLibraryError(
            f"Некорректный JSON: {exc.msg} (строка {exc.lineno}, столбец {exc.colno})."
        ) from exc
    return library_from_dict(payload)
