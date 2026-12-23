"""`crucible subnet selfaudit`: every known attack on the reward rules, played through the real validator."""

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from crucible.cli import main
from crucible.subnet import score, selfaudit


class SelfAuditCommandTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with redirect_stdout(io.StringIO()) as out:
            cls.code = main(["subnet", "selfaudit"])
        cls.out = out.getvalue()

    def test_every_attack_is_held_and_the_finder_is_paid(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertGreaterEqual(len(selfaudit.ATTACKS), 12)
        self.assertIn(f"{len(selfaudit.ATTACKS)} of {len(selfaudit.ATTACKS)} held", self.out)

    def test_a_broken_rule_is_reported(self):
        """Pay every finding, not only the first: the audit must notice, or it proves nothing."""
        def pay_all(self):
            return [(b, h, sev) for (b, h, _), (sev, _) in sorted(self._entries.items())]
        with mock.patch.object(score.Ledger, "credits", pay_all), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["subnet", "selfaudit"]), 1)
        self.assertGreaterEqual(out.getvalue().count("PAID"), 3)

    def test_an_unpaid_finder_is_reported_too(self):
        """Pay nobody at all: no attacker earns anything, but that is not a subnet that works."""
        with mock.patch.object(score.Ledger, "credits", lambda self: []), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["subnet", "selfaudit"]), 1)
        self.assertIn("FINDER NOT PAID", out.getvalue())


if __name__ == "__main__":
    unittest.main()
