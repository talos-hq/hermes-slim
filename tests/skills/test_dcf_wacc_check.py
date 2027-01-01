"""The DCF validator reads the WACC sheet through the workbook API openpyxl really has (no ``.get``)."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "optional-skills/finance/dcf-model/scripts/validate_dcf.py"


class _Sheet:
    """One label in A1 with its value in B1."""

    def __init__(self, label, value):
        self._cells = {(1, 1): label, (1, 2): value}

    def iter_rows(self, **_):
        yield [SimpleNamespace(value=self._cells[1, 1], row=1, column=1)]

    def cell(self, row, column):
        return SimpleNamespace(value=self._cells.get((row, column)))


class _Workbook:
    """Like ``openpyxl.Workbook``: subscripting and ``sheetnames``, not a mapping."""

    def __init__(self, sheets):
        self._sheets = sheets
        self.sheetnames = list(sheets)

    def __getitem__(self, name):
        return self._sheets[name]


@pytest.mark.parametrize("sheets", [
    {"DCF": _Sheet("Revenue", 5), "WACC": _Sheet("WACC", 0.35)},
    {"DCF": _Sheet("WACC", 0.35)},
], ids=["own sheet", "on the DCF sheet"])
def test_wacc_out_of_range_is_reported(monkeypatch, sheets):
    monkeypatch.setitem(sys.modules, "openpyxl", SimpleNamespace(load_workbook=None))
    spec = importlib.util.spec_from_file_location("validate_dcf_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    validator = object.__new__(module.DCFModelValidator)
    validator.workbook_values, validator.warnings, validator.info = _Workbook(sheets), [], []

    validator._check_wacc_range()

    assert validator.warnings == ["WACC (35.00%) is outside typical range (5%-20%). Verify calculation."]
