"""Parser of the host GPU temperature monitor (backend/scripts/gpu_temperature_monitor.py, copy in tools/gpu_monitor): readable values pass, everything else fails closed (None -> 503 -> no AI work)."""
import importlib.util
import pathlib
import sys

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "gpu_temperature_monitor.py"
_spec = importlib.util.spec_from_file_location("gpu_temperature_monitor", _SCRIPT)
monitor = importlib.util.module_from_spec(_spec)
_argv, sys.argv = sys.argv, [str(_SCRIPT)]      # the script reads its port from argv at import: keep pytest's arguments away from it
try:
    _spec.loader.exec_module(monitor)
finally:
    sys.argv = _argv


@pytest.mark.parametrize("out, expected", [
    ("45\n", 45),                 # older drivers: whole degrees
    ("45.40\n", 46),              # newer drivers: decimals, rounded UP (never report a cooler card)
    ("45.00\n", 45),
    ("79.01\n", 80),              # crosses the 80 C warning instead of staying under it
    ("82.10\n", 83),              # reaches the 83 C stop instead of staying under it
    ("41.5\n63.2\n", 64),         # several cards: the hottest counts
    ("  50.0  \r\n", 50),
])
def test_valid_readings(out, expected):
    assert monitor.parse_temperature(out) == expected


@pytest.mark.parametrize("out", [
    "",                           # no output
    "\n",
    "null",
    "[N/A]",                      # what nvidia-smi prints when the sensor is not available
    "N/A",
    "abc",
    "45,40",                      # wrong decimal separator
    "nan", "NaN", "inf", "-inf", "Infinity", "-Infinity",
    "0", "-5", "121", "1e9",      # outside the plausible window
    "45.40\n[N/A]\n",             # one unreadable card makes the whole reading unknown
    "45\nnan\n",
])
def test_invalid_readings_fail_closed(out):
    assert monitor.parse_temperature(out) is None


def test_both_monitor_copies_are_identical():
    tools_copy = pathlib.Path(__file__).resolve().parents[3] / "tools" / "gpu_monitor" / "gpu_temperature_monitor.py"
    if not tools_copy.exists():
        pytest.skip("tools/gpu_monitor is only on the host")
    assert tools_copy.read_bytes() == _SCRIPT.read_bytes()


def test_limits_unchanged():
    assert list(monitor.PLAUSIBLE_C) == list(range(1, 121))
