"""Het caller-plafond moet de resolve-job toelaten.

Een geneste (reusable) job die MEER permissies vraagt dan het plafond in de
caller, laat de hele workflow falen bij het laden -- niet stil verlagen. De
caller-template en onze eigen caller moeten dus `contents: write` toestaan nu
`resolve_threads` dat vraagt, terwijl de review-jobs zelf read-only blijven.
"""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
REUSABLE = ROOT / ".github/workflows/reusable-pr-piet.yml"
CALLERS = (ROOT / "examples/caller-pr-piet.yml", ROOT / ".github/workflows/pr-piet.yml")


class TestCallerPermissions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reusable = yaml.safe_load(REUSABLE.read_text(encoding="utf-8"))

    def test_the_resolve_job_needs_contents_write(self):
        perms = self.reusable["jobs"]["resolve_threads"]["permissions"]
        self.assertEqual(perms.get("contents"), "write")

    def test_every_shipped_caller_allows_it(self):
        for caller in CALLERS:
            with self.subTest(caller=caller.name):
                doc = yaml.safe_load(caller.read_text(encoding="utf-8"))
                perms = doc.get("permissions") or {}
                self.assertEqual(
                    perms.get("contents"), "write",
                    f"{caller.name} staat contents:write niet toe; de "
                    f"resolve-job laat de workflow dan falen bij het laden")

    def test_the_caller_grants_at_least_what_the_reusable_asks(self):
        wanted = set()
        for job in self.reusable["jobs"].values():
            wanted |= set((job.get("permissions") or {}).keys())
        for caller in CALLERS:
            with self.subTest(caller=caller.name):
                doc = yaml.safe_load(caller.read_text(encoding="utf-8"))
                granted = set((doc.get("permissions") or {}).keys())
                # Een job vraagt hooguit om sleutels; ontbrekende sleutels in de
                # caller vallen terug op 'none' en zouden de job kunnen breken.
                self.assertTrue(wanted <= granted,
                                f"{caller.name} mist: {sorted(wanted - granted)}")

    def test_the_review_jobs_stay_read_only(self):
        for name in ("review_tier1", "review_tier2"):
            with self.subTest(job=name):
                perms = self.reusable["jobs"][name]["permissions"]
                self.assertEqual(perms.get("contents"), "read")


if __name__ == "__main__":
    unittest.main()
