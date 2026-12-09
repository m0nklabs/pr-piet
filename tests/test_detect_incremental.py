"""Tests voor de incrementeel-detector (pr-piet#20).

De detector moet minstens alles herkennen wat de fork als `-i` ziet. Over-
detecteren is veilig (niet opruimen); onder-detecteren niet.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import detect_incremental as di  # noqa: E402


class TestIsIncremental(unittest.TestCase):
    def test_documented_forms_are_detected(self):
        for body in (
            "/review -i",
            "/review2 -i",
            "/review=z-ai/glm-5.3 -i",
            "/review2=moonshotai/kimi-k3 -i",
            "  /review -i",
            "/review  -i",
            "/review -i\r",
            "/review\n-i",
            "\x0b/review -i",
        ):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body))

    def test_the_shlex_forms_the_fork_accepts(self):
        # De fork shlex't: "-i" en \-i worden daar een echt argument.
        for body in ('/review "-i"', "/review \\-i"):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body))

    def test_single_quoted_flag_is_not_an_argument(self):
        # De fork pre-escapet ' en ziet dan literal "'-i'" -- dus niet.
        self.assertFalse(di.is_incremental("/review '-i'"))

    def test_over_detection_is_accepted(self):
        # Unicode-spaties en proza: de fork ziet geen -i, wij wel. Veilig.
        for body in ("/review\u00a0-i", "/review \u2009-i", "De -i vlag werkt zo"):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body))

    def test_the_fork_s_trailing_comment_is_honoured(self):
        """De fork kent '#' als commentaar; shlex.split zou dat missen."""
        for body in ("/review -i#x", "/review -i# note", '/review "-i"#c',
                     "/review \\-i#c"):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body),
                                "de fork leest hier -i, dus wij ook")

    def test_a_commented_out_flag_is_not_an_argument(self):
        self.assertFalse(di.is_incremental("/review #-i"))

    def test_plain_reviews_are_not_incremental(self):
        for body in ("", "/review", "non-issue", "/review $(echo -i)", "non" + "-i"):
            with self.subTest(body=body):
                self.assertFalse(di.is_incremental(body))

    def test_the_fork_strips_every_argument(self):
        """De fork doet arg.strip(): een gequote ' -i' is daar een echte vlag."""
        for body in ('/review " -i"', '/review "-i "', '/review "\t-i"',
                     '/review "\xa0-i"', '/review "-i\r"'):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body))

    def test_a_flag_behind_key_value_arguments(self):
        # Enkele quotes blijven negatief: de fork pre-escapet ' en ziet dan
        # literal "'-i'". Alleen dubbele quotes en \-escapes zijn echte args.
        """De fork haalt --key=value er EERST uit; -i is dan args[0]."""
        for body in (
            '/review --pr_reviewer.num_max_findings=2 "-i"',
            '/review --a=1 --b=2 "-i"',
            "/review --pr_reviewer.extra_instructions=\"wees streng\" \"-i\"",
            '/review --pr_reviewer.num_max_findings=2 \\-i',
        ):
            with self.subTest(body=body):
                self.assertTrue(di.is_incremental(body))

    def test_full_reviews_use_their_own_exit_code(self):
        """Exit 1 is van python (crash); 'volledig' moet 2 zijn."""
        self.assertEqual(di.EXIT_FULL, 3)
        self.assertEqual(di.EXIT_INCREMENTAL, 0)
        for reserved in (1, 2):
            self.assertNotEqual(di.EXIT_FULL, reserved,
                                f"{reserved} is van python, niet van ons")

    def test_main_reads_the_environment(self):
        import os
        old = os.environ.get("COMMENT_BODY")
        os.environ["COMMENT_BODY"] = "/review -i"
        try:
            self.assertEqual(di.main(["x"]), di.EXIT_INCREMENTAL)
            os.environ["COMMENT_BODY"] = "/review"
            self.assertEqual(di.main(["x"]), di.EXIT_FULL)
        finally:
            if old is None:
                os.environ.pop("COMMENT_BODY", None)
            else:
                os.environ["COMMENT_BODY"] = old


if __name__ == "__main__":
    unittest.main()
