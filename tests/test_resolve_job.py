"""De thread-opruiming loopt via een aparte job met de juiste permissie.

Aanleiding (oelala #256, 2026-12-09): de review-job heeft `contents: read` en
GitHub weigert `resolveReviewThread` dan met "Resource not accessible by
integration". De review-job berekent het plan, een aparte job voert het uit.
"""

import pathlib
import unittest

import yaml

WORKFLOW = (pathlib.Path(__file__).resolve().parents[1]
            / ".github/workflows/reusable-pr-piet.yml")


class TestResolveJob(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.jobs = cls.doc["jobs"]

    def test_the_resolve_job_exists_with_the_extra_permission(self):
        job = self.jobs.get("resolve_threads")
        self.assertIsNotNone(job, "resolve_threads-job ontbreekt")
        self.assertEqual(job["permissions"].get("contents"), "write",
                         "resolveReviewThread vereist contents:write")
        self.assertEqual(job["permissions"].get("pull-requests"), "write")

    def test_the_review_jobs_stay_read_only(self):
        for name in ("review_tier1", "review_tier2"):
            perms = self.jobs[name]["permissions"]
            self.assertEqual(perms.get("contents"), "read",
                             f"{name} mag geen schrijfrechten op de inhoud")

    def test_the_resolve_job_runs_on_linux(self):
        """De stap is bash; een Windows-runner zou hem niet kunnen parsen."""
        runs_on = self.jobs["resolve_threads"]["runs-on"]
        labels = runs_on if isinstance(runs_on, list) else [runs_on]
        self.assertIn("Linux", labels)

    def test_the_resolve_job_runs_no_model_and_no_pr_code(self):
        job = self.jobs["resolve_threads"]
        runs = " ".join(step.get("run") or "" for step in job["steps"])
        self.assertNotIn("pr-agent", runs.lower(),
                         "de resolve-job hoort geen model te draaien")
        self.assertIn("resolve_threads.py", runs)

    def test_the_plan_travels_as_a_job_output(self):
        outputs = self.jobs["review_tier1"].get("outputs") or {}
        self.assertIn("resolve_plan", outputs)
        self.assertIn("resolve-plan",
                      " ".join(str(v) for v in outputs.values()))
        used = " ".join(
            (step.get("run") or "") + " " + " ".join(
                f"{k}={v}" for k, v in (step.get("env") or {}).items())
            for step in self.jobs["resolve_threads"]["steps"])
        self.assertIn("needs.review_tier1.outputs.resolve_plan", used)

    def test_the_submit_step_writes_a_plan_instead_of_resolving(self):
        runs = [step.get("run") or ""
                for step in self.jobs["review_tier1"]["steps"]]
        submit = next(r for r in runs if "submit_review.py" in r)
        self.assertIn("--resolve-plan-out", submit)


if __name__ == "__main__":
    unittest.main()
