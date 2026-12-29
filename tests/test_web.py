"""The web app's page, style and script: self-contained, accessible, honest, with no unsafe DOM sinks."""

import html
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from crucible.page import MARK
from crucible.subnet import selfaudit


def _lum(c):
    lin = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
           for x in (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def tokens(block):
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))

WEB = Path(__file__).resolve().parent.parent / "crucible" / "web"
HTML = (WEB / "index.html").read_text(encoding="utf-8")
CSS = (WEB / "app.css").read_text(encoding="utf-8")
JS = (WEB / "app.js").read_text(encoding="utf-8")


REPO = "https://github.com/gopaltalaviya/crucible"


class PageTest(unittest.TestCase):
    def test_no_external_origins(self):
        # The one outside address is the footer's link to the source: a link a visitor follows, never a load.
        self.assertEqual(HTML.count(REPO), 1)
        self.assertRegex(HTML, rf'<a href="{REPO}"[^>]*>')
        for name, text in (("html", HTML.replace(f'href="{REPO}"', "")), ("css", CSS), ("js", JS)):
            with self.subTest(name):
                self.assertNotRegex(text, r"(?i)https?://|//[a-z0-9-]+\.[a-z]{2,}|@import|url\(")

    def test_the_page_lists_every_self_audit_attack(self):
        shown = re.findall(r"<li>(.*?)</li>", HTML.split('<ul class="held">')[1].split("</ul>")[0])
        names = [name for name, _, _ in selfaudit.ATTACKS]
        self.assertEqual(shown, [html.escape(n, quote=False) for n in names])
        self.assertIn(f"<b>{len(names)} of {len(names)}</b> held", HTML)

    def test_html_loads_only_its_own_two_assets(self):
        self.assertEqual(re.findall(r'<link[^>]*href="([^"]+)"', HTML), ["favicon.svg", "app.css"])
        icon = (WEB / "favicon.svg").read_text(encoding="utf-8")
        self.assertNotRegex(icon, r"(?i)<script|href=|\son[a-z]+=|url\(")
        self.assertEqual(re.findall(r'<script[^>]*src="([^"]+)"', HTML), ["app.js"])
        self.assertNotRegex(HTML, r"<script(?![^>]*src=)[^>]*>|<style|\sstyle=|\son[a-z]+=")

    def test_script_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        r = subprocess.run([node, "--check", str(WEB / "app.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_every_id_the_script_uses_exists(self):
        used = set(re.findall(r"\$\('([\w-]+)'\)", JS))
        self.assertGreater(len(used), 10)
        for ident in used:
            self.assertIn(f'id="{ident}"', HTML, ident)

    def test_ids_are_unique(self):
        ids = re.findall(r'\sid="([^"]+)"', HTML)
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_button_and_input_is_named(self):
        for b in re.findall(r"<button\b([^>]*)>(.*?)</button>", HTML, re.S):
            self.assertTrue("aria-label=" in b[0] or re.sub(r"<[^>]+>", "", b[1]).strip(), b)
        for i in re.findall(r'<(?:input|select)\b[^>]*\sid="([\w-]+)"', HTML):
            self.assertRegex(HTML, rf'<label[^>]*for="{i}"|aria-label', i)

    def test_no_unsafe_sinks(self):
        self.assertNotRegex(JS, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|"
                                r"setTimeout\(['\"]|\.src\s*=|href\s*=")

    def test_contrast_aa_in_both_themes(self):
        light = tokens(re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1))
        dark = tokens(re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\}', CSS, re.S).group(1))
        for name, theme in (("light", light), ("dark", dark)):
            for bg in ("bg", "surface"):
                for fg in ("fg", "muted", "accent", "bad", "ok"):
                    with self.subTest(theme=name, fg=fg, bg=bg):
                        self.assertGreaterEqual(contrast(theme[fg], theme[bg]), 4.5)
            with self.subTest(theme=name, fg="on-accent"):
                self.assertGreaterEqual(contrast(theme["on-accent"], theme["accent"]), 4.5)

    def test_themes(self):
        self.assertIn("prefers-color-scheme: dark", CSS)
        self.assertIn(':root:not([data-theme="light"])', CSS)
        self.assertIn('id="theme"', HTML)

    def test_motion_is_controlled(self):
        self.assertIn("prefers-reduced-motion: reduce", CSS)
        self.assertIn("prefers-reduced-motion", JS)
        self.assertIn("IntersectionObserver", JS)
        self.assertIn("visibilitychange", JS)
        self.assertIn("cancelAnimationFrame", JS)
        self.assertIn("AbortController", JS)
        for prop in re.findall(r"@keyframes[^{]+\{(.*?)\}\s*\}", CSS, re.S):
            self.assertNotRegex(prop, r"(?<![-\w])(width|height|top|left|margin|padding)\s*:")

    def test_accessibility_basics(self):
        self.assertIn('lang="en"', HTML)
        self.assertIn(":focus-visible", CSS)
        self.assertRegex(HTML, r'class="skip" href="#main"')
        self.assertIn('id="main"', HTML)
        self.assertIn('aria-live="polite"', HTML)
        self.assertNotIn('role="alert"', HTML)   # an empty alert region is announced as nothing; errors use polite regions
        self.assertIn('role="tablist"', HTML)
        self.assertGreaterEqual(HTML.count('role="tab"'), 3)
        self.assertIn("ArrowRight", JS)
        self.assertIn("aria-invalid", JS)
        self.assertRegex(HTML, r'role="dialog"[^>]*aria-modal="true"')

    def test_errors_are_announced_politely(self):
        for ident in ("stats-err", "sim-err", "judge-err"):
            self.assertRegex(HTML, rf'id="{ident}"[^>]*aria-live="polite"', ident)

    def test_logo_is_the_brand_mark(self):
        brand = WEB.parent.parent / "brand"
        self.assertEqual((WEB / "favicon.svg").read_text(encoding="utf-8"), (brand / "logo.svg").read_text(encoding="utf-8"))
        header = re.search(r'<header class="top">(.*?)</header>', HTML, re.S).group(1)
        halves = re.findall(r' d="([^"]+)"', (brand / "mark.svg").read_text(encoding="utf-8"))
        self.assertEqual(len(halves), 2)
        for name, text in (("header", header), ("report", MARK), ("wordmark", (brand / "wordmark.svg").read_text(encoding="utf-8"))):
            self.assertEqual(re.findall(r' d="([^"]+)"', text), halves, name)
        self.assertRegex(header, r"</svg>\s*Crucible\s*</a>")

    def test_footer_links_the_source_and_licence(self):
        footer = re.search(r"<footer>(.*?)</footer>", HTML, re.S).group(1)
        self.assertIn(f'<a href="{REPO}"', footer)
        self.assertIn("MIT licence", footer)

    def test_command_palette_keys(self):
        self.assertRegex(JS, r"ctrlKey|metaKey")
        self.assertIn("'/'", JS)
        self.assertIn("Escape", JS)

    def test_honest_labels(self):
        text = HTML + JS
        self.assertNotRegex(text, r"(?i)mainnet|production|live chain data")
        self.assertRegex(HTML, r"(?i)offline model")

    def test_scene_labels_stay_readable_on_phones(self):
        # The scene scales with its width: at 390px it is about 358px wide for a 540-unit viewBox.
        width = float(re.search(r'class="scene" id="scene" viewBox="0 0 (\d+)', HTML).group(1))
        narrow = re.search(r"@media \(max-width:560px\)\{(.*?)\n\}", CSS, re.S).group(1)
        size = float(re.search(r"\.scene text\{font-size:([\d.]+)px", narrow).group(1))
        self.assertGreaterEqual(size * 358 / width, 11)
        self.assertRegex(narrow, r"\.scene \.small\{display:none")
        self.assertRegex(CSS, r"(?m)^figure\{margin:0\}")  # default figure margins would shrink the scene

    def test_svg_text_stays_readable_on_the_smallest_phones(self):
        # At 320px the scene is 288px wide and a chart 262px wide (page gutters, card padding and border).
        smallest = re.search(r"@media \(max-width:360px\)\{(.*?)\n\}", CSS, re.S).group(1)
        for rule, shown, units in ((r"\.scene text", 288, 540), (r"\.chart text", 262, 360)):
            size = float(re.search(rule + r"\{font-size:([\d.]+)px", smallest).group(1))
            self.assertGreaterEqual(size * shown / units, 11, rule)
        # Side by side, the charts need a wide page; below that they stack.
        self.assertRegex(CSS, r"@media \(max-width:1100px\)\{\s*\.charts\{grid-template-columns:1fr\}")

    def test_small_controls_are_at_least_24px_tall(self):
        self.assertRegex(CSS, r"\.nav a\{[^}]*padding:6px 0")
        self.assertRegex(CSS, r'input\[type="range"\]\{[^}]*height:24px')

    def test_narrow_screens_get_a_menu_button(self):
        # The section links are hidden there, so the palette button must say what it is for.
        narrow = re.search(r"@media \(max-width:900px\)\{(.*?)\n\}", CSS, re.S).group(1)
        self.assertIn(".nav{display:none}", narrow)
        self.assertIn(".menu-label{display:inline}", narrow)
        self.assertRegex(HTML, r'aria-label="Search menu \(Ctrl\+K\)"')
        for ident in re.findall(r'<nav.*?</nav>', HTML, re.S)[0].split('href="#')[1:]:
            self.assertIn(f"go('{ident.split(chr(34))[0]}')", JS)

    def test_small_text_floor(self):
        for size in re.findall(r"font-size:\s*([\d.]+)px", CSS):
            self.assertGreaterEqual(float(size), 12)

    # --- the simulator covers what the tool can do ----------------------------------------
    def test_every_choice_the_server_allows_is_offered(self):
        from crucible import server
        for key, values in server.CHOICES.items():
            self.assertIn(f"set['{key}'] = ", JS, key)
            for value in values:
                if isinstance(value, str):
                    self.assertIn(f'<option value="{value}"', HTML, value)

    def test_the_script_only_sends_settings_the_server_allows(self):
        from crucible import server
        sent = set(re.findall(r"'([a-z-]+\.[a-z_]+)'", JS))
        self.assertGreaterEqual(len(sent), 8)
        self.assertLessEqual(sent, set(server.SETTINGS) | set(server.CHOICES))

    def test_every_built_in_attack_has_a_card(self):
        from crucible.agents import MINER_KINDS, VALIDATOR_KINDS
        attacks = len(MINER_KINDS) + len(VALIDATOR_KINDS) - 2
        self.assertEqual(HTML.count('<div class="card">'), attacks)

    def test_all_three_examples_can_be_picked(self):
        from crucible import server
        for example in server.EXAMPLES:
            self.assertIn(f'<option value="{example}"', HTML)
            self.assertIn(f"'{example}'", JS)

    # --- owner tools and the judge's working ------------------------------------------------
    def test_owner_tools_offer_exactly_what_the_server_runs(self):
        from crucible import server
        options = {i: re.findall(r'<option value="(\w+)"', re.search(rf'<select id="{i}">(.*?)</select>', HTML, re.S).group(1))
                   for i in ("price-rule", "price-copying", "fix-before", "fix-after")}
        for ident in ("price-rule", "fix-before", "fix-after"):
            self.assertEqual(options[ident], list(server.RULES))
        self.assertEqual([int(v) for v in options["price-copying"]], list(server.COPYING))
        self.assertIn("this page never runs a visitor's code", re.sub(r"\s+", " ", HTML))

    def test_owner_tools_never_say_a_rule_is_safe(self):
        self.assertNotRegex(HTML + JS, r"(?i)\b(is|are) (safe|secure)\b")
        self.assertIn("not every attack", JS)

    def test_counting_numbers_are_read_out_once(self):
        """A live region would announce every step of a number that counts up."""
        self.assertRegex(JS, r"moving\.setAttribute\('aria-hidden', 'true'\)")
        self.assertRegex(CSS, r"\.vh\{position:absolute")

    def test_the_hero_shows_who_is_paid_and_waits_when_unseen(self):
        label = re.search(r'id="scene"[^>]*aria-label="([^"]+)"', HTML).group(1)
        for word in ("finder", "15 seeds", "is paid", "copier", "gets nothing"):
            self.assertIn(word, label)
        self.assertIn("Illustration of the mechanism", HTML)
        self.assertRegex(JS, r"if \(!reduce\.matches\) playScene\(\)")
        self.assertRegex(JS, r"const quiet = \(\) => document\.hidden \|\| \$\('hero'\)\.classList\.contains\('paused'\)")

    def test_the_lying_validator_figures_are_the_recorded_ones(self):
        section = re.search(r'<section id="chain">(.*?)</section>', HTML, re.S).group(1)
        readme = (WEB.parent.parent / "README.md").read_text(encoding="utf-8")
        for figure in ("48.3%", "51.7%"):
            self.assertIn(figure, section)
            self.assertIn(f"| {figure} |", readme)

    def test_hidden_fields_stay_hidden(self):
        self.assertRegex(CSS, r"\[hidden\]\{display:none!important\}")

    def test_charts_are_labelled_and_never_colour_alone(self):
        for ident in ("chart-m", "chart-v"):
            self.assertRegex(HTML, rf'<svg[^>]*id="{ident}"[^>]*role="img"[^>]*aria-label="[^"]+"')
        self.assertRegex(CSS, r"\.ln\.d1\{stroke-dasharray")   # groups with one verdict differ by dash, not colour
        self.assertIn("createElementNS", JS)

    def test_chain_figures_are_the_recorded_ones_and_say_so(self):
        section = re.search(r'<section id="chain">(.*?)</section>', HTML, re.S).group(1)
        self.assertRegex(section, r"(?i)recorded on a local development chain")
        self.assertRegex(section, r"(?i)these figures are recorded, not read from a chain now")
        readme = (WEB.parent.parent / "README.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\| (?:Classic Yuma|Yuma 3)[^\n]*\| (\d of \d) \| ([\d.]+%) \| ([\d.]+) / ([\d.]+)", readme, re.M)
        self.assertEqual(len(rows), 4)
        for row in rows:
            for figure in row:
                self.assertIn(figure, section)

    def test_the_live_section_shows_no_figure_of_its_own(self):
        """Every number in it comes from the running subnet, so nothing may look live while nothing was read."""
        section = re.search(r'<section id="live"[^>]*>(.*?)</section>', HTML, re.S).group(1)
        self.assertNotRegex(re.sub(r"<[^>]+>", "", section), r"\d")
        self.assertRegex(section, r'id="live-state"[^>]*role="status"')
        self.assertIn("'/api/live'", JS)
        for said in ("Out of date", "Not connected", "hidden"):
            self.assertIn(said, JS)

    def test_the_command_can_be_copied(self):
        self.assertIn('id="cmd"', HTML)
        self.assertIn('id="copy"', HTML)
        self.assertIn("clipboard", JS)

    def test_the_copied_command_leaves_out_only_what_the_scenario_files_already_say(self):
        from crucible.scenario import load_scenario
        table = re.search(r"const FILE_VALUES = \{(.*?)\};", JS, re.S).group(1)
        values = {k: v.strip("'") for k, v in re.findall(r"'([\w.-]+)': ('[^']*'|[\d.]+)", table)}
        self.assertGreaterEqual(len(values), 8)
        examples = WEB.parent.parent / "examples"
        for folder in ("weak_subnet", "hardened_subnet", "near_copy_subnet"):
            s = load_scenario(examples / folder)
            for key, value in values.items():
                section, field = key.split(".")
                raw = s.raw.get(section) if section in ("run", "yuma") else next(
                    (g for g in s.raw["group"] if g["name"] == section), None)
                if raw is None or (key == "run.scoring" and folder != "near_copy_subnet"):
                    continue
                default = {"count": 1}.get(field)
                with self.subTest(example=folder, key=key):
                    self.assertEqual(str(raw.get(field, default)), value)


    # --- the red-team subnet: judge an attack spec ------------------------------------------
    def test_judge_form_offers_the_judge_targets_and_posts_to_the_api(self):
        from crucible import server
        form = re.search(r'<form[^>]*id="judge-form".*?</form>', HTML, re.S).group(0)
        self.assertEqual(sorted(re.findall(r'<option value="([\w]+)"', form)), sorted(server.JUDGE_TARGETS))
        self.assertIn("'/api/judge'", JS)
        self.assertIn(f"const JUDGE_MAX_GROUPS = {server.JUDGE_MAX_GROUPS};", JS)
        for ident in ("judge-add", "judge-run", "judge-groups", "judge-out", "judge-err", "j-weak", "j-hard", "j-blend",
                      "j-ranked"):
            self.assertIn(f'id="{ident}"', HTML)
        self.assertRegex(HTML, r'id="judge-out"[^>]*aria-live="polite"')

    def test_judge_form_knows_each_attack_kind_role(self):
        from crucible.subnet import spec
        def js_list(name):
            body = re.search(rf"const {name} = \[(.*?)\];", JS, re.S).group(1)
            return set(re.findall(r"'([a-z_]+)'", body))
        self.assertEqual(js_list("MINER_ATTACKS"), set(spec.ATTACK_MINER_KINDS))
        self.assertEqual(js_list("VALIDATOR_ATTACKS"), set(spec.ATTACK_VALIDATOR_KINDS))
        self.assertEqual(js_list("NEEDS_TARGETS"), set(spec.NEEDS_TARGETS))

    def test_judge_presets_are_specs_the_server_accepts(self):
        """The presets are read out of the script and judged by the server's own code."""
        import json

        from crucible import server
        body = re.search(r"const JUDGE_PRESETS = (\{.*?\n  \});", JS, re.S).group(1)
        body = re.sub(r"([{,]\s*)([a-z]+):", r'\1"\2":', body).replace("'", '"')
        presets = json.loads(re.sub(r",(\s*\})", r"\1", body))
        found = {k: [f["kind"] for f in server.judge_payload(v)["findings"]] for k, v in presets.items()}
        self.assertEqual(found, {"j-weak": ["output_copier"], "j-hard": [], "j-blend": ["blend"], "j-ranked": ["junk"]})

    def test_judge_form_has_the_settings_a_blend_needs(self):
        self.assertIn("const HAS_NOISE = ['blend', 'noisy_copier'];", JS)
        self.assertIn("g.mix = mix;", JS)
        self.assertIn("g.noise = noise;", JS)

    def test_judge_result_says_contained_and_that_seeds_are_fixed(self):
        self.assertIn("Contained: no attack reproduced on all 15 seeds", JS)
        self.assertRegex(JS, r"(?i)fixed demo seeds")

    def test_subnet_section_explains_the_flow(self):
        section = re.search(r'<section id="subnet">(.*?)</section>', HTML, re.S).group(1)
        for word in ("commits a hash", "15 seeds", "first", "Contained"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
