"""Offline unit tests for the pure helpers in scripts/grab_a1.py.

No OCI account or network needed:  python3 -m pytest tests/  (or unittest)
"""
import importlib.util
import pathlib
import unittest
from types import SimpleNamespace

_spec = importlib.util.spec_from_file_location(
    "grab_a1",
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "grab_a1.py")
grab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(grab)


def inst(name, state):
    return SimpleNamespace(display_name=name, lifecycle_state=state)


class ClassifyErrorTest(unittest.TestCase):
    def test_fatal_statuses(self):
        for status in (400, 401, 403, 404):
            self.assertEqual(grab.classify_error(status, "whatever"), "fatal")

    def test_rate_limit_backs_off(self):
        self.assertEqual(
            grab.classify_error(429, "Too many requests for the tenant"),
            "backoff")

    def test_capacity_retries(self):
        self.assertEqual(
            grab.classify_error(500, "Out of host capacity."), "capacity")

    def test_other_errors_retry(self):
        self.assertEqual(grab.classify_error(500, "InternalError"), "retry")
        self.assertEqual(grab.classify_error(503, None), "retry")


class MatchExistingTest(unittest.TestCase):
    def test_finds_live_instance_by_name(self):
        insts = [inst("other", "RUNNING"), inst("oracle-a1-1", "PROVISIONING")]
        self.assertIs(grab.match_existing(insts, "oracle-a1-1"), insts[1])

    def test_terminated_does_not_block(self):
        insts = [inst("oracle-a1-1", "TERMINATED"),
                 inst("oracle-a1-1", "TERMINATING")]
        self.assertIsNone(grab.match_existing(insts, "oracle-a1-1"))

    def test_no_match(self):
        self.assertIsNone(grab.match_existing([], "oracle-a1-1"))
        self.assertIsNone(
            grab.match_existing([inst("x", "RUNNING")], "oracle-a1-1"))


if __name__ == "__main__":
    unittest.main()
