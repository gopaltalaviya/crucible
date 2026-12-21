"""A self-contained HTML report: one file, no network, a CSP that allows only its own style and script."""

from __future__ import annotations

import base64
import hashlib
from html import escape

STYLE = """
:root{--bg:#ffffff;--surface:#f3f4f6;--fg:#16181d;--muted:#4b5260;--accent:#9a3412;--bad:#b91c1c;--ok:#166534;
--line:#d4d7dd;--bar:#6b7280;--r:10px;--gap:16px;color-scheme:light}
:root[data-theme="dark"]{--bg:#0f1115;--surface:#1a1d23;--fg:#e8eaee;--muted:#a6adb9;--accent:#fb923c;--bad:#f87171;
--ok:#4ade80;--line:#2c313a;--bar:#6b7280;color-scheme:dark}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#0f1115;--surface:#1a1d23;--fg:#e8eaee;
--muted:#a6adb9;--accent:#fb923c;--bad:#f87171;--ok:#4ade80;--line:#2c313a;--bar:#6b7280;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
.skip{position:absolute;left:-999px;top:8px;background:var(--surface);color:var(--fg);padding:8px 12px;border-radius:var(--r)}
.skip:focus{left:16px}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
header,main{max-width:960px;margin:0 auto;padding:var(--gap)}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:20px;margin:0;flex:1}
.mark{width:36px;height:36px;color:var(--accent)}
button{font:inherit;color:var(--fg);background:var(--surface);border:1px solid var(--line);border-radius:var(--r);
padding:6px 12px;cursor:pointer}
.hero{background:var(--surface);border-radius:var(--r);padding:20px;margin-bottom:var(--gap)}
.hero h2{margin:0 0 4px;font-size:26px}
.hero p{margin:0;color:var(--muted)}
.meta{display:flex;flex-wrap:wrap;gap:8px 20px;margin-top:12px;color:var(--muted);font-size:13px}
.rows{list-style:none;margin:0;padding:0;display:grid;gap:10px}
.row{border:1px solid var(--line);border-radius:var(--r);padding:12px 14px;display:grid;gap:6px}
.top{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 12px}
.name{font-weight:600;overflow-wrap:anywhere}
.kind{color:var(--muted);font-size:13px}
.tag{margin-left:auto;font-weight:600;font-size:13px}
.tag.profits{color:var(--bad)}.tag.contained{color:var(--ok)}.tag.benchmark{color:var(--muted)}
.detail{color:var(--muted);font-size:13px;overflow-wrap:anywhere}
.bar{width:100%;height:14px;display:block}
.bar .fill{fill:var(--bar)}.row.profits .bar .fill{fill:var(--bad)}.bar .tick{stroke:var(--fg);stroke-width:2}
.legend{color:var(--muted);font-size:13px;margin:8px 0 0}
.charts{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:var(--gap)}
.charts figure{margin:0;border:1px solid var(--line);border-radius:var(--r);padding:10px 12px;min-width:0}
.charts figcaption{color:var(--muted);font-size:13px;margin-bottom:4px}
.chart{display:block;width:100%;height:auto}
.chart text{fill:var(--muted);font-size:12px}
.chart .grid{stroke:var(--line);stroke-width:1}
.ln{fill:none;stroke:var(--bar);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.ln.profits{stroke:var(--bad)}.ln.contained{stroke:var(--ok)}.ln.benchmark{stroke:var(--muted)}
.ln.d1{stroke-dasharray:6 4}.ln.d2{stroke-dasharray:2 4}.ln.d3{stroke-dasharray:10 3 2 3}
.swatch{width:28px;height:10px;flex:none;align-self:center}
.wrap{overflow-x:auto;margin-bottom:var(--gap)}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--muted);font-weight:600}
.num{text-align:right;font-variant-numeric:tabular-nums}
td.profits{color:var(--bad);font-weight:600}td.contained{color:var(--ok);font-weight:600}td.benchmark{color:var(--muted)}
@media (max-width:700px){.charts{grid-template-columns:1fr}}
footer{max-width:960px;margin:0 auto;padding:var(--gap);color:var(--muted);font-size:13px}
@media (prefers-reduced-motion: no-preference){.bar .fill{transition:width .4s ease}}
"""

