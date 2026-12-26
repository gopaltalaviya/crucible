"""Command line: crucible run | sweep | audit | price | fix-check | tipping | chain | serve."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .page import render_html
from .report import format_table, timeline, tipping, to_json, verdicts
from .scenario import ScenarioError, load_scenario, override
from .sim import run


def _value(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _apply(scenario, sets: list[str]):
    for item in sets or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise ScenarioError(f"--set needs key=value, got {item!r}")
        scenario = override(scenario, key.strip(), _value(value.strip()))
    return scenario


def cmd_run(args) -> int:
    scenario = _apply(load_scenario(args.scenario), args.set)
    result = run(scenario)
    vs = verdicts(result)
    print(f"{Path(args.scenario).name}: {result.epochs} epochs, seed {scenario.seed}, kappa {scenario.yuma.kappa}\n")
    print(format_table(vs))
    if args.json:
        Path(args.json).write_text(json.dumps(to_json(vs, result), indent=2), encoding="utf-8")
    if args.html:
        Path(args.html).write_text(render_html(to_json(vs, result), timeline(result)), encoding="utf-8")
    return 1 if args.fail_on_profit and any(v.profits for v in vs) else 0


def cmd_sweep(args) -> int:
    base = _apply(load_scenario(args.scenario), args.set)
    values = [_value(v.strip()) for v in args.values.split(",") if v.strip()]
    if not values:
        raise ScenarioError("--values needs at least one value")
    rows, attack_groups = [], [g.name for g in base.groups if g.kind != "honest"]
    for value in values:
        vs = {v.group: v for v in verdicts(run(override(base, args.param, value)))}
        rows.append((value, {g: vs[g].profits for g in attack_groups}))
    width = max(12, *(len(g) + 2 for g in attack_groups))
    print(f"{args.param:<16}" + "".join(f"{g:>{width}}" for g in attack_groups))
    for value, marks in rows:
        print(f"{str(value):<16}" + "".join(f"{'PROFITS' if marks[g] else '-':>{width}}" for g in attack_groups))
    print()
    for g in attack_groups:
        flips = [(rows[i][0], rows[i + 1][0]) for i in range(len(rows) - 1)
                 if rows[i][1][g] != rows[i + 1][1][g]]
        for a, b in flips:
            print(f"{g}: verdict flips between {args.param} = {a} and {b}")
    return 0


def _num(x) -> str:
    return str(x) if isinstance(x, int) else f"{x:.6g}"


def cmd_tipping(args) -> int:
    base = _apply(load_scenario(args.scenario), args.set)
    lo, hi = _value(args.lo), _value(args.hi)
    tips = tipping(base, args.param, lo, hi, tol=args.tol)
    if not tips:
        print(f"Same verdicts at both ends ({args.param} = {_num(lo)} and {_num(hi)}). A verdict can still "
              "change in between and change back; crucible sweep shows the values in between.")
        return 0
    for t in tips:
        word = {True: "PROFITS", False: "contained"}
        print(f"{t.group}: {word[t.at_below]} at {args.param} = {_num(t.below)}, "
              f"{word[t.at_above]} from {_num(t.above)}")
    # Each Tip counts only the runs its own bisection added; the rest were shared, plus the two ends.
    print(f"{2 + sum(t.runs for t in tips)} runs in all.")
    return 0


def cmd_audit(args) -> int:
    from .audit import audit, audit_json, audit_page_data, format_audit
    result = audit(args.scoring, epochs=args.epochs, seed=args.seed,
                   allow_nondeterministic=args.allow_nondeterministic, max_scoring_ms=args.max_scoring_ms, dim=args.dim)
    print(format_audit(result))
    if args.json:
        Path(args.json).write_text(json.dumps(audit_json(result), indent=2), encoding="utf-8")
    if args.html:
        Path(args.html).write_text(render_html(audit_page_data(result)), encoding="utf-8")
    return 1 if args.fail_on_profit and result.profiting else 0


def cmd_price(args) -> int:
    from .breaking import format_price, price, price_json
    result = price(args.scoring, seeds=range(7, 7 + args.seeds), epochs=args.epochs, dim=args.dim, max_scoring_ms=args.max_scoring_ms,
                   copying=args.copying)
    print(format_price(result))
    if args.json:
        Path(args.json).write_text(json.dumps(price_json(result), indent=2), encoding="utf-8")
    low = result.lowest
    return 1 if args.min is not None and low is not None and low.percent < args.min else 0


def cmd_fix_check(args) -> int:
    from .breaking import check_fix, fix_json, format_fix
    result = check_fix(args.before, args.after, specs=args.spec or (), seeds=range(7, 7 + args.seeds), epochs=args.epochs,
                       dim=args.dim, max_scoring_ms=args.max_scoring_ms)
    print(format_fix(result))
    if args.json:
        Path(args.json).write_text(json.dumps(fix_json(result), indent=2), encoding="utf-8")
    return 0 if result.clean else 1


def cmd_chain(args) -> int:
    from .chain import ChainError, SubtensorBackend, chain_json, format_chain, run_on_chain
    scenario = _apply(load_scenario(args.scenario), args.set)
    try:
        result = run_on_chain(scenario, SubtensorBackend(args.endpoint), epochs=args.epochs, tempo=args.tempo,
                              total_stake=args.stake, log=lambda line: print(line, flush=True),
                              rebalance=not args.no_rebalance)
    except ChainError as e:
        print(f"crucible: {e}", file=sys.stderr)
        return 2
    except Exception as e:   # the SDK or the node failed mid-run: exit 2 (could not check), never 1 (disagrees)
        print(f"crucible: the chain run failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print()
    print(format_chain(result))
    if args.json:
        Path(args.json).write_text(json.dumps(chain_json(result), indent=2), encoding="utf-8")
    if args.html:
        from .page import render_chain_html
        Path(args.html).write_text(render_chain_html(chain_json(result)), encoding="utf-8")
    return 1 if args.fail_on_mismatch and not result.agrees else 0


def _port(text: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {text!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 0 to 65535, got {port}")
    return port


def cmd_serve(args) -> int:
    from .server import make_server, serve_until_stopped
    try:
        httpd = make_server(port=args.port)
    except OSError as e:   # bind failed: port in use, or not allowed
        reason = e.strerror or str(e)
        print(f"crucible: cannot listen on 127.0.0.1:{args.port}: {reason}. "
              "Is another server using it? Pick another with --port.", file=sys.stderr)
        return 2
    serve_until_stopped(httpd)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="crucible", description="Attack your subnet's incentive mechanism before the miners do.")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="run one scenario and report who profits")
    r.add_argument("scenario")
    r.add_argument("--set", action="append", metavar="KEY=VALUE", help="override, e.g. colluder.stake=5000")
    r.add_argument("--json", metavar="FILE", help="also write the verdicts as JSON")
    r.add_argument("--html", metavar="FILE", help="also write a self-contained HTML report")
    r.add_argument("--fail-on-profit", action="store_true", help="exit 1 if any attack profits (for CI)")
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("sweep", help="vary one setting and show where verdicts flip")
    s.add_argument("scenario")
    s.add_argument("--param", required=True, help="e.g. colluder.stake or yuma.kappa")
    s.add_argument("--values", required=True, help="comma-separated, e.g. 1000,3000,5000")
    s.add_argument("--set", action="append", metavar="KEY=VALUE")
    s.set_defaults(func=cmd_sweep)
    t = sub.add_parser("tipping", help="bisect one numeric setting to the exact value where each verdict flips")
    t.add_argument("scenario")
    t.add_argument("--param", required=True, help="e.g. colluder.stake or yuma.kappa")
    t.add_argument("--from", dest="lo", required=True, help="one end of the range")
    t.add_argument("--to", dest="hi", required=True, help="the other end; two integers bisect over integers")
    t.add_argument("--tol", type=float, help="stop when the bracket is this narrow (default: range / 1000)")
    t.add_argument("--set", action="append", metavar="KEY=VALUE")
    t.set_defaults(func=cmd_tipping)
    a = sub.add_parser("audit", help="run every built-in attack, one at a time, against a scoring function")
    a.add_argument("scoring", help="FILE.py:function, the subnet's scoring function")
    a.add_argument("--epochs", type=int, default=40, help="epochs per run (default 40)")
    a.add_argument("--seed", type=int, default=7)
    a.add_argument("--dim", type=int, default=16, help="size of each task's answer, if your function needs one (default 16)")
    a.add_argument("--max-scoring-ms", type=int, default=2000, help="time budget per scoring call (default 2000)")
    a.add_argument("--allow-nondeterministic", action="store_true",
                   help="skip the check that scoring gives the same scores twice on the same inputs")
    a.add_argument("--json", metavar="FILE", help="also write the scorecard as JSON")
    a.add_argument("--html", metavar="FILE", help="also write a self-contained HTML report")
    a.add_argument("--fail-on-profit", action="store_true", help="exit 1 if any attack profits (for CI)")
    a.set_defaults(func=cmd_audit)
    b = sub.add_parser("price", help="the smallest share of validator stake that gets each attack paid")
    b.add_argument("scoring", help="FILE.py:function, the subnet's scoring function")
    b.add_argument("--copying", type=int, default=0, metavar="PERCENT",
                   help="share of the stake that only copies weights, 0 to 40 (default 0)")
    b.add_argument("--min", type=int, metavar="PERCENT", help="exit 1 if the price to break is below this (for CI)")
    b.set_defaults(func=cmd_price)
    f = sub.add_parser("fix-check", help="replay every known attack on the old and the new scoring function; exit 1 while one is open")
    f.add_argument("before", help="FILE.py:function, the old version")
    f.add_argument("after", help="FILE.py:function, the new version")
    f.add_argument("--spec", action="append", metavar="FILE", help="also replay a miner's attack spec (repeatable)")
    f.set_defaults(func=cmd_fix_check)
    for q in (b, f):
        q.add_argument("--seeds", type=int, default=3, help="how many seeds to run (default 3)")
        q.add_argument("--epochs", type=int, default=40, help="epochs per run (default 40)")
        q.add_argument("--dim", type=int, default=16, help="size of each task's answer (default 16)")
        q.add_argument("--max-scoring-ms", type=int, default=2000, help="time budget per scoring call (default 2000)")
        q.add_argument("--json", metavar="FILE", help="also write the result as JSON")
    c = sub.add_parser("chain", help="replay a scenario on a local subtensor chain and compare it with the model")
    c.add_argument("scenario")
    c.add_argument("--endpoint", default="ws://127.0.0.1:9944", help="a local development chain only")
    c.add_argument("--epochs", type=int, default=12, help="epochs to run on chain (default 12)")
    c.add_argument("--tempo", type=int, help="blocks per epoch (default: enough for every validator to set weights)")
    c.add_argument("--stake", type=float, default=600.0, help="total stake to spread over the validators (default 600)")
    c.add_argument("--no-rebalance", action="store_true",
                   help="do not trim validators' stake back to the scenario's proportions each epoch; their shares then drift as dividends are staked")
    c.add_argument("--set", action="append", metavar="KEY=VALUE")
    c.add_argument("--json", metavar="FILE", help="also write the comparison as JSON")
    c.add_argument("--html", metavar="FILE", help="also write the comparison as a self-contained HTML page")
    c.add_argument("--fail-on-mismatch", action="store_true",
                   help="exit 1 if a verdict differs or the model is outside tolerance of the chain")
    c.set_defaults(func=cmd_chain)
    w = sub.add_parser("serve", help="open the web app on 127.0.0.1")
    w.add_argument("--port", type=_port, default=8770, help="0 to 65535; 0 picks a free port (default 8770)")
    w.set_defaults(func=cmd_serve)
    from .subnet.cli import add_parser
    add_parser(sub)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (ScenarioError, OSError) as e:   # a file that cannot be read or written is never 1, which means a finding
        print(f"crucible: {e}", file=sys.stderr)
        return 2
