"""The numbers in the README come from real runs: each one is recomputed here, so the README cannot go stale."""

import contextlib
import io
import re
import unittest
from pathlib import Path

from crucible.cli import main
from crucible.report import verdicts
from crucible.scenario import load_scenario, override_all
from crucible.sim import run

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
WEAK = ROOT / "examples" / "weak_subnet" / "scenario.toml"


def cli(*argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        main(list(argv))
    return out.getvalue()


def copier_total(join: int, epochs: int, **yuma) -> float:
    changes = {"copy-validator.kind": "late_joiner", "copy-validator.join": join, "run.epochs": epochs, **yuma}
    return {v.group: v for v in verdicts(run(override_all(load_scenario(WEAK), changes)))}["copy-validator"].total


class ReadmeTest(unittest.TestCase):
    def test_the_weak_example_output_is_what_the_cli_prints(self):
        block = README.split("$ python -m crucible run examples/weak_subnet/scenario.toml\n", 1)[1].split("```", 1)[0]
        lines = [line for line in block.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 10)
        printed = cli("run", str(WEAK))
        for line in lines:
            self.assertIn(line, printed)

    def check_block(self, command: str, *argv: str, at_least: int = 1):
        block = README.split(f"$ python -m crucible {command}\n", 1)[1].split("```", 1)[0]
        lines = [line for line in block.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), at_least)
        printed = cli(*argv)
        for line in lines:
            self.assertIn(line, printed)

    def test_the_plugin_line_is_what_the_cli_prints(self):
        self.check_block("run examples/plugin_subnet/scenario.toml", "run", str(ROOT / "examples" / "plugin_subnet"))

    def test_the_ranked_lines_are_what_the_cli_prints(self):
        self.check_block("run examples/ranked_subnet/scenario.toml", "run", str(ROOT / "examples" / "ranked_subnet"), at_least=3)

    def test_the_report_lines_are_what_the_cli_prints(self):
        self.check_block("subnet report gate", "subnet", "report", "gate", at_least=4)

    def test_the_audit_lines_are_what_the_cli_prints(self):
        self.check_block("audit examples/hardened_subnet/scoring.py:score",
                         "audit", f"{ROOT / 'examples' / 'hardened_subnet' / 'scoring.py'}:score", at_least=5)

    def test_the_tipping_lines_are_what_the_cli_prints(self):
        self.check_block("tipping examples/weak_subnet/scenario.toml --param colluder.stake --from 2900 --to 3400",
                         "tipping", str(WEAK), "--param", "colluder.stake", "--from", "2900", "--to", "3400",
                         at_least=2)

    def test_the_near_copy_line_is_what_the_cli_prints(self):
        line = next(line for line in README.splitlines() if line.startswith("paraphraser         miner"))
        self.assertIn(line, cli("run", str(ROOT / "examples" / "near_copy_subnet")))

    def test_the_late_joiner_table_is_what_the_model_gives(self):
        rows = re.findall(r"^\| (\d+) \| (\d+)% \| (\d+)% \|$", README, re.MULTILINE)
        self.assertEqual([r[0] for r in rows], ["2", "4", "10", "30"])
        for after, classic, three in rows:
            for yuma, stated in (({}, classic), ({"yuma.version": 3}, three)):
                epochs = 10 + int(after)
                share = copier_total(10, epochs, **yuma) / (copier_total(0, epochs, **yuma) - copier_total(0, 10, **yuma))
                self.assertEqual(f"{share:.0%}", f"{stated}%", (after, yuma))


    def test_the_offline_half_of_the_recorded_chain_table_is_what_the_model_gives(self):
        # The chain half was recorded on a local chain and cannot be recomputed here; the offline half can.
        rules = {"Classic Yuma": {}, "Yuma 3": {"yuma.version": 3},
                 "Yuma 3 + liquid alpha": {"yuma.version": 3, "yuma.liquid_alpha": True},
                 "Yuma 3 + liquid alpha, `bonds_penalty = 0`":
                     {"yuma.version": 3, "yuma.liquid_alpha": True, "yuma.bonds_penalty": 0.0}}
        page = (ROOT / "crucible" / "web" / "index.html").read_text(encoding="utf-8")
        page_rows = re.findall(r'<tr><th scope="row">[^<]+</th><td>5 of 5</td><td>[^<]+</td><td>([0-9.]+) / ', page)
        readme_rows = dict(re.findall(r"^\| (.+?) \| \d+ of \d+ \| [0-9.]+% \| ([0-9.]+) / [0-9.]+", README, re.MULTILINE))
        self.assertEqual(list(readme_rows), list(rules))
        self.assertEqual(page_rows, list(readme_rows.values()))
        for label, yuma in rules.items():
            r = run(override_all(load_scenario(WEAK), {"run.epochs": 6, **yuma}))
            copier = {v.group: v for v in verdicts(r)}["copy-validator"]
            self.assertEqual(f"{copier.total:.3f}", readme_rows[label], label)
            self.assertEqual(copier.profits, label.endswith("`bonds_penalty = 0`"), label)


if __name__ == "__main__":
    unittest.main()