SCRIPT = """
(function(){var b=document.getElementById('theme'),r=document.documentElement;
function cur(){return r.getAttribute('data-theme')||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light')}
function label(){b.textContent=cur()==='dark'?'Light theme':'Dark theme';}
try{var s=localStorage.getItem('crucible-theme');if(s==='dark'||s==='light')r.setAttribute('data-theme',s)}catch(e){}
label();b.addEventListener('click',function(){var n=cur()==='dark'?'light':'dark';r.setAttribute('data-theme',n);
try{localStorage.setItem('crucible-theme',n)}catch(e){}label()})})();
"""

# Original mark: a crucible vessel with a single flame rising out of it.
MARK = ('<svg class="mark" viewBox="0 0 36 36" role="img" aria-label="Crucible mark">'
        '<path d="M18 3c3 4 5 6.5 5 9.5a5 5 0 0 1-10 0C13 9.5 15 7 18 3z" fill="currentColor"/>'
        '<path d="M6 15h24l-3 15a3 3 0 0 1-3 2.5H12A3 3 0 0 1 9 30z" fill="none" stroke="currentColor" stroke-width="2.5"'
        ' stroke-linejoin="round"/></svg>')


def _sha(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def _e(value) -> str:
    return escape(str(value), quote=True)


def _status(profits) -> tuple[str, str]:
    if profits is None:
        return "benchmark", "Benchmark"
    return ("profits", "Profits") if profits else ("contained", "Contained")


def _unit(v: dict) -> str:
    """What a score is measured in: a self-dealer's is its miners' pay, not dividends per unit of stake."""
    return "self_dealer" if v["kind"] == "self_dealer" else v["role"]


def _bar(value: float, benchmark: float, scale: float) -> str:
    w = 0.0 if scale <= 0 else max(0.0, min(100.0, 100 * value / scale))
    t = 0.0 if scale <= 0 else max(0.0, min(100.0, 100 * benchmark / scale))
    return (f'<svg class="bar" viewBox="0 0 100 14" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="fill" x="0" y="2" height="10" width="{w:.2f}" rx="2"/>'
            f'<line class="tick" x1="{t:.2f}" x2="{t:.2f}" y1="0" y2="14"/></svg>')


def _styles(vs: list[dict]) -> dict:
    """A line style per group: colour by verdict, and a dash pattern so groups with one verdict still differ."""
    seen: dict[tuple[str, str], int] = {}
    out: dict[str, str] = {}
    for v in vs:
        cls = _status(v["profits"])[0]
        key = (v["role"], cls)
        out[v["group"]] = f"{cls} d{seen.get(key, 0) % 4}"
        seen[key] = seen.get(key, 0) + 1
    return out


def _chart(series: dict, styles: dict, unit: float, label: str) -> str:
    """Pay per epoch as an SVG line chart. `unit` turns a share of emission into the percentage on the axis."""
    width, height, left, right, top, bottom = 360, 170, 44, 8, 8, 22
    lines = {name: [float(v) * unit for v in values] for name, values in series.items()}
    n = max((len(v) for v in lines.values()), default=0)
    peak = max([1e-12] + [v for values in lines.values() for v in values])

    def y(v: float) -> float:
        return height - bottom - (height - top - bottom) * v / peak

    parts = []
    for f in (0.0, 0.5, 1.0):
        parts.append(f'<line class="grid" x1="{left}" x2="{width - right}" y1="{y(f * peak):.1f}" y2="{y(f * peak):.1f}"/>'
                     f'<text x="{left - 6}" y="{y(f * peak) + 4:.1f}" text-anchor="end">'
                     f'{float(f"{f * peak:.2g}"):g}%</text>')
    parts.append(f'<text x="{left}" y="{height - 4}">epoch 1</text>'
                 f'<text x="{width - right}" y="{height - 4}" text-anchor="end">epoch {n}</text>')
    for name, values in lines.items():
        last = len(values) - 1   # a single epoch is drawn in the middle
        points = " ".join(f"{left + (width - left - right) * (i / last if last else 0.5):.1f},{y(v):.1f}"
                          for i, v in enumerate(values))
        parts.append(f'<polyline class="ln {_e(styles.get(name, ""))}" points="{points}"><title>{_e(name)}</title></polyline>')
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_e(label)}">'
            f'{"".join(parts)}</svg>')


