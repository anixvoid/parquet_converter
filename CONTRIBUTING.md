# Участие в разработке

Спасибо за интерес к проекту! Ниже — короткие правила, которые помогут быстро
начать работу.

## Окружение

Требуется Python 3.10+.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Установка в editable-режиме добавляет команду `csv-parquet-converter`, а также
позволяет запускать приложение через `python main.py` или
`python -m parquet_converter`.

## Проверки перед PR

```powershell
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
```

Если менялся интерфейс, приложите к PR краткое описание изменений и, при
необходимости, новый скриншот. Для ручной проверки удобно использовать
кнопку **«Демо-сценарий»**.

## Структура кода

| Файл | Назначение |
|---|---|
| `parquet_converter/core.py` | чтение CSV, операции, типы, Parquet, JSON-настройки |
| `parquet_converter/transforms.py` | Python-функции преобразований столбцов |
| `parquet_converter/python_functions.py` | библиотека пользовательских функций и тесты |
| `parquet_converter/function_studio.py` | окно библиотеки и тест-запусков |
| `parquet_converter/dialogs.py` | диалоги операций и экспорта |
| `parquet_converter/main_window.py` | главное окно и модель предпросмотра |
| `parquet_converter/theme.py` | QSS-оформление |
| `parquet_converter/app.py` | запуск `QApplication`, локализация, entry point |

## Правила

- Соблюдайте форматирование Ruff (`line-length = 100`).
- Новую бизнес-логику выносите в `core.py`, `transforms.py` или
  `python_functions.py` и покрывайте тестами из `tests/`.
- Пользовательский Python-код из библиотеки функций выполняется локально в
  ограниченном окружении; не добавляйте обход ограничений импорта.
- Не коммитьте сгенерированные файлы: `*.parquet`, `*.settings.json`,
  `python_functions.json`, `dist/`, `.venv/`, кэши.
- Не включайте в PR персональные данные и реальные CSV-файлы пользователей.
- Коммиты и PR оформляйте на русском или английском языке; заголовок PR
  должен кратко описывать изменение.

## Сообщения об ошибках

Приложите версию Python, ОС, версии `PySide6`, `pandas`, `pyarrow` и шаги для
воспроизведения. Если ошибка связана с CSV, по возможности приложите небольшой
обезличенный пример.
