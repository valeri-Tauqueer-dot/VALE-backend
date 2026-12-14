"""
Tiny shared harness for MARCO's standalone test suites.

Every suite is a plain script (run it from any directory) that prints PASS/FAIL
lines and a final ``TESTS: <n> passed, <m> failed`` line, exactly like ALPHA's.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("VALE_FREE_SEARCH", "0")


class Harness:
    def __init__(self, name: str) -> None:
        self.name = name
        self.passed = 0
        self.failed = 0
        print(f"MARCO test suite: {name}")

    def check(self, label: str, condition: object, extra: object = "") -> None:
        if condition:
            self.passed += 1
            print("  PASS", label)
        else:
            self.failed += 1
            print("  FAIL", label, extra)

    def section(self, title: str) -> None:
        print(f"\n{title}")

    def raises_nothing(self, label: str, fn, *args, **kwargs):
        """Run ``fn``; the check passes if it did not raise. Returns the result (or None)."""
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the whole point is to catch anything
            self.failed += 1
            print("  FAIL", label, f"raised {type(exc).__name__}: {exc}")
            return None
        self.passed += 1
        print("  PASS", label)
        return result

    def finish(self) -> int:
        print(f"\nTESTS: {self.passed} passed, {self.failed} failed")
        return 1 if self.failed else 0
