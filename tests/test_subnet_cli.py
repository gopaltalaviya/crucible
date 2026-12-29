import contextlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from crucible.cli import main
from crucible.subnet import cli, selfaudit
from crucible.subnet.judge import Unjudged
from crucible.subnet.protocol import parse_commit
from crucible.subnet.spec import Limits, SpecError, parse_spec

ROOT = Path(__file__).resolve().parent.parent / "examples"


def out(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = main(argv)
    return code, buf.getvalue()


SS58 = "5" + "F" * 47


class SubnetCliTest(unittest.TestCase):
    def test_targets_lists_ids_and_limits(self):
        code, text = out(["subnet", "targets", "--target", f"weak={ROOT / 'weak_subnet'}"])
        self.assertEqual(code, 0)
        self.assertRegex(text, r"weak@[0-9a-f]{16}")

    def test_prepare_writes_spec_and_prints_commitment(self):
        code, text = out(["subnet", "targets", "--target", f"weak={ROOT / 'weak_subnet'}", "--json"])
        tid = json.loads(text)[0]["id"]
        with tempfile.TemporaryDirectory() as d:
            spec = Path(d) / "a.json"
            spec.write_text(json.dumps({"v": 1, "target": tid, "groups": [{"name": "c", "kind": "output_copier"}]}))
            code, text = out(["subnet", "prepare", str(spec), "--hotkey", SS58, "--specs", str(Path(d) / "s"),
                              "--target", f"weak={ROOT / 'weak_subnet'}"])
            self.assertEqual(code, 0)
            digest = parse_commit(text.strip())
            self.assertTrue((Path(d) / "s" / f"{digest}.json").is_file())

    def test_prepare_refuses_bad_spec(self):
        with tempfile.TemporaryDirectory() as d:
            spec = Path(d) / "a.json"
            spec.write_text('{"v": 1}')
            code, _ = out(["subnet", "prepare", str(spec), "--hotkey", SS58, "--specs", d,
                           "--target", f"weak={ROOT / 'weak_subnet'}"])
            self.assertEqual(code, 2)

    def test_prepare_refuses_a_wallet_name_as_hotkey(self):
        _, text = out(["subnet", "targets", "--target", f"weak={ROOT / 'weak_subnet'}", "--json"])
        with tempfile.TemporaryDirectory() as d:
            spec = Path(d) / "a.json"
            spec.write_text(json.dumps({"v": 1, "target": json.loads(text)[0]["id"],
                                        "groups": [{"name": "c", "kind": "output_copier"}]}))
            code, _ = out(["subnet", "prepare", str(spec), "--hotkey", "default", "--specs", d,
                           "--target", f"weak={ROOT / 'weak_subnet'}"])
            self.assertEqual(code, 2)


class FromAnotherFolder(unittest.TestCase):
    def test_the_selfaudit_finds_its_targets(self):
        with tempfile.TemporaryDirectory() as d, contextlib.chdir(d):
            for name in ("weak", "hardened", "guarded"):
                self.assertTrue((selfaudit.EXAMPLES / f"{name}_subnet" / "scenario.toml").is_file(), name)


class Apart(unittest.TestCase):
    """The commands that judge other people's specs do it in a process with limits."""

    def test_check_and_validator_judge_apart(self):
        chain = mock.Mock()
        with mock.patch("crucible.subnet.btchain.BittensorChain", chain), tempfile.TemporaryDirectory() as d, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            file = Path(d) / "v.json"
            file.write_text("{}", encoding="utf-8")
            with mock.patch("crucible.subnet.check.check", return_value=[]) as check:
                main(["subnet", "check", str(file), "--netuid", "1"])
            with mock.patch("crucible.subnet.validator.Validator") as made, mock.patch("crucible.subnet.cli.run_rounds", return_value=0):
                main(["subnet", "validator", "--netuid", "1", "--wallet", "w", "--hotkey", "h", "--state", str(Path(d) / "s.json"),
                      "--burn-uid", "0", "--once"])
        self.assertIs(check.call_args.kwargs["judging"], cli._apart)
        self.assertIs(made.call_args.kwargs["judging"], cli._apart)

    def test_a_validator_that_cannot_judge_does_not_start(self):
        """It would send everything to the burn uid, round after round."""
        err = io.StringIO()
        with mock.patch("crucible.subnet.btchain.BittensorChain") as chain, tempfile.TemporaryDirectory() as d, \
                mock.patch("crucible.subnet.isolate.isolated", side_effect=Unjudged("cannot start")), \
                mock.patch("crucible.subnet.cli.run_rounds", return_value=0) as rounds, contextlib.redirect_stderr(err):
            code = main(["subnet", "validator", "--netuid", "1", "--wallet", "w", "--hotkey", "h", "--state", str(Path(d) / "s.json"), "--once"])
        self.assertEqual(code, 2)
        self.assertIn("cannot judge", err.getvalue())
        rounds.assert_not_called()
        chain.assert_not_called()

    def test_a_target_too_small_to_attack_does_not_stop_the_start(self):
        small = mock.Mock(id="small@0123456789abcdef", limits=Limits(max_neurons=0, max_stake=0.0))
        spec = json.dumps({"v": 1, "target": small.id, "groups": [{"name": "copy", "kind": "output_copier"}]})
        with self.assertRaisesRegex(SpecError, "neurons"):
            parse_spec(spec, small.limits)
        with mock.patch("crucible.subnet.isolate.isolated") as judged:
            self.assertTrue(cli._can_judge({small.id: small}))
        judged.assert_not_called()

    def test_no_verdict_is_said_and_passed_on(self):
        err = io.StringIO()
        with mock.patch("crucible.subnet.isolate.isolated", side_effect=Unjudged("took too long")), contextlib.redirect_stderr(err), \
                self.assertRaises(Unjudged):
            cli._apart(mock.Mock(id="weak@1"), {}, ())
        self.assertIn("no verdict on a spec for weak@1", err.getvalue())

    def test_a_spec_that_cannot_be_read_or_stored_exits_2(self):
        good = ROOT / "subnet_specs" / "copier.json"
        with tempfile.TemporaryDirectory() as d:
            binary, taken = Path(d) / "bin.json", Path(d) / "taken"
            binary.write_bytes(b"\xff\xfe\x00")
            taken.write_text("a file, not a folder")
            for spec, folder in ((Path(d) / "none.json", Path(d) / "s"), (binary, Path(d) / "s"), (good, taken)):
                with self.subTest(spec=spec.name, folder=folder.name), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(["subnet", "prepare", str(spec), "--hotkey", SS58, "--specs", str(folder)]), 2)
                    self.assertTrue(err.getvalue().startswith("crucible: "), err.getvalue())

    def test_a_missing_sdk_exits_2_because_1_would_accuse_the_validator(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("sys.modules", {"bittensor": None}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            evidence = Path(d) / "e.json"
            evidence.write_text("{}")
            with self.assertRaises(SystemExit) as cm:
                main(["subnet", "check", str(evidence), "--netuid", "1"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("bittensor SDK", err.getvalue())


if __name__ == "__main__":
    unittest.main()
