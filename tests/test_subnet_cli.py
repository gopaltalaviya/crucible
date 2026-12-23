import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from crucible.cli import main
from crucible.subnet.protocol import parse_commit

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


if __name__ == "__main__":
    unittest.main()
