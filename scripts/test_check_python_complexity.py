#!/usr/bin/env python3
"""Unit tests for scripts/check_python_complexity.py."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import check_python_complexity as checker
else:
    import check_python_complexity as checker


class MeasureFunctionBodyTests(unittest.TestCase):
    """Per-construct complexity counting."""

    def _complexity(self, source: str, qualname: str = "f") -> int:
        functions = {
            entry.qualname: entry.complexity
            for entry in checker.measure_file(source, "test.py")
        }
        return functions[qualname]

    def test_function_with_no_branches_is_one(self) -> None:
        self.assertEqual(1, self._complexity("def f():\n    return 1\n"))

    def test_if_adds_one(self) -> None:
        self.assertEqual(
            2, self._complexity("def f(x):\n    if x:\n        return 1\n")
        )

    def test_if_elif_else_counts_each_branch_condition(self) -> None:
        source = (
            "def f(x):\n"
            "    if x == 1:\n"
            "        return 1\n"
            "    elif x == 2:\n"
            "        return 2\n"
            "    else:\n"
            "        return 3\n"
        )
        # base 1 + if + elif (a nested If in the orelse) = 3; else adds
        # no branch condition of its own.
        self.assertEqual(3, self._complexity(source))

    def test_for_and_while_each_add_one(self) -> None:
        source = (
            "def f(x):\n    for i in x:\n        pass\n    while x:\n        pass\n"
        )
        self.assertEqual(3, self._complexity(source))

    def test_async_for_adds_one(self) -> None:
        source = "async def f(x):\n    async for i in x:\n        pass\n"
        self.assertEqual(2, self._complexity(source))

    def test_except_handler_adds_one_per_handler(self) -> None:
        source = (
            "def f():\n"
            "    try:\n"
            "        pass\n"
            "    except ValueError:\n"
            "        pass\n"
            "    except TypeError:\n"
            "        pass\n"
        )
        self.assertEqual(3, self._complexity(source))

    def test_assert_adds_one(self) -> None:
        self.assertEqual(2, self._complexity("def f(x):\n    assert x\n"))

    def test_ternary_expression_adds_one(self) -> None:
        self.assertEqual(2, self._complexity("def f(x):\n    return 1 if x else 2\n"))

    def test_bool_op_adds_one_per_extra_operand(self) -> None:
        self.assertEqual(2, self._complexity("def f(a, b):\n    return a and b\n"))
        self.assertEqual(
            3, self._complexity("def f(a, b, c):\n    return a and b and c\n")
        )
        self.assertEqual(
            3, self._complexity("def f(a, b, c):\n    return a and b or c\n")
        )

    def test_comprehension_if_adds_one_per_clause(self) -> None:
        source = "def f(x):\n    return [i for i in x if i if i > 1]\n"
        self.assertEqual(3, self._complexity(source))

    def test_match_case_adds_one_per_non_wildcard_case(self) -> None:
        source = (
            "def f(x):\n"
            "    match x:\n"
            "        case 1:\n"
            "            return 1\n"
            "        case 2:\n"
            "            return 2\n"
            "        case _:\n"
            "            return 3\n"
        )
        self.assertEqual(3, self._complexity(source))

    def test_match_case_guard_is_not_a_wildcard(self) -> None:
        source = (
            "def f(x):\n"
            "    match x:\n"
            "        case y if y > 0:\n"
            "            return 1\n"
            "        case _:\n"
            "            return 2\n"
        )
        self.assertEqual(2, self._complexity(source))

    def test_nested_function_is_measured_separately(self) -> None:
        source = (
            "def outer(x):\n"
            "    if x:\n"
            "        pass\n"
            "\n"
            "    def inner(y):\n"
            "        if y:\n"
            "            pass\n"
            "        return y\n"
            "\n"
            "    return inner\n"
        )
        functions = {
            entry.qualname: entry.complexity
            for entry in checker.measure_file(source, "test.py")
        }
        self.assertEqual(2, functions["outer"])
        self.assertEqual(2, functions["outer.inner"])

    def test_lambda_body_is_not_measured_as_a_function(self) -> None:
        source = "def f(x):\n    g = lambda y: y if y else 0\n    return g\n"
        functions = {
            entry.qualname: entry.complexity
            for entry in checker.measure_file(source, "t.py")
        }
        self.assertEqual({"f"}, set(functions))
        # The lambda's IfExp is not attributed to f's own body count.
        self.assertEqual(1, functions["f"])

    def test_method_qualname_is_dotted_with_class_name(self) -> None:
        source = "class C:\n    def method(self, x):\n        if x:\n            pass\n"
        functions = {
            entry.qualname: entry.complexity
            for entry in checker.measure_file(source, "t.py")
        }
        self.assertEqual({"C.method"}, set(functions))

    def test_function_nested_in_if_block_is_still_found(self) -> None:
        source = "if True:\n    def f(x):\n        if x:\n            pass\n"
        functions = {
            entry.qualname: entry.complexity
            for entry in checker.measure_file(source, "t.py")
        }
        self.assertEqual({"f"}, set(functions))


class MeasureFileErrorTests(unittest.TestCase):
    def test_syntax_error_raises_complexity_error(self) -> None:
        with self.assertRaises(checker.ComplexityError):
            checker.measure_file("def f(:\n    pass\n", "bad.py")


def _high_complexity_source(branches: int, name: str = "f") -> str:
    """Return a function with *branches* ``if`` statements (complexity = branches + 1)."""
    lines = [f"def {name}(x):"]
    for _ in range(branches):
        lines.append("    if x:")
        lines.append("        pass")
    lines.append("    return x")
    return "\n".join(lines) + "\n"


class CheckFileTests(unittest.TestCase):
    def test_function_within_ceiling_and_no_baseline_passes(self) -> None:
        source = _high_complexity_source(5)  # complexity 6
        self.assertEqual([], checker.check_file("scripts/f.py", source, {}))

    def test_function_over_ceiling_with_no_baseline_entry_fails(self) -> None:
        source = _high_complexity_source(11)  # complexity 12
        diagnostics = checker.check_file("scripts/f.py", source, {})
        self.assertEqual(1, len(diagnostics))
        self.assertIn("cyclomatic complexity 12", diagnostics[0])
        self.assertIn("exceeding the ceiling of 10", diagnostics[0])

    def test_function_matching_baseline_value_exactly_passes(self) -> None:
        source = _high_complexity_source(11)  # complexity 12
        baseline = {"scripts/f.py": {"f": 12}}
        self.assertEqual([], checker.check_file("scripts/f.py", source, baseline))

    def test_function_exceeding_baseline_value_fails(self) -> None:
        source = _high_complexity_source(12)  # complexity 13
        baseline = {"scripts/f.py": {"f": 12}}
        diagnostics = checker.check_file("scripts/f.py", source, baseline)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("increased from the baselined 12 to 13", diagnostics[0])

    def test_function_below_baseline_value_requires_ratchet_down(self) -> None:
        source = _high_complexity_source(11)  # complexity 12
        baseline = {"scripts/f.py": {"f": 20}}
        diagnostics = checker.check_file("scripts/f.py", source, baseline)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("decreased from the baselined 20 to 12", diagnostics[0])

    def test_baseline_value_at_or_below_ceiling_is_rejected(self) -> None:
        source = _high_complexity_source(2)  # complexity 3
        baseline = {"scripts/f.py": {"f": 10}}
        diagnostics = checker.check_file("scripts/f.py", source, baseline)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("is at or below the ceiling of 10", diagnostics[0])

    def test_baseline_entry_for_missing_function_is_rejected(self) -> None:
        source = "def f():\n    return 1\n"
        baseline = {"scripts/f.py": {"gone": 20}}
        diagnostics = checker.check_file("scripts/f.py", source, baseline)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("'gone' does not match any function", diagnostics[0])

    def test_baseline_for_a_different_file_is_ignored(self) -> None:
        source = _high_complexity_source(11)  # complexity 12
        baseline = {"scripts/other.py": {"f": 12}}
        diagnostics = checker.check_file("scripts/f.py", source, baseline)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("exceeding the ceiling of 10", diagnostics[0])

    def test_syntax_error_is_reported_as_single_diagnostic(self) -> None:
        diagnostics = checker.check_file("scripts/f.py", "def f(:\n", {})
        self.assertEqual(1, len(diagnostics))
        self.assertIn("cannot parse", diagnostics[0])


class LoadBaselineTests(unittest.TestCase):
    def test_missing_file_returns_empty_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual({}, checker.load_baseline(Path(tmp) / "missing.json"))

    def test_valid_file_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            data = {"scripts/f.py": {"f": 12}}
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(data, checker.load_baseline(path))

    def test_invalid_json_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(checker.ComplexityError):
                checker.load_baseline(path)

    def test_non_object_top_level_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(checker.ComplexityError):
                checker.load_baseline(path)

    def test_non_dict_entries_value_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(json.dumps({"scripts/f.py": 12}), encoding="utf-8")
            with self.assertRaises(checker.ComplexityError):
                checker.load_baseline(path)

    def test_boolean_ceiling_value_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(json.dumps({"scripts/f.py": {"f": True}}), encoding="utf-8")
            with self.assertRaises(checker.ComplexityError):
                checker.load_baseline(path)

    def test_non_integer_ceiling_value_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(json.dumps({"scripts/f.py": {"f": "12"}}), encoding="utf-8")
            with self.assertRaises(checker.ComplexityError):
                checker.load_baseline(path)

    def test_default_path_is_read_at_call_time(self) -> None:
        """Patching ``checker.BASELINE_PATH`` after import is honored.

        ``load_baseline`` must read the module global when called, not
        bind it as a function-definition-time default, so a test (or a
        future caller) can redirect it with ``mock.patch.object``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            data = {"scripts/f.py": {"f": 12}}
            path.write_text(json.dumps(data), encoding="utf-8")
            with mock.patch.object(checker, "BASELINE_PATH", path):
                self.assertEqual(data, checker.load_baseline())


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_and_returns_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir()
            bad_path = scripts_dir / "bad.py"
            bad_path.write_text(_high_complexity_source(11), encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                mock.patch.object(checker, "BASELINE_PATH", tmp_path / "missing.json"),
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(bad_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("exceeding the ceiling of 10", captured_err.getvalue())

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir()
            good_path = scripts_dir / "good.py"
            good_path.write_text("def f():\n    return 1\n", encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                mock.patch.object(checker, "BASELINE_PATH", tmp_path / "missing.json"),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check([str(good_path)])
            self.assertEqual(0, exit_code)
            self.assertIn("1 Python file(s) OK.", captured_out.getvalue())

    def test_check_ignores_non_python_files(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = checker.check(["dummy_file.txt"])
        self.assertEqual(0, exit_code)

    def test_check_with_no_files_scans_scripts_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir()
            (scripts_dir / "good.py").write_text(
                "def f():\n    return 1\n", encoding="utf-8"
            )
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                mock.patch.object(checker, "BASELINE_PATH", tmp_path / "missing.json"),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("1 Python file(s) OK.", captured_out.getvalue())

    def test_check_with_no_python_files_reports_none_to_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "scripts").mkdir()
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("No Python files to check.", captured_out.getvalue())

    def test_check_skips_files_outside_scripts_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            other_dir = tmp_path / "elsewhere"
            other_dir.mkdir()
            bad_path = other_dir / "bad.py"
            bad_path.write_text(_high_complexity_source(11), encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check([str(bad_path)])
            self.assertEqual(0, exit_code)
            self.assertIn("0 Python file(s) OK.", captured_out.getvalue())

    def test_check_skips_files_in_a_scripts_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            nested_dir = tmp_path / "scripts" / "nested"
            nested_dir.mkdir(parents=True)
            bad_path = nested_dir / "bad.py"
            bad_path.write_text(_high_complexity_source(11), encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check([str(bad_path)])
            self.assertEqual(0, exit_code)
            self.assertIn("0 Python file(s) OK.", captured_out.getvalue())

    def test_check_reports_unreadable_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir()
            missing_path = scripts_dir / "missing.py"
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(missing_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("cannot read file", captured_err.getvalue())

    def test_check_reports_invalid_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir()
            good_path = scripts_dir / "good.py"
            good_path.write_text("def f():\n    return 1\n", encoding="utf-8")
            bad_baseline = tmp_path / "baseline.json"
            bad_baseline.write_text("{not json", encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                mock.patch.object(checker, "BASELINE_PATH", bad_baseline),
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(good_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("ERROR", captured_err.getvalue())


class MainTests(unittest.TestCase):
    def test_main_with_no_arguments_uses_check_none(self) -> None:
        with mock.patch.object(checker, "check", return_value=0) as mocked_check:
            exit_code = checker.main([])
        mocked_check.assert_called_once_with(None)
        self.assertEqual(0, exit_code)

    def test_main_forwards_file_arguments(self) -> None:
        with mock.patch.object(checker, "check", return_value=1) as mocked_check:
            exit_code = checker.main(["scripts/a.py", "scripts/b.py"])
        mocked_check.assert_called_once_with(["scripts/a.py", "scripts/b.py"])
        self.assertEqual(1, exit_code)

    def test_main_with_files_flag_forwards_target_files(self) -> None:
        with mock.patch.object(checker, "check", return_value=0) as mocked_check:
            exit_code = checker.main(["--files", "scripts/coordinator_admission.py"])
        mocked_check.assert_called_once_with(["scripts/coordinator_admission.py"])
        self.assertEqual(0, exit_code)

    def test_main_merges_positional_and_flag_files(self) -> None:
        with mock.patch.object(checker, "check", return_value=0) as mocked_check:
            exit_code = checker.main(["scripts/a.py", "--files", "scripts/b.py"])
        mocked_check.assert_called_once_with(["scripts/a.py", "scripts/b.py"])
        self.assertEqual(0, exit_code)


class RepositoryBaselineTests(unittest.TestCase):
    """The committed baseline must stay consistent with the repository."""

    def test_repository_baseline_matches_current_measurements(self) -> None:
        """Every committed baseline entry must equal the file's measured value.

        Catches a baseline that was hand-edited (or left stale after a
        refactor) without re-running the measurement, independent of the
        ``python-complexity`` hook itself (which enforces the same
        invariant at commit time).
        """
        baseline = checker.load_baseline()
        for rel_path, entries in baseline.items():
            full_path = checker.REPO_ROOT / rel_path
            self.assertTrue(full_path.is_file(), f"{rel_path} does not exist")
            source = full_path.read_text(encoding="utf-8")
            diagnostics = checker.check_file(rel_path, source, {rel_path: entries})
            self.assertEqual(
                [],
                diagnostics,
                f"{rel_path}: baseline entries are stale: {diagnostics}",
            )

    def test_every_scripts_file_passes_the_checker(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = checker.check(None)
        self.assertEqual(0, exit_code)


if __name__ == "__main__":
    unittest.main()
