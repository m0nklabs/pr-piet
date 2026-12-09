"""De uitvoerende resolve-job vertrouwt het plan niet blind.

Bevinding op #22: het plan droeg geen head, dus een plan van vóór een push kon
threads sluiten die bij de huidige head niet meer aan de orde zijn.
"""

import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import resolve_threads as rt  # noqa: E402


class TestPlanShape(unittest.TestCase):
    def test_a_plan_without_a_head_is_refused(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write(json.dumps(["T1"]))
            path = fh.name
        try:
            self.assertEqual(rt.main(["x", "--ids-file", path, "--token", "t"]), 2)
        finally:
            pathlib.Path(path).unlink()

    def test_a_moved_head_closes_nothing(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write(json.dumps({"sha": "aaa111", "ids": ["T1"]}))
            path = fh.name
        original = rt.pr_head
        rt.pr_head = lambda *a: "bbb222"  # head verschoof
        try:
            resolved = []
            rt.resolve = lambda tid, tok: (resolved.append(tid), (True, "ok"))[1]
            rc = rt.main(["x", "--ids-file", path, "--token", "t",
                          "--repo", "o/r", "--pr-number", "1"])
            self.assertEqual(rc, 0, "een verschoven head is geen fout")
            self.assertEqual(resolved, [], "er mag niets gesloten worden")
        finally:
            rt.pr_head = original
            pathlib.Path(path).unlink()

    def test_an_unchanged_head_closes_the_plan(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write(json.dumps({"sha": "aaa111", "ids": ["T1", "T2"]}))
            path = fh.name
        original_head, original_resolve = rt.pr_head, rt.resolve
        rt.pr_head = lambda *a: "aaa111"
        resolved = []
        rt.resolve = lambda tid, tok: (resolved.append(tid), (True, "ok"))[1]
        try:
            rc = rt.main(["x", "--ids-file", path, "--token", "t",
                          "--repo", "o/r", "--pr-number", "1"])
            self.assertEqual(rc, 0)
            self.assertEqual(resolved, ["T1", "T2"])
        finally:
            rt.pr_head, rt.resolve = original_head, original_resolve
            pathlib.Path(path).unlink()


if __name__ == "__main__":
    unittest.main()
