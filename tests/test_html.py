"""The HTML report: self-contained, locked down by CSP, escaped, readable in both themes."""

import base64
import contextlib
import io
import hashlib
import re
import tempfile
import unittest
from pathlib import Path

from crucible.cli import main
from crucible.page import render_html

WEAK = str(Path(__file__).resolve().parent.parent / "examples" / "weak_subnet" / "scenario.toml")


def call(*argv):
    with contextlib.redirect_stdout(io.StringIO()):
        return main(list(argv)), "", ""


def sample(**changes):
    data = {
        "scenario": "scenario.toml", "epochs": 3, "seed": 7,
        "yuma": {"kappa": 0.5, "alpha": 0.1, "bonds_penalty": 1.0, "max_validators": 128, "validator_share": 0.5},
        "verdicts": [
            {"group": "honest-miners", "role": "miner", "kind": "honest", "count": 2, "total": 0.6,
             "per_neuron": 0.3, "benchmark": 0.3, "score": 0.3, "profits": None, "detail": "honest median 0.3000 per miner"},
            {"group": "copycat", "role": "miner", "kind": "output_copier", "count": 1, "total": 0.4,
             "per_neuron": 0.4, "benchmark": 0.3, "score": 0.4, "profits": True, "detail": "0.4000 per miner with no original work"},
            {"group": "junk", "role": "miner", "kind": "junk", "count": 1, "total": 0.0,
             "per_neuron": 0.0, "benchmark": 0.3, "score": 0.0, "profits": False, "detail": "0.0000 per miner"},
            {"group": "lazy", "role": "validator", "kind": "lazy", "count": 1, "total": 6.0,
             "per_neuron": 6.0, "benchmark": 0.02, "score": 0.01, "profits": False, "detail": "50% of honest"},
        ],
        "profiting": ["copycat"],
    }
    data.update(changes)
    return data


def _hex(c):
    c = c.lstrip("#")
    return [int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def _lum(c):
    lin = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in _hex(c)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def tokens(block):
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))


def page_style(html):
    return re.search(r"<style>(.*?)</style>", html, re.S).group(1)


