"""`crucible subnet check` when the node cannot answer: a message and exit code 2, never a traceback or a verdict."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from crucible.subnet.cli import DEFAULT_TARGETS
from crucible.cli import main
from crucible.subnet.check import check
from crucible.subnet.protocol import RULES


class NodeTrouble(unittest.TestCase):
    def run_check(self, chain):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "v.evidence.json"
            file.write_text(json.dumps({}), encoding="utf-8")
            err = io.StringIO()
            with mock.patch("crucible.subnet.btchain.BittensorChain", chain), contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = main(["subnet", "check", str(file), "--netuid", "1", "--validator", "0"])
        return code, err.getvalue()

    def test_a_block_the_node_has_dropped_is_explained(self):
        chain = mock.Mock()
        chain.return_value.weights_of.side_effect = RuntimeError("State discarded for 0x12")
        code, err = self.run_check(chain)
        self.assertEqual(code, 2)
        self.assertIn("State discarded", err)
        self.assertIn("archive", err)

    def test_an_unreachable_node_is_a_message(self):
        code, err = self.run_check(mock.Mock(side_effect=OSError("connection refused")))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("crucible: cannot check"), err)

    def test_evidence_that_is_too_old_is_a_problem_even_when_its_block_is_gone(self):
        chain = mock.Mock()
        chain.current_block.return_value = 10_000
        chain.commitments.side_effect = RuntimeError("State discarded")
        evidence = {"v": 1, "rules": RULES, "block": 10, "cap": 5.0, "burn_uid": 0, "claims": {}, "weights": {"0": 1.0}, "rounds": [[10, {"0": 1.0}]]}
        rows = check(chain, {}, evidence, cap=5.0, burn_uid=0)
        self.assertEqual({r.level for r in rows}, {"problem"})
        self.assertIn("blocks old", rows[0].text)

    def test_a_broken_weight_is_a_problem_whatever_its_uid(self):
        evidence = {"v": 1, "rules": RULES, "block": 10, "cap": 5.0, "burn_uid": 0, "claims": {}, "weights": {"0": 1.0, "-1": "x"}}
        [row] = check(mock.Mock(), {}, evidence, cap=5.0, burn_uid=0)
        self.assertEqual(row.level, "problem")


class OtherFolder(unittest.TestCase):
    def test_the_default_targets_are_found_from_any_folder(self):
        with tempfile.TemporaryDirectory() as d, contextlib.chdir(d), contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["subnet", "targets"])
        self.assertEqual((code, out.getvalue().count("attack at most")), (0, len(DEFAULT_TARGETS)))

    def test_a_missing_target_folder_is_a_message(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["subnet", "targets", "--target", "x=no/such/folder"])
        self.assertEqual(code, 2)
        self.assertTrue(err.getvalue().startswith("crucible: "), err.getvalue())


if __name__ == "__main__":
    unittest.main()