def _swatch(style: str) -> str:
    return (f'<svg class="swatch" viewBox="0 0 28 10" aria-hidden="true">'
            f'<line class="ln {_e(style)}" x1="1" x2="27" y1="5" y2="5"/></svg>')


def render_html(data: dict, timeline: dict | None = None) -> str:
    """Render the dict produced by report.to_json as one HTML page; report.timeline adds pay per epoch."""
    vs = data["verdicts"]
    attacks = [v for v in vs if v["profits"] is not None]
    profiting = [v for v in attacks if v["profits"]]
    scale: dict[str, float] = {}
    for v in vs:  # miners and validators are measured in different units, so each has its own scale
        scale[_unit(v)] = max(scale.get(_unit(v), 0.0), float(v["score"]), float(v["benchmark"]))

    styles = _styles(vs)
    rows = []
    for v in vs:
        cls, word = _status(v["profits"])
        rows.append(
            f'<li class="row {cls}"><div class="top">{_swatch(styles[v["group"]]) if timeline else ""}'
            f'<span class="name">{_e(v["group"])}</span>'
            f'<span class="kind">{_e(v["role"])} · {_e(v["kind"])} · {_e(v["count"])} neuron(s)</span>'
            f'<span class="tag {cls}">{word}</span></div>'
            f'{_bar(float(v["score"]), float(v["benchmark"]), scale[_unit(v)])}'
            f'<div class="detail">score {float(v["score"]):.4g} · benchmark {float(v["benchmark"]):.4g}'
            f' · {_e(v["detail"])}</div></li>')

    n = len(profiting)
    headline = _e(data["headline"]) if data.get("headline") else (
        (f"{n} attack profits" if n == 1 else f"{n} attacks profit") + f" out of {len(attacks)}")
    title = data.get("title", "Crucible report")
    sub = ("Fix these before miners find them: " + ", ".join(_e(v["group"]) for v in profiting)
           if profiting else "Every simulated attack earned less than its threshold.")
    y = data.get("yuma", {})
    meta = "".join(f"<span>{_e(k)}: {_e(val)}</span>" for k, val in (
        ("scenario", data.get("scenario")), ("epochs", data.get("epochs")), ("seed", data.get("seed")),
        ("kappa", y.get("kappa")), ("alpha", y.get("alpha")), ("bonds penalty", y.get("bonds_penalty")),
        ("bond rule", y.get("bond_rule") or (("Yuma 3 with liquid alpha" if y.get("liquid_alpha") else "Yuma 3")
                                             if y.get("version") == 3 else "Classic Yuma"))) if val is not None)
    charts = ""
    if timeline:
        charts = (
            '<h2>Pay per epoch</h2><div class="charts">'
            "<figure><figcaption>Miners: share of each epoch's emission, per miner</figcaption>"
            + _chart(timeline["miners"], styles, 100.0, "Line chart of pay per miner in each epoch, one line per miner group.")
            + "</figure><figure><figcaption>Validators: share of each epoch's emission, per 1000 stake</figcaption>"
            + _chart(timeline["validators"], styles, 100000.0,
                     "Line chart of dividends per 1000 stake in each epoch, one line per validator group.")
            + '</figure></div><p class="legend">Red lines profit, green are contained, grey is honest work. '
              'Each group below shows its own line.</p>')

    main = (f'<section class="hero" aria-labelledby="headline"><h2 id="headline">{headline}</h2>'
            f'<p>{sub}</p><div class="meta">{meta}</div></section>'
            f'{charts}<h2>Groups</h2><ul class="rows">{"".join(rows)}</ul>'
            '<p class="legend">Bar: each group score. Line: the honest benchmark it is judged against. Miners are '
            'scored on emission share (per neuron; a sybil ring as a whole), validators on dividends per unit of stake; '
            'each role has its own scale. Results come from an offline model of Yuma Consensus, not from a live chain.</p>')
    return _document(title, main)