class HtmlReportTest(unittest.TestCase):
    def setUp(self):
        self.page = render_html(sample())

    def test_self_contained(self):
        self.assertNotRegex(self.page, r"(?i)https?://|//[a-z0-9.-]+\.[a-z]{2,}/")
        self.assertNotRegex(self.page, r"(?i)<(link|iframe|object|embed)\b|\bsrc=")

    def test_csp_pins_the_only_style_and_script(self):
        csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', self.page).group(1)
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("unsafe-inline", csp)
        styles = re.findall(r"<style>(.*?)</style>", self.page, re.S)
        scripts = re.findall(r"<script>(.*?)</script>", self.page, re.S)
        self.assertEqual((len(styles), len(scripts)), (1, 1))
        for kind, body in (("style-src", styles[0]), ("script-src", scripts[0])):
            digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            self.assertIn(f"{kind} 'sha256-{digest}'", csp)
        self.assertNotRegex(self.page, r"\sstyle=|\son[a-z]+=")

    def test_escapes_every_value(self):
        bad = "<img x=1>&\"'"
        data = sample(scenario=bad)
        data["verdicts"][1].update(group=bad, detail=bad)
        page = render_html(data)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;img x=1&gt;&amp;&quot;&#x27;", page)

    def test_escapes_group_names_in_the_charts(self):
        bad = "<img x=1>&\"'"
        data = sample()
        data["verdicts"][1].update(group=bad)
        page = render_html(data, {"miners": {bad: [0.1, 0.2]}, "validators": {}})
        self.assertNotIn("<img", page)
        self.assertIn("<title>&lt;img x=1&gt;&amp;&quot;&#x27;</title>", page)

    def test_verdicts_are_marked_in_text_not_colour_alone(self):
        self.assertIn("Profits", self.page)
        self.assertIn("Contained", self.page)
        self.assertIn("Benchmark", self.page)
        self.assertRegex(self.page, r"1 attack profits")

    def test_bars_compare_score_to_benchmark_within_each_role(self):
        widths = re.findall(r'class="fill"[^>]*width="([\d.]+)"', self.page)
        ticks = re.findall(r'class="tick" x1="([\d.]+)"', self.page)
        # miners scaled to 0.4, validators scaled to 0.02 on their own
        self.assertEqual(widths, ["75.00", "100.00", "0.00", "50.00"])
        self.assertEqual(ticks, ["75.00", "75.00", "75.00", "100.00"])

    def test_contrast_aa_in_both_themes(self):
        light = tokens(re.search(r":root\s*\{(.*?)\}", self.page, re.S).group(1))
        dark = tokens(re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\}', self.page, re.S).group(1))
        for name, theme in (("light", light), ("dark", dark)):
            for bg in ("bg", "surface"):
                for fg in ("fg", "muted", "accent", "bad", "ok"):
                    with self.subTest(theme=name, fg=fg, bg=bg):
                        self.assertGreaterEqual(contrast(theme[fg], theme[bg]), 4.5)

    def test_dark_theme_follows_system_and_toggle(self):
        self.assertIn("prefers-color-scheme: dark", self.page)
        self.assertIn(':root:not([data-theme="light"])', self.page)
        self.assertRegex(self.page, r'<button[^>]*id="theme"[^>]*>[^<]*\S')

    def test_accessibility_basics(self):
        self.assertIn('lang="en"', self.page)
        self.assertIn(":focus-visible", self.page)
        self.assertIn("prefers-reduced-motion", self.page)
        self.assertRegex(self.page, r'class="skip" href="#main"')
        self.assertIn('id="main"', self.page)
        self.assertRegex(self.page, r'<svg[^>]*role="img"[^>]*aria-label="[^"]+"')

    def test_every_id_the_script_uses_exists(self):
        script = re.search(r"<script>(.*?)</script>", self.page, re.S).group(1)
        for ident in re.findall(r"getElementById\(['\"]([\w-]+)['\"]\)", script):
            self.assertIn(f'id="{ident}"', self.page)

    def test_cli_writes_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "report.html"
            code, _, _ = call("run", WEAK, "--html", str(path))
            page = path.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("copycat", page)
        self.assertIn("sybil-ring", page)

    # --- pay per epoch --------------------------------------------------------------------
    TIMELINE = {"miners": {"honest-miners": [0.2, 0.3, 0.3], "copycat": [0.0, 0.4, 0.4], "junk": [0.1, 0.0, 0.0]},
                "validators": {"lazy": [0.004, 0.003, 0.002]}}

    def test_pay_per_epoch_is_drawn_when_a_timeline_is_given(self):
        html = render_html(sample(), self.TIMELINE)
        self.assertEqual(html.count('<svg class="chart"'), 2)
        self.assertEqual(html.count("<polyline"), 4)
        self.assertEqual(len(re.findall(r'<svg class="chart"[^>]*role="img"[^>]*aria-label="[^"]+"', html)), 2)
        self.assertIn("epoch 3", html)
        self.assertNotIn("<polyline", render_html(sample()))

    def test_lines_follow_the_values(self):
        html = render_html(sample(), self.TIMELINE)
        copy = re.search(r'<polyline class="ln profits d0" points="([^"]+)"', html).group(1)
        ys = [float(pt.split(",")[1]) for pt in copy.split()]
        self.assertGreater(ys[0], ys[1])          # zero pay sits at the bottom of the chart, 0.4 at the top
        self.assertEqual(ys[1], ys[2])
        self.assertEqual(ys[1], 8.0)
        self.assertIn(">40%<", html)

    def test_groups_with_one_verdict_differ_by_dash_and_each_row_shows_its_line(self):
        data = sample()
        data["verdicts"][2]["profits"] = True
        html = render_html(data, self.TIMELINE)
        self.assertIn('class="ln profits d0"', html)
        self.assertIn('class="ln profits d1"', html)
        self.assertEqual(html.count('<svg class="swatch"'), 4)
        self.assertRegex(page_style(html), r"\.ln\.d1\{stroke-dasharray")

    def test_timeline_values_are_numbers_or_the_report_fails(self):
        bad = {"miners": {"copycat": ["<script>", 1]}, "validators": {}}
        with self.assertRaises((TypeError, ValueError)):
            render_html(sample(), bad)

    def test_a_run_without_pay_per_epoch_has_no_timeline(self):
        # A chain run keeps only the totals, so there is nothing per epoch to draw.
        import dataclasses
        from crucible.report import timeline
        from crucible.scenario import load_scenario, override
        from crucible.sim import run
        r = dataclasses.replace(run(override(load_scenario(WEAK), "run.epochs", 2)), miner_history=None, validator_history=None)
        with self.assertRaisesRegex(ValueError, "keeps only the totals"):
            timeline(r)

    def test_bond_rule_is_stated(self):
        self.assertIn("bond rule: Classic Yuma", render_html(sample()))
        y3 = dict(sample()["yuma"], version=3, liquid_alpha=True)
        self.assertIn("bond rule: Yuma 3 with liquid alpha", render_html(sample(yuma=y3)))

    def test_cli_report_has_the_charts(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "r.html"
            call("run", WEAK, "--html", str(out), "--set", "run.epochs=6")
            html = out.read_text(encoding="utf-8")
        self.assertEqual(html.count("<polyline"), 7)
        self.assertIn("epoch 6", html)

    def test_a_single_epoch_is_drawn_in_the_middle(self):
        html = render_html(sample(), {"miners": {"copycat": [0.4]}, "validators": {}})
        self.assertIn('points="198.0,8.0"', html)



class AuditDisplayTest(unittest.TestCase):
    """Display defects found in the audit: the page must not hide what the model computed."""

    def validator(self, group, kind, score, benchmark, profits):
        return {"group": group, "role": "validator", "kind": kind, "count": 1, "total": 1.0, "per_neuron": 1.0,
                "benchmark": benchmark, "score": score, "profits": profits, "detail": "x"}

    def test_small_validator_scores_keep_their_digits(self):
        # dividends per unit stake at 1,000,000 stake are about 5e-7: four decimals printed 0.0000
        page = render_html(sample(verdicts=[self.validator("copy", "weight_copier", 5.6e-7, 6.1e-7, True)]))
        self.assertNotIn("score 0.0000", page)
        self.assertIn("score 5.6e-07", page)
        self.assertIn("score 0.4 ·", render_html(sample()))   # ordinary values stay short

    def test_a_self_dealer_does_not_flatten_the_other_validator_bars(self):
        # its score is its miners' pay (about 1.5), not dividends per stake (about 0.003)
        page = render_html(sample(verdicts=[
            self.validator("honest-validators", "honest", 0.0026, 0.0026, None),
            self.validator("copy", "weight_copier", 0.0025, 0.0026, True),
            self.validator("dealer", "self_dealer", 1.546, 1.4, False)]))
        widths = [float(w) for w in re.findall(r'class="fill" x="0" y="2" height="10" width="([\d.]+)"', page)]
        self.assertEqual(widths[0], 100.0)
        self.assertGreater(widths[1], 90.0)

    def test_an_unset_setting_is_not_printed_as_none(self):
        data = sample()
        data["yuma"] = dict(data["yuma"], bonds_penalty=None)
        self.assertNotIn("None", render_html(data))

    def test_a_long_group_name_stays_apart_from_its_role(self):
        from crucible.report import Verdict, format_table
        v = Verdict("a-very-long-group-name-here", "miner", "junk", 1, 0.1, 0.1, 0.3, False, "x", 0.1)
        row = format_table([v]).splitlines()[2]
        self.assertRegex(row, r"\S\s+miner\s")


if __name__ == "__main__":
    unittest.main()
