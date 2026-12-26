"""The command line, as a CI job would use it."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from crucible.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = str(EXAMPLES / "weak_subnet" / "scenario.toml")
STRONG = str(EXAMPLES / "hardened_subnet" / "scenario.toml")


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTest(unittest.TestCase):
    def test_run_names_the_profiting_attacks(self):
        code, out, _ = call("run", WEAK)
        self.assertEqual(code, 0)
        self.assertIn("copycat (output_copier) profits", out)
        self.assertIn("sybil-ring (sybil) profits", out)

    def test_fail_on_profit_gates_ci(self):
        self.assertEqual(call("run", WEAK, "--fail-on-profit")[0], 1)
        self.assertEqual(call("run", STRONG, "--fail-on-profit")[0], 0)

    def test_json_report(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "out.json"
            call("run", WEAK, "--json", str(path))
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("copycat", data["profiting"])
        self.assertEqual(data["yuma"]["kappa"], 0.5)

    def test_sweep_reports_the_flip(self):
        code, out, _ = call("sweep", WEAK, "--param", "colluder.stake", "--values", "1500,5000",
                            "--set", 'copy-validator.kind="honest"')
        self.assertEqual(code, 0)
        self.assertIn("junk-miners: verdict flips between colluder.stake = 1500 and 5000", out)

    def test_the_action_cannot_be_given_an_option_as_its_scenario(self):
        action = (Path(__file__).resolve().parent.parent / "action.yml").read_text(encoding="utf-8")
        line = next(x for x in action.splitlines() if "crucible run" in x)
        self.assertTrue(line.rstrip().endswith('-- "$SCENARIO"'), line)
        with tempfile.TemporaryDirectory() as d:
            report = str(Path(d) / "r.html")
            code, out, err = call("run", "--html", report, "--fail-on-profit", "--", "-h")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("scenario not found: -h", err)
            self.assertEqual(call("run", "--html", report, "--fail-on-profit", "--", WEAK)[0], 1)

    def test_every_action_used_is_pinned_to_a_commit(self):
        root = Path(__file__).resolve().parent.parent
        uses = [line.strip() for f in (root / "action.yml", root / ".github" / "workflows" / "ci.yml")
                for line in f.read_text(encoding="utf-8").splitlines() if line.strip().startswith(("uses:", "- uses:"))]
        self.assertEqual(len(uses), 4)
        for line in uses:
            self.assertRegex(line, r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")

    def test_bad_input_exits_2_with_a_message(self):
        for argv in (("run", WEAK, "--set", "nokey"), ("run", WEAK, "--set", "ghost.stake=1"),
                     ("run", "missing.toml"), ("sweep", WEAK, "--param", "colluder.stake", "--values", ",")):
            code, _, err = call(*argv)
            self.assertEqual(code, 2, argv)
            self.assertTrue(err.startswith("crucible: "), err)

    def test_serve_on_a_busy_port_exits_2_with_one_line(self):
        import socket
        busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = busy.getsockname()[1]
            code, out, err = call("serve", "--port", str(port))
        finally:
            busy.close()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("crucible: "), err)
        self.assertIn(f"127.0.0.1:{port}", err)
        self.assertIn("--port", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(err.count("\n"), 1, err)

    def test_serve_rejects_a_port_outside_the_valid_range(self):
        for port in ("-1", "65536"):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as cm:
                main(["serve", "--port", port])
            self.assertEqual(cm.exception.code, 2, port)
            self.assertIn("0 to 65535", err.getvalue())

    def test_a_report_that_cannot_be_written_exits_2_never_1(self):
        # 1 means "an attack profits" to a CI job
        rule = str(EXAMPLES / "weak_subnet" / "scoring.py") + ":score"
        with tempfile.TemporaryDirectory() as d:
            nowhere = str(Path(d) / "missing" / "out.json")
            for argv in (("run", WEAK, "--json", nowhere), ("run", WEAK, "--html", nowhere), ("audit", rule, "--epochs", "5", "--json", nowhere),
                         ("price", rule, "--seeds", "1", "--epochs", "5", "--json", nowhere)):
                with self.subTest(argv=argv[0::3]):
                    code, _, err = call(*argv)
                    self.assertEqual(code, 2)
                    self.assertTrue(err.startswith("crucible: "), err)
                    self.assertEqual(err.count("\n"), 1, err)

    def test_tipping_refuses_a_tolerance_that_is_not_above_zero(self):
        for tol in ("0", "-1", "nan", "inf"):
            with self.subTest(tol=tol):
                code, _, err = call("tipping", WEAK, "--param", "colluder.stake", "--from", "2900", "--to", "3400", f"--tol={tol}")
                self.assertEqual(code, 2)
                self.assertIn("--tol", err)


if __name__ == "__main__":
    unittest.main()