def _document(title: str, main: str) -> str:
    """The page shell: one pinned style, one pinned script, no other origin, both themes."""
    csp = (f"default-src 'none'; style-src 'sha256-{_sha(STYLE)}'; script-src 'sha256-{_sha(SCRIPT)}'; "
           "img-src 'none'; base-uri 'none'; form-action 'none'")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
        '<meta name="referrer" content="no-referrer">'
        f'<title>{_e(title)}</title><style>{STYLE}</style></head><body>'
        '<a class="skip" href="#main">Skip to report</a>'
        f'<header>{MARK}<h1>{_e(title)}</h1><button type="button" id="theme">Dark theme</button></header>'
        f'<main id="main">{main}</main>'
        '<footer>Generated by Crucible.</footer>'
        f'<script>{SCRIPT}</script></body></html>')


def _pct(x) -> str:
    return f"{float(x):.2%}"


def render_chain_html(data: dict) -> str:
    """Render the dict produced by chain.chain_json: the model's verdicts against the local chain's."""
    agrees = bool(data["agrees"])
    judged = [v for v in data["offline"] if v["profits"] is not None]
    differ = list(data["disagreements"])
    headline = "The chain agrees with the model" if agrees else "The chain and the model disagree"
    sub = (f"{len(judged) - len(differ)} of {len(judged)} verdicts the same"
           + (f" (differ: {', '.join(_e(g) for g in differ)})" if differ else "")
           + f"; ranking by pay {'the same' if data['same_ranking'] else 'different'}; at most "
           f"{_pct(data['incentive_gap'])} of incentive and {_pct(data['dividends_gap'])} of dividends went to "
           f"different neurons than the model predicts on the chain's own stake and weights "
           f"({'within' if data['model_holds'] else 'OUTSIDE'} tolerance).")
    meta = "".join(f"<span>{_e(k)}: {_e(v)}</span>" for k, v in (
        ("endpoint", data["endpoint"]), ("subnet", data["netuid"]), ("epochs", data["epochs"]),
        ("tempo", data["settings"].get("tempo")), ("stake off target", _pct(data["stake_error"])),
        ("stake outside the scenario", _pct(data["outside_stake"]))))
    rows = []
    for o, c in zip(data["offline"], data["chain"], strict=True):
        (oc, ow), (cc, cw) = _status(o["profits"]), _status(c["profits"])
        flag = "differs" if o["profits"] != c["profits"] else ""
        rows.append(f'<tr><td>{_e(o["group"])}</td><td>{_e(o["role"])} · {_e(o["kind"])}</td>'
                    f'<td class="num">{float(o["total"]):.3f}</td><td class="num">{float(c["total"]):.3f}</td>'
                    f'<td class="{oc}">{ow}</td><td class="{cc}">{cw}</td><td>{flag}</td></tr>')
    gaps = "".join(f'<tr class="epoch"><td class="num">{_e(g["epoch"])}</td><td class="num">{_pct(g["incentive"])}</td>'
                   f'<td class="num">{_pct(g["dividends"])}</td></tr>' for g in data["gaps"])
    main = (
        f'<section class="hero" aria-labelledby="headline"><h2 id="headline">{headline}</h2>'
        f'<p>{sub}</p><div class="meta">{meta}</div></section>'
        '<h2>Groups</h2><div class="wrap"><table><thead><tr><th scope="col">group</th><th scope="col">role · kind</th>'
        '<th scope="col" class="num">model share</th><th scope="col" class="num">chain share</th>'
        '<th scope="col">model verdict</th><th scope="col">chain verdict</th><th scope="col"></th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        '<h2>Model against the chain, per epoch</h2><div class="wrap"><table><thead><tr><th scope="col" class="num">epoch</th>'
        '<th scope="col" class="num">incentive gap</th><th scope="col" class="num">dividends gap</th></tr></thead>'
        f'<tbody>{gaps}</tbody></table></div>'
        '<p class="legend">Shares are of emission over the run: the model\'s, and the chain\'s own incentive and '
        'dividends split as the scenario splits them; they are not token amounts. A gap is the share of that epoch\'s '
        'payout the chain handed to different neurons than the model, run on the chain\'s own stake and weights.</p>')
    return _document("Crucible chain check", main)
