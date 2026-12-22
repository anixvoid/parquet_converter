"""Core tests that do not require a Qt display."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from parquet_converter import transforms as tx
from parquet_converter.core import (
    CastWarning,
    CleanOperation,
    ColumnConfig,
    ConversionSettings,
    CsvChunkLoader,
    CsvOptions,
    FilterOperation,
    MergeOperation,
    OperationError,
    PrefixSuffixOperation,
    PythonFunctionOperation,
    ReplaceOperation,
    SettingsError,
    SourceSettings,
    SplitOperation,
    TrimOperation,
    build_pipeline,
    cast_series,
    compile_transform,
    detect_delimiter,
    detect_encoding,
    load_settings_file,
    operation_from_dict,
    operation_to_dict,
    project_columns,
    save_settings_file,
    settings_from_dict,
    settings_to_dict,
    validate_configs,
    validate_transform_code,
    write_parquet,
)
from parquet_converter.python_functions import (
    FunctionLibraryError,
    UserFunction,
    library_from_dict,
    library_to_dict,
    load_library_file,
    run_function_tests,
    save_library_file,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "examples" / "addresses.csv"


class CsvLoaderTests(unittest.TestCase):
    def test_packaged_sample_matches_repository_example(self) -> None:
        packaged = ROOT / "parquet_converter" / "data" / "addresses.csv"
        self.assertTrue(packaged.is_file())
        self.assertEqual(packaged.read_bytes(), SAMPLE.read_bytes())

    def test_detects_and_loads_sample_in_chunks(self) -> None:
        loader = CsvChunkLoader(CsvOptions(SAMPLE, chunk_rows=10))
        first = loader.start()
        self.assertEqual(loader.resolved_encoding, "utf-8")
        self.assertEqual(loader.resolved_delimiter, ";")
        self.assertEqual(first.shape, (10, 11))
        self.assertIn("street", first.columns)
        second = loader.next_chunk()
        self.assertIsNotNone(second)
        self.assertEqual(second.shape, (10, 11))
        self.assertEqual(loader.columns, list(first.columns))
        loader.close()

    def test_cp1251_and_custom_delimiter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv"
            path.write_bytes("имя|город\nИван|Москва\n".encode("cp1251"))
            self.assertEqual(detect_encoding(path), "cp1251")
            self.assertEqual(detect_delimiter(path, "cp1251"), "|")
            with CsvChunkLoader(CsvOptions(path, chunk_rows=10)) as loader:
                frame = loader.start()
                self.assertEqual(list(frame.columns), ["имя", "город"])
                self.assertEqual(frame.iloc[0]["город"], "Москва")

    def test_without_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "no_header.csv"
            path.write_text("1;Иван\n2;Мария\n", encoding="utf-8")
            with CsvChunkLoader(CsvOptions(path, has_header=False, chunk_rows=10)) as loader:
                frame = loader.start()
                self.assertEqual(list(frame.columns), ["Столбец 1", "Столбец 2"])
                self.assertEqual(frame.iloc[1, 1], "Мария")

    def test_sequential_chunks_and_exhaustion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.csv"
            path.write_text(
                "id;value\n" + "".join(f"{i};v{i}\n" for i in range(1, 26)),
                encoding="utf-8",
            )
            with CsvChunkLoader(CsvOptions(path, chunk_rows=10)) as loader:
                first = loader.start()
                second = loader.next_chunk()
                third = loader.next_chunk()
                self.assertEqual((len(first), len(second), len(third)), (10, 10, 5))
                self.assertTrue(loader.exhausted)
                self.assertIsNone(loader.next_chunk())

    def test_skip_preamble(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "preamble.csv"
            path.write_text(
                "Выгрузка от 01.01.2026\nИсточник: CRM\nid;value\n1;первая\n2;вторая\n",
                encoding="utf-8",
            )
            with CsvChunkLoader(CsvOptions(path, skip_rows=2, chunk_rows=10)) as loader:
                frame = loader.start()
                self.assertEqual(list(frame.columns), ["id", "value"])
                self.assertEqual(len(frame), 2)


class OperationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loader = CsvChunkLoader(CsvOptions(SAMPLE, chunk_rows=100))
        cls.frame = loader.start()
        loader.close()

    def test_filter_empty_and_numeric(self) -> None:
        non_empty = FilterOperation("street", "not_empty").apply(self.frame)
        self.assertEqual(len(non_empty), 28)
        empty = FilterOperation("street", "empty").apply(self.frame)
        self.assertEqual(len(empty), 2)
        ids = FilterOperation("id", "gt", "25").apply(self.frame)
        self.assertEqual(len(ids), 5)

    def test_prefix_suffix_and_trim(self) -> None:
        removed = PrefixSuffixOperation("street", "remove_prefix", "ул. ").apply(self.frame)
        self.assertEqual(removed.loc[0, "street"], "Ленина")
        added = PrefixSuffixOperation("street", "add_prefix", "ул. ").apply(self.frame)
        self.assertEqual(added.loc[1, "street"], "ул. Невский проспект")
        suffix = PrefixSuffixOperation("house", "add_suffix", "А").apply(self.frame)
        self.assertEqual(suffix.loc[0, "house"], "12А")
        trimmed = TrimOperation("comment").apply(pd.DataFrame({"comment": ["  текст  ", "", None]}))
        self.assertEqual(trimmed.loc[0, "comment"], "текст")

    def test_replace(self) -> None:
        result = ReplaceOperation("city", "Москва", "МСК").apply(self.frame)
        self.assertEqual(result.loc[0, "city"], "МСК")
        regex = ReplaceOperation("phone", r"\+7\s*", "8 ", use_regex=True).apply(self.frame)
        self.assertTrue(regex.loc[0, "phone"].startswith("8 (495)"))

    def test_clean_remove_sequences(self) -> None:
        streets = pd.DataFrame(
            {
                "street": [
                    "ул. Ленина",
                    "г. Казань, ул. Баумана",
                    "пр-т Мира",
                    "УЛ. Мира",
                    "",
                    None,
                ]
            }
        )
        result = CleanOperation(
            "street", "remove_sequences", "ул. \nг. ", case_sensitive=False
        ).apply(streets)
        self.assertEqual(result.loc[0, "street"], "Ленина")
        self.assertEqual(result.loc[1, "street"], "Казань, Баумана")
        self.assertEqual(result.loc[2, "street"], "пр-т Мира")
        self.assertEqual(result.loc[3, "street"], "Мира")
        self.assertEqual(result.loc[4, "street"], "")
        self.assertTrue(pd.isna(result.loc[5, "street"]))

        # A longer sequence wins and its space is removed too.
        both = CleanOperation("street", "remove_sequences", "ул.\nул. ").apply(
            pd.DataFrame({"street": ["ул. Ленина"]})
        )
        self.assertEqual(both.loc[0, "street"], "Ленина")
        with self.assertRaises(OperationError):
            CleanOperation("street", "remove_sequences", "\n\n").apply(streets)

    def test_python_function_operation(self) -> None:
        code = 'def transform(value):\n    return re.sub(r"[^0-9]", "", value)\n'
        processed = PythonFunctionOperation("phone", code).apply(self.frame)
        self.assertEqual(processed.loc[0, "phone"], "74951234567")
        self.assertEqual(processed.loc[1, "phone"], "78127654321")
        self.assertEqual(processed.loc[2, "phone"], "")
        output, warnings = project_columns(processed, [ColumnConfig("phone", "phone", "int64")])
        self.assertEqual(warnings, [])
        self.assertEqual(int(output.loc[0, "phone"]), 7_495_123_45_67)
        self.assertTrue(pd.isna(output.loc[2, "phone"]))

        reverse = PythonFunctionOperation(
            "city", "def transform(value):\n    return value[::-1]\n"
        ).apply(pd.DataFrame({"city": ["Москва", "", None]}))
        self.assertEqual(reverse.loc[0, "city"], "авксоМ")
        self.assertEqual(reverse.loc[1, "city"], "")
        self.assertTrue(pd.isna(reverse.loc[2, "city"]))

        with self.assertRaises(OperationError):
            PythonFunctionOperation("phone", "это не код").apply(self.frame)
        with self.assertRaises(OperationError):
            PythonFunctionOperation("phone", "x = 1").apply(self.frame)
        with self.assertRaises(OperationError):
            PythonFunctionOperation("phone", "def transform(value):\n    return 1 / 0\n").apply(
                self.frame
            )
        with self.assertRaises(OperationError):
            PythonFunctionOperation(
                "phone", "import os\ndef transform(value):\n    return value\n"
            ).apply(self.frame)
        with self.assertRaises(OperationError):
            validate_transform_code("async def transform(value):\n    return value\n")

    def test_transform_function_library(self) -> None:
        series = pd.Series(["+7 (495) 123-45-67", "", None, "abc-123"], name="value")
        digits = tx.keep_digits(series)
        self.assertEqual(digits.loc[0], "74951234567")
        self.assertEqual(digits.loc[1], "")
        self.assertTrue(pd.isna(digits.loc[2]))
        self.assertEqual(digits.loc[3], "123")

        streets = pd.Series(["ул. Ленина", "г. Казань, ул. Баумана", "пр-т Мира"])
        removed = tx.remove_sequences(streets, ["ул. ", "г. "])
        self.assertEqual(removed.tolist(), ["Ленина", "Казань, Баумана", "пр-т Мира"])
        self.assertEqual(
            tx.apply_transform(streets, "remove_sequences", sequences=["ул. ", "г. "]).tolist(),
            ["Ленина", "Казань, Баумана", "пр-т Мира"],
        )
        self.assertEqual(
            tx.remove_prefix(pd.Series(["УЛ. Мира"]), "ул. ", case_sensitive=False).loc[0],
            "Мира",
        )
        self.assertEqual(tx.remove_suffix(pd.Series(["Москва-город"]), "-город").loc[0], "Москва")
        self.assertEqual(tx.lowercase(pd.Series(["АБВ"])).loc[0], "абв")
        self.assertEqual(tx.uppercase(pd.Series(["абв"])).loc[0], "АБВ")
        self.assertEqual(tx.normalize_spaces(pd.Series(["  a   b  "])).loc[0], "a b")
        self.assertEqual(tx.strip_text(pd.Series(["  a  "])).loc[0], "a")
        self.assertEqual(tx.replace_literal(pd.Series(["a.b"]), "a.b", r"\1").loc[0], r"\1")
        ints = tx.digits_to_int(pd.Series(["+7 (495) 123-45-67", "", None, "abc", "007"]))
        self.assertEqual(str(ints.dtype), "Int64")
        self.assertEqual(int(ints.iloc[0]), 7_495_123_45_67)
        self.assertTrue(pd.isna(ints.iloc[1]))
        self.assertTrue(pd.isna(ints.iloc[2]))
        self.assertTrue(pd.isna(ints.iloc[3]))
        self.assertEqual(int(ints.iloc[4]), 7)
        self.assertEqual(
            int(tx.apply_transform(pd.Series(["+7 (495) 123-45-67"]), "digits_to_int").iloc[0]),
            7_495_123_45_67,
        )
        self.assertEqual(tx.remove_punctuation(pd.Series(["а, б! (в)"])).loc[0], "а б в")
        self.assertEqual(tx.keep_alphanumeric(pd.Series(["а-б 1!"])).loc[0], "аб1")
        self.assertEqual(tx.keep_letters(pd.Series(["а-б 1!"])).loc[0], "аб")
        self.assertEqual(tx.apply_transform(pd.Series(["  a  "]), "strip_text").loc[0], "a")
        self.assertIn("keep_digits", tx.TRANSFORMS)
        with self.assertRaises(ValueError):
            tx.apply_transform(series, "no_such_transform")

    def test_python_function_presets_compile(self) -> None:
        self.assertGreaterEqual(len(tx.PYTHON_FUNCTION_PRESETS), 6)
        for preset in tx.PYTHON_FUNCTION_PRESETS:
            with self.subTest(title=preset.title):
                function = compile_transform(preset.code)
                self.assertTrue(callable(function))
        digits = compile_transform(tx.PYTHON_FUNCTION_PRESETS[0].code)
        self.assertEqual(digits("+7 (495) 123-45-67"), "74951234567")
        alnum = compile_transform(
            next(p.code for p in tx.PYTHON_FUNCTION_PRESETS if "буквы и цифры" in p.title)
        )
        self.assertEqual(alnum("а-б 1!"), "аб1")
        phone_to_int = compile_transform(
            next(p.code for p in tx.PYTHON_FUNCTION_PRESETS if "целое число" in p.title)
        )
        self.assertEqual(phone_to_int("+7 (495) 123-45-67"), 7_495_123_45_67)
        self.assertIsNone(phone_to_int("нет цифр"))

    def test_split_by_delimiter_and_width(self) -> None:
        split = SplitOperation(
            "full_name",
            "delimiter",
            " ",
            ("surname", "first_name", "patronymic"),
            keep_source=True,
        ).apply(self.frame)
        self.assertEqual(split.loc[0, "surname"], "Иванов")
        self.assertEqual(split.loc[0, "patronymic"], "Иванович")
        self.assertIn("full_name", split.columns)

        width = SplitOperation("house", "width", "1", ("house_prefix", "house_number")).apply(
            pd.DataFrame({"house": ["12А", "7"]})
        )
        self.assertEqual(width.loc[0, "house_prefix"], "1")
        self.assertEqual(width.loc[0, "house_number"], "2")
        self.assertTrue(pd.isna(width.loc[1, "house_number"]))

    def test_split_by_regex(self) -> None:
        result = SplitOperation("phone", "regex", r"\s*[-()]\s*", ("a", "b", "c", "d", "e")).apply(
            self.frame
        )
        self.assertEqual(result.loc[0, "a"], "+7")
        self.assertTrue(pd.isna(result.loc[2, "a"]))

        configs = [
            ColumnConfig("a", "a"),
            ColumnConfig("b", "b"),
            ColumnConfig("c", "c"),
            ColumnConfig("d", "d"),
            ColumnConfig("e", "e"),
        ]
        projected, _ = project_columns(result, configs)
        self.assertTrue(pd.isna(projected.loc[2, "a"]))

    def test_merge_with_and_without_delimiter(self) -> None:
        merged = MergeOperation(("city", "street"), ", ", "address", keep_sources=False).apply(
            self.frame
        )
        self.assertEqual(merged.loc[0, "address"], "Москва, ул. Ленина")
        self.assertNotIn("city", merged.columns)

        compact = MergeOperation(("house", "apartment"), "", "flat", keep_sources=False).apply(
            pd.DataFrame({"house": ["12"], "apartment": [""]})
        )
        self.assertEqual(compact.loc[0, "flat"], "12")

    def test_invalid_merge_name(self) -> None:
        with self.assertRaises(OperationError):
            MergeOperation(("city", "street"), ",", "district").apply(self.frame)
        with self.assertRaises(OperationError):
            MergeOperation(("city",), ",", "address").apply(self.frame)

    def test_clean_phone_to_digits_and_integer(self) -> None:
        cleaned = CleanOperation("phone", "digits").apply(self.frame)
        self.assertEqual(cleaned.loc[0, "phone"], "74951234567")
        self.assertEqual(cleaned.loc[2, "phone"], "")
        self.assertEqual(cleaned.loc[1, "phone"], "78127654321")

        output, warnings = project_columns(cleaned, [ColumnConfig("phone", "phone", "int64")])
        self.assertEqual(warnings, [])
        self.assertEqual(int(output.loc[0, "phone"]), 7_495_123_45_67)
        self.assertEqual(int(output.loc[1, "phone"]), 7_812_765_43_21)
        self.assertTrue(pd.isna(output.loc[2, "phone"]))

    def test_clean_modes(self) -> None:
        source = pd.DataFrame(
            {
                "text": ["Иван-123 Петров!", "a b\tc ", "ул. Ленина, д. 5 (кв. 2)", ""],
                "phone": ["+7 (495) 123-45-67", "8-800-555-35-35", "abc", None],
            }
        )
        cases = [
            ("letters", "", "ИванПетров", "улЛенинадкв"),
            ("alnum", "", "Иван123Петров", "улЛенинад5кв2"),
            ("no_spaces", "", "Иван-123Петров!", "ул.Ленина,д.5(кв.2)"),
            ("no_punctuation", "", "Иван123 Петров", "ул Ленина д 5 кв 2"),
            ("remove_chars", "!", "Иван-123 Петров", "ул. Ленина, д. 5 (кв. 2)"),
            ("regex_remove", r"\d+", "Иван- Петров!", "ул. Ленина, д.  (кв. )"),
        ]
        for mode, value, expected_first, expected_third in cases:
            with self.subTest(mode=mode):
                result = CleanOperation("text", mode, value).apply(source)
                self.assertEqual(result.loc[0, "text"], expected_first)
                self.assertEqual(result.loc[2, "text"], expected_third)
                self.assertEqual(result.loc[3, "text"], "")

        only = CleanOperation("phone", "only_chars", "0123456789+").apply(source)
        self.assertEqual(only.loc[0, "phone"], "+74951234567")
        self.assertEqual(only.loc[1, "phone"], "88005553535")
        self.assertEqual(only.loc[2, "phone"], "")
        self.assertTrue(pd.isna(only.loc[3, "phone"]))

        digits = CleanOperation("phone", "digits").apply(source)
        self.assertEqual(digits.loc[0, "phone"], "74951234567")
        self.assertEqual(digits.loc[1, "phone"], "88005553535")
        self.assertEqual(digits.loc[2, "phone"], "")
        with self.assertRaises(OperationError):
            CleanOperation("phone", "regex_remove", "").apply(source)
        with self.assertRaises(OperationError):
            CleanOperation("phone", "only_chars", "").apply(source)


class TypeAndExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loader = CsvChunkLoader(CsvOptions(SAMPLE, chunk_rows=100))
        cls.frame = loader.start()
        loader.close()

    def test_cast_types_and_warnings(self) -> None:
        ints, warning = cast_series(self.frame["id"], "int64")
        self.assertEqual(ints.dtype, "Int64")
        self.assertIsNone(warning)

        dates, _ = cast_series(self.frame["birth_date"], "date")
        self.assertEqual(dates.iloc[0].day, 12)
        self.assertEqual(dates.iloc[0].month, 4)

        booleans, _ = cast_series(self.frame["active"], "bool")
        self.assertTrue(bool(booleans.iloc[0]))

        values = pd.Series(["1", "2", "ошибка", ""])
        _, warning = cast_series(values, "int64")
        self.assertIsInstance(warning, CastWarning)
        self.assertEqual(warning.invalid_count, 1)

    def test_projection_validation(self) -> None:
        configs = [
            ColumnConfig("id", "id", "int64"),
            ColumnConfig("city", "id"),
        ]
        errors = validate_configs(configs)
        self.assertTrue(any("используется дважды" in error for error in errors))
        with self.assertRaises(OperationError):
            project_columns(self.frame, configs)

    def test_pipeline_and_parquet_roundtrip(self) -> None:
        operations = [
            FilterOperation("street", "not_empty"),
            PrefixSuffixOperation("street", "remove_prefix", "ул. "),
            PrefixSuffixOperation("street", "add_prefix", "ул. "),
            SplitOperation(
                "full_name",
                "delimiter",
                " ",
                ("surname", "first_name", "patronymic"),
                keep_source=False,
            ),
            MergeOperation(("city", "street"), ", ", "address"),
        ]
        configs = [
            ColumnConfig("id", "id", "int64"),
            ColumnConfig("surname", "surname"),
            ColumnConfig("address", "address"),
            ColumnConfig("birth_date", "birth_date", "date"),
            ColumnConfig("active", "active", "bool"),
        ]
        result = build_pipeline(self.frame, operations, configs)
        self.assertEqual(len(result.output), 28)
        self.assertEqual(
            list(result.output.columns),
            ["id", "surname", "address", "birth_date", "active"],
        )
        self.assertEqual(result.output.loc[0, "address"], "Москва, ул. Ленина")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.parquet"
            write_parquet(
                result.output,
                configs,
                path,
                compression="zstd",
                metadata={"source": "test"},
            )
            table = pq.read_table(path)
            self.assertTrue(pa.types.is_int64(table.schema.field("id").type))
            self.assertTrue(pa.types.is_date32(table.schema.field("birth_date").type))
            self.assertEqual(table.num_rows, 28)
            self.assertEqual(table.schema.metadata[b"source"], b"test")

    def test_auto_type(self) -> None:
        configs = [ColumnConfig("id", "id", "auto")]
        output, _ = project_columns(self.frame, configs)
        self.assertEqual(str(output["id"].dtype), "Int64")

        flags, _ = project_columns(
            pd.DataFrame({"flag": ["1", "0", "1"]}),
            [ColumnConfig("flag", "flag", "auto")],
        )
        self.assertEqual(str(flags["flag"].dtype), "Int64")


class SettingsFileTests(unittest.TestCase):
    def _sample_settings(self) -> ConversionSettings:
        return ConversionSettings(
            source=SourceSettings(
                file=str(SAMPLE),
                encoding="utf-8",
                delimiter=";",
                has_header=True,
                skip_rows=0,
                chunk_rows=500,
                loaded_rows=30,
                load_all=True,
            ),
            operations=[
                FilterOperation("street", "not_empty"),
                TrimOperation("city"),
                PrefixSuffixOperation("street", "remove_prefix", "ул. "),
                ReplaceOperation("city", "Санкт-Петербург", "СПб", case_sensitive=True),
                CleanOperation("phone", "digits"),
                PythonFunctionOperation(
                    "city",
                    "def transform(value):\n    return value.strip().upper()\n",
                ),
                SplitOperation(
                    "full_name",
                    "delimiter",
                    " ",
                    ("surname", "first_name", "patronymic"),
                    keep_source=False,
                    trim_parts=True,
                ),
                MergeOperation(("city", "street"), ", ", "address", keep_sources=False),
            ],
            columns=[
                ColumnConfig("id", "id", "int64", True),
                ColumnConfig("address", "Адрес", "string", True),
                ColumnConfig("phone", "Телефон", "int64", True),
                ColumnConfig("comment", "comment", "string", False),
                ColumnConfig("birth_date", "Дата рождения", "date", True),
            ],
            compression="zstd",
            preview_mode="processed",
            preview_limit=750,
        )

    def test_all_operations_roundtrip_as_dict(self) -> None:
        settings = self._sample_settings()
        payload = settings_to_dict(settings)
        self.assertEqual(payload["format"], "csv2parquet-settings")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(
            [item["type"] for item in payload["operations"]],
            ["filter", "trim", "prefix_suffix", "replace", "clean", "python", "split", "merge"],
        )
        restored = settings_from_dict(payload)
        self.assertEqual(restored, settings)
        for operation in settings.operations:
            with self.subTest(operation=operation.kind):
                self.assertEqual(operation_from_dict(operation_to_dict(operation)), operation)

    def test_save_and_load_json_file(self) -> None:
        settings = self._sample_settings()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "conversion.settings.json"
            save_settings_file(settings, path)
            text = path.read_text(encoding="utf-8")
            self.assertIn("csv2parquet-settings", text)
            self.assertIn("Телефон", text)  # UTF-8 without ASCII escaping
            self.assertTrue(text.endswith("\n"))
            loaded = load_settings_file(path)
            self.assertEqual(loaded, settings)

    def test_load_utf8_bom(self) -> None:
        settings = self._sample_settings()
        payload = settings_to_dict(settings)
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")
            self.assertEqual(load_settings_file(path), settings)

    def test_invalid_settings_raise_readable_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(SettingsError):
                load_settings_file(path)
            with self.assertRaises(SettingsError):
                load_settings_file(Path(tmp) / "missing.json")

        with self.assertRaises(SettingsError):
            settings_from_dict({"format": "other", "version": 1})
        with self.assertRaises(SettingsError):
            settings_from_dict({"format": "csv2parquet-settings", "version": 99, "source": {}})
        with self.assertRaises(SettingsError):
            settings_from_dict(
                {
                    "format": "csv2parquet-settings",
                    "version": 1,
                    "operations": [{"type": "teleport"}],
                }
            )
        with self.assertRaises(SettingsError):
            settings_from_dict(
                {
                    "format": "csv2parquet-settings",
                    "version": 1,
                    "columns": [{"source": "id", "dtype": "complex"}],
                }
            )
        with self.assertRaises(SettingsError):
            settings_from_dict(
                {
                    "format": "csv2parquet-settings",
                    "version": 1,
                    "operations": [{"type": "clean", "column": "phone", "mode": "regex_remove"}],
                }
            )
        with self.assertRaises(SettingsError):
            settings_from_dict(
                {
                    "format": "csv2parquet-settings",
                    "version": 1,
                    "operations": [{"type": "python", "column": "city", "code": "x = 1"}],
                }
            )
        # Loading a settings file must not execute user code — only parse it.
        loaded = settings_from_dict(
            {
                "format": "csv2parquet-settings",
                "version": 1,
                "operations": [
                    {
                        "type": "python",
                        "column": "city",
                        "code": (
                            "raise RuntimeError('must not run on load')\n"
                            "def transform(value):\n"
                            "    return value\n"
                        ),
                    }
                ],
            }
        )
        self.assertIsInstance(loaded.operations[0], PythonFunctionOperation)
        with self.assertRaises(SettingsError):
            settings_from_dict(
                {
                    "format": "csv2parquet-settings",
                    "version": 1,
                    "source": {"delimiter": "::"},
                }
            )

    def test_demo_style_settings_produce_integer_phone_parquet(self) -> None:
        settings = ConversionSettings(
            source=SourceSettings(file=str(SAMPLE), delimiter=";", encoding="utf-8"),
            operations=[
                CleanOperation("phone", "digits"),
                MergeOperation(("city", "street"), ", ", "address"),
            ],
            columns=[
                ColumnConfig("id", "id", "int64"),
                ColumnConfig("address", "address", "string"),
                ColumnConfig("phone", "Телефон", "int64"),
            ],
            compression="snappy",
        )
        loader = CsvChunkLoader(CsvOptions(SAMPLE, chunk_rows=100))
        frame = loader.start()
        loader.close()
        result = build_pipeline(frame, settings.operations, settings.columns)
        self.assertEqual(result.warnings, [])
        self.assertEqual(int(result.output.loc[0, "Телефон"]), 7_495_123_45_67)
        self.assertTrue(pd.isna(result.output.loc[2, "Телефон"]))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phone.parquet"
            write_parquet(result.output, settings.columns, path, compression="snappy")
            table = pq.read_table(path)
            self.assertTrue(pa.types.is_int64(table.schema.field("Телефон").type))
            self.assertEqual(table.column("Телефон")[0].as_py(), 7_495_123_45_67)


class UserFunctionLibraryTests(unittest.TestCase):
    def _functions(self) -> list[UserFunction]:
        return [
            UserFunction(
                name="clean_phone",
                description="Очистить телефон до цифр",
                code='def transform(value):\n    return re.sub(r"[^0-9]", "", value)\n',
                tests=("+7 (495) 123-45-67", "8-800-555-35-35", "", "нет цифр"),
            ),
            UserFunction(
                name="bang_city",
                description="Добавить восклицательный знак",
                code='def transform(value):\n    return value.strip() + "!"\n',
                tests=("Москва", " Казань "),
            ),
        ]

    def test_testing_functions_on_values(self) -> None:
        functions = self._functions()
        phone_results = run_function_tests(functions[0])
        self.assertEqual(
            [result.output for result in phone_results],
            [
                "74951234567",
                "88005553535",
                "— (пустое значение не изменяется)",
                '"" (пустая строка)',
            ],
        )
        self.assertTrue(all(result.error is None for result in phone_results))

        city_results = run_function_tests(functions[1])
        self.assertEqual([result.output for result in city_results], ["Москва!", "Казань!"])

        broken = UserFunction(
            name="divide",
            code="def transform(value):\n    return 10 // int(value)\n",
            tests=("2", "0", "abc"),
        )
        results = run_function_tests(broken)
        self.assertEqual(results[0].output, "5")
        self.assertIsNone(results[0].error)
        self.assertIn("ZeroDivisionError", results[1].error or "")
        self.assertIn("ValueError", results[2].error or "")
        self.assertTrue(results[1].output.startswith("Ошибка:"))

        invalid = UserFunction(name="bad", code="x = 1", tests=("a",))
        with self.assertRaises(OperationError):
            run_function_tests(invalid)

    def test_library_dict_and_file_roundtrip(self) -> None:
        functions = self._functions()
        payload = library_to_dict(functions)
        self.assertEqual(payload["format"], "csv2parquet-functions")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(
            [item["name"] for item in payload["functions"]], ["clean_phone", "bang_city"]
        )
        self.assertEqual(library_from_dict(payload), functions)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "python_functions.json"
            save_library_file(functions, path)
            text = path.read_text(encoding="utf-8")
            self.assertIn("csv2parquet-functions", text)
            self.assertIn("Очистить телефон до цифр", text)
            self.assertTrue(text.endswith("\n"))
            self.assertEqual(load_library_file(path), functions)

    def test_library_validation_errors(self) -> None:
        valid = self._functions()[0]
        base = library_to_dict([valid])

        with self.assertRaises(FunctionLibraryError):
            library_from_dict({"format": "other", "version": 1, "functions": []})
        with self.assertRaises(FunctionLibraryError):
            library_from_dict({**base, "version": 99})
        with self.assertRaises(FunctionLibraryError):
            library_from_dict({**base, "functions": "oops"})
        with self.assertRaises(FunctionLibraryError):
            library_from_dict({**base, "functions": [{"description": "нет имени"}]})
        with self.assertRaises(FunctionLibraryError):
            library_from_dict(
                {
                    **base,
                    "functions": [
                        {"name": "dup", "code": valid.code},
                        {"name": "DUP", "code": valid.code},
                    ],
                }
            )
        with self.assertRaises(FunctionLibraryError):
            library_from_dict({**base, "functions": [{"name": "no_transform", "code": "x = 1"}]})
        with self.assertRaises(FunctionLibraryError):
            library_from_dict(
                {**base, "functions": [{"name": "bad_tests", "code": valid.code, "tests": [1]}]}
            )
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with self.assertRaises(FunctionLibraryError):
                load_library_file(missing)
            broken = Path(tmp) / "broken.json"
            broken.write_text("{oops", encoding="utf-8")
            with self.assertRaises(FunctionLibraryError):
                load_library_file(broken)

        # Loading a library must not execute user code — syntax is checked with AST only.
        lazy = library_from_dict(
            {
                **base,
                "functions": [
                    {
                        "name": "lazy",
                        "code": (
                            "raise RuntimeError('must not execute on import')\n"
                            "def transform(value):\n"
                            "    return value\n"
                        ),
                    }
                ],
            }
        )
        self.assertEqual(lazy[0].name, "lazy")


if __name__ == "__main__":
    unittest.main()
