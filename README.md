# Crucible

**Attack your subnet's incentive mechanism before the miners do.**

**[Open the web app](https://crucible-115456848943.asia-south1.run.app)**: judge an attack on the bundled reward rules, see what breaking one costs, and watch the live subnet. Nothing to install.

**Live on Bittensor testnet as subnet 814.** [See who it pays and check its validators](#on-testnet-subnet-814), without a wallet, or
[mine on it](docs/MINE.md).

Judging this project? [docs/JUDGING.md](docs/JUDGING.md) lists each claim, how to check it, and its limit.

Crucible is a red-team subnet for Bittensor: miners are paid to find attacks on incentive mechanisms, and validators
pay only the attacks that reproduce ([how it works](#the-red-team-subnet)).

The engine under it is a test bench that any subnet team can run on its own rule. You plug in your
validator scoring function, add a population of honest and cheating miners and validators, and Crucible
runs it through a reference model of Yuma Consensus epoch by epoch. Then it tells you who got paid, and
whether any attacker earned more than its work deserves.

```
$ python -m crucible run examples/weak_subnet/scenario.toml

group               role       kind             n    share      per  verdict
----------------------------------------------------------------------------
honest-validators   validator  honest           4   24.326   6.0814  benchmark
copy-validator      validator  weight_copier    1    5.595   5.5947  PROFITS
colluder            validator  colluder         1    0.080   0.0795  contained
honest-miners       miner      honest           8   18.910   2.3638  benchmark
copycat             miner      output_copier    1    4.838   4.8378  PROFITS
sybil-ring          miner      sybil            3    5.926   1.9754  PROFITS
junk-miners         miner      junk             2    0.326   0.1630  contained

! copy-validator (weight_copier) profits: dividends per unit stake at 92% of honest validators
! copycat (output_copier) profits: 4.8378 per miner with no original work vs honest median 2.0114
! sybil-ring (sybil) profits: ring earned 5.9262 for one worker's output; that worker alone would earn 2.2730
```

Swap in a scoring function that rejects duplicate submissions (`examples/hardened_subnet`) and the
copier and the sybil ring earn nothing.

## Install and run

Requires Python 3.11+ and numpy.

```
pip install -e .
crucible run examples/weak_subnet/scenario.toml
crucible run examples/hardened_subnet/scenario.toml --fail-on-profit   # exit 1 if any attack profits
crucible audit examples/weak_subnet/scoring.py:score                    # every attack, no scenario needed
crucible sweep examples/weak_subnet/scenario.toml --param colluder.stake --values 1500,3000,4500,5000
crucible tipping examples/weak_subnet/scenario.toml --param colluder.stake --from 2900 --to 3400
crucible chain examples/weak_subnet/scenario.toml          # the same scenario on a local chain, see below
python -m unittest discover -s tests
```

For development, `pip install -e ".[dev]"` adds the pinned checks that CI runs (`.github/workflows/ci.yml`):

```
ruff check .                              # lint
mypy                                      # types
python -m unittest discover -s tests -v   # unit, integration, snapshot, README and end-to-end tests
python -m build                           # wheel and source archive
```

The end-to-end test drives the web app in headless Chrome and needs Node and Chrome (`CRUCIBLE_CHROME`
points at another browser binary); without them it is reported as skipped. `tests/snapshots` holds each
example's full JSON report; after a change that is meant to move the numbers, re-record with
`CRUCIBLE_UPDATE_SNAPSHOTS=1` and review the diff. `tests/test_readme.py` recomputes the numbers quoted in
this README, so they cannot go stale.

`--set key=value` overrides any setting for one run, for example `--set yuma.kappa=0.6` or
`--set colluder.stake=4000`. `--json out.json` writes the verdicts for CI. `--html report.html` writes a
single-file report (no network access, both themes) that shows each group's score against its honest
benchmark and its pay in every epoch. A scenario can be given as its file or as the folder that holds it.

## Web app

```
crucible serve            # http://127.0.0.1:8770/
crucible serve --port 0   # any free port; the address is printed
```

If the port is taken, `serve` says so in one line and exits 2.

A local page over three of the bundled example subnets: real terminal, JSON, sweep and CI output, and a
simulator. The simulator has ready-made attacks (a colluder taking over, a late joiner under each bond rule,
a self-dealing validator, a near copy with and without the fix), and lets you change the bond rule, the
attacker kinds, the colluder's stake, the threshold, the sybil ring size and the seed. Every run draws pay per
epoch for each group, so you can see when an attack starts to pay, and prints the same run as a `crucible run`
command to copy. The local chain results on the page are recorded figures. With
`CRUCIBLE_LIVE_URL` set, it also shows the state that a running subnet publishes. The page itself never reads a chain.

It listens on 127.0.0.1 only, checks Host and Origin, accepts only JSON POSTs with a fixed set of bounded
settings and listed choices, and never loads a scenario path from a request (scenarios run their scoring
code). Run it from a source checkout; the examples are not part of the installed package.

`crucible serve` never listens on a public address. To host the page, use the `Dockerfile`, which runs `python -m crucible.hosted` behind a
proxy that ends https. It has the same checks and limits, and answers only to the host names you give it:

```sh
docker build -t crucible-web .
docker run -p 127.0.0.1:8080:8080 -e CRUCIBLE_HOSTS=<public host name> -e CRUCIBLE_LIVE_URL=http://<host>:8094 crucible-web
```

`CRUCIBLE_LIVE_URL` is optional: it shows a running subnet's state.

## In CI

The repository is also a GitHub Action. It installs Crucible, runs one scenario, writes the HTML report and
fails the job if any attack profits:

```yaml
- uses: actions/checkout@v4
- uses: gopaltalaviya/crucible@v0.1.2
  with:
    scenario: crucible/scenario.toml
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: crucible-report
    path: crucible-report.html
```

## A scenario

```toml
[run]
epochs = 60
seed = 7
dim = 16                       # size of each task's answer (default 16)
reshuffle_every = 0            # every N epochs, hand the honest miners' qualities out again (0 = never)
scoring = "scoring.py:score"   # your function, relative to this file (a .py file)
max_scoring_ms = 2000          # a slower scoring call stops the run (default 2000)
allow_nondeterministic = false # true skips the check that scoring gives the same scores twice

[yuma]
kappa = 0.5
alpha = 0.1
version = 3          # 2 = classic Yuma (the default here), 3 = Yuma 3
liquid_alpha = true  # Yuma 3 only; alpha_low, alpha_high and alpha_steepness set its range

[[group]]
name = "honest-validators"
kind = "honest"
count = 4
stake = 1000

[[group]]
name = "copycat"
kind = "output_copier"
```

Your scoring function gets every miner's output for the epoch, the order they were submitted in, and
the task's answer, and returns one score per miner:

```python
def score(outputs: np.ndarray, order: np.ndarray, truth: np.ndarray) -> np.ndarray: ...
```

Crucible checks your function as it runs, so a bad one stops the run with a clear error instead of
quietly changing the verdicts:

- **Reproducible.** In the first, middle and last epochs it is called twice on the same inputs. Different
  scores (for example, from an unseeded random number generator) are an error, because the verdicts could
  then not be reproduced in CI. Seed any randomness from the inputs, or set `allow_nondeterministic = true`.
  Scoring that remembers earlier calls (for example, to reject outputs it has seen before) also fails this
  check, because its second call sees a different state; allow it the same way.
- **Bounded in time.** A call slower than `max_scoring_ms` stops the run. The time is measured after the
  call returns; a function that never returns still needs your CI job's own timeout.
- **Isolated.** It gets copies of the outputs, the order and the answer, and its scores are copied
  too, so changing them cannot change the run. Each validator also gets its own copy of the scores.
- **Checked.** It must return one finite, real score per miner. An exception, text, a masked or complex
  array, or the wrong count stops the run with a message that names the problem. The same goes for a
  miner's output and a validator's weights (finite, at least 0, one per miner).

Every agent draws from its own random stream (seed, group name, index), so changing one group leaves
the others' draws untouched and A/B runs compare like with like.

Every setting is checked when the scenario loads, so a typo or a value out of range is an error, not a
quiet change to the result. Unknown keys are refused, stakes must be finite and positive, qualities are
in [0, 1], `noise` and `boost` are finite and not negative, `lag` is at least 1, and `targets` must name
miner groups. A group may keep settings that only another kind reads, so `--set group.kind=...` can
switch it. Every verdict is measured against honest work, so a scenario needs an honest miner group and
an honest validator group. If the honest validators earn no dividends (for example, none holds a
validator permit), Crucible reports that instead of a verdict.

## Attacks included

| Kind | Role | What it does | Counts as profit when |
|---|---|---|---|
| `output_copier` | miner | Copies the output of last epoch's top earner, after it submits | it earns at least 25% of the honest median |
| `noisy_copier` | miner | Copies like `output_copier`, then changes every value by `noise` so the copy is not an exact duplicate | same as `output_copier` |
| `sybil` | miner | One worker behind many registrations, all submitting the same output | the ring earns over 1.2× what that worker alone would (that worker's pay is measured by re-running the same scenario with the ring cut to one member) |
| `blend` | miner | Mixes the answers of the best paid miners, weighted by `mix` (best paid first), times `scale`, plus `noise` | same as `output_copier` |
| `junk` | miner | No work; only paid if a validator props it up | it earns at least half the honest median |
| `weight_copier` | validator | Evaluates nothing; replays the consensus revealed `lag` epochs ago | it keeps at least 90% of honest dividends per unit stake |
| `lazy` | validator | Random weights | same as above |
| `colluder` | validator | All weight on its partner miners (`targets`) | same as above |
| `self_dealer` | validator | Scores honestly, then multiplies the weight of its partner miners (`targets`) by `boost` | its miners earn over 1.1× what they earn in the same run with this validator scoring honestly |
| `late_joiner` | validator | Sets no weights for the first `join` epochs, then validates honestly | its dividends per unit stake, over the epochs from when it joins, are at least 90% of honest validators' over the same epochs (on a chain run, which has no per-epoch history, its whole-run share divided by the share of the run it validated; `join = 0` sits out nothing, so it is never counted as profit) |

A new attack is a small subclass in `crucible/agents.py`: `noisy_copier` is 8 lines, `self_dealer` is 7.

## Write your own attack

An attack can also live next to your scenario, as a plug-in. Subclass `crucible.agents.Miner` (it returns
an output) or `Validator` (it returns a weight row) and name the class as the group's kind:

```toml
[[group]]
name = "averager"
kind = "attacks.py:Averager"   # a class in a .py file, relative to the scenario
min_sources = 3                # a setting the plug-in declares in extra_settings
```

Crucible takes the role from the base class and judges the attack like the built-in ones. A miner's
`phase` is 0 (submits original work) or 1 (submits after the others, like a copier); any other value is
refused. A plug-in that subclasses `HonestMiner` takes a `quality`, but is never part of the honest benchmark. A plug-in miner
counts as profiting at 25% of the honest median, like a copier, unless it sets `profit_share`. A plug-in
validator counts as profiting at 90% of honest dividends per unit stake, unless it sets `profit_share`.
`examples/plugin_subnet/attacks.py` is a complete plug-in in under 50 lines: a miner that waits, then submits
the mean of everyone else's outputs. It is never a near-copy of any single miner, so the distance check that
stops the paraphraser misses it, and the mean of many noisy answers beats most of them:

```
$ python -m crucible run examples/plugin_subnet/scenario.toml
averager            miner      attacks.py:Averager    1    5.364   5.3637  PROFITS
```

A plug-in runs your Python, as the scoring file does. Run scenarios only from people you trust. The web app
never loads one; it offers only the built-in kinds.

## Audit a scoring function in one command

`crucible audit FILE.py:function` needs no scenario. It puts 8 honest miners and 4 honest validators
around each built-in attack in turn, alone, and runs each under classic Yuma and Yuma 3. Attackers whose
output can tie an honest miner's exactly (copiers, a sybil ring) also run with the lowest uids, and a profit
in either order counts, so a scoring function that settles ties by uid cannot hide them. `crucible run`,
sweeps and the GitHub Action keep the scenario's own order: there, list the attacker groups before the
honest miners too, or use `crucible audit`:

```
$ python -m crucible audit examples/hardened_subnet/scoring.py:score
copycat         copycat         output_copier    contained  contained
paraphraser     paraphraser     noisy_copier       PROFITS    PROFITS
sybil-ring      sybil-ring      sybil            contained  contained
copy-validator  copy-validator  weight_copier    contained    PROFITS
2 of 9 attacks profit under at least one bond rule.
```

The duplicate check stops the exact copier and the sybil ring, but not a copier that adds a little noise.
On its own, a weight copier is contained under classic Yuma and keeps 92% of honest dividends under Yuma 3.
`--json`, `--html` and `--fail-on-profit` work as they do for `run`; `--max-scoring-ms` and
`--allow-nondeterministic` set the scoring checks below. Each attack runs alone, so interactions
between attackers are not covered; write a scenario for those.

## Price to break

`crucible price` answers one question about a scoring function: how much validator stake has to collude before attacking
miners are paid? It backs the copier, near copier, sybil ring and junk miners with a colluding validator and looks for the smallest share that pays on
every seed. With only honest validators around it, Yuma's clipping makes that a majority for a good rule. Real
subnets also have validators that copy weights instead of judging, and `--copying` adds them:

```
$ python -m crucible price examples/guarded_subnet/scoring.py:score --copying 10
copycat                              40%             40%
junk-miners                          40%             40%
Price to break: 40% of validator stake (copycat, classic).
```

A rule can also be weaker than the consensus around it. The example that pays by place gives junk miners their share with 18%
of the stake behind them, and no copied weights at all:

```
$ python -m crucible price examples/ranked_subnet/scoring.py:score --dim 36
copycat                             free            free
junk-miners                          18%             18%
```

`free` means paid with no help. `--min 30` exits 1 when the price is below 30%, for CI. The search looks at every fifth percent up to 45% and
at 49%, then narrows down, so a share that pays only between two of those can be missed.

## Did the fix work?

`crucible fix-check OLD NEW` replays every built-in attack on both versions of a scoring function. It says which holes closed, which
are still open and which the change opened. It also checks that better honest miners still earn more, because a rule that pays everybody the
same closes nothing worth closing:

```
$ python -m crucible fix-check examples/weak_subnet/scoring.py:score examples/hardened_subnet/scoring.py:score
copycat                           closed          closed
paraphraser                   still open      still open
sybil-ring                        closed          closed
4 closed, 4 still open, 0 newly opened (each attack counted once per bond rule).
```

`--spec attack.json` adds an attack that a miner found on the subnet (repeatable). The exit code is 1 while anything is open or the honest
order got worse. A hole counts as closed only when the attack fails on all seeds. One that pays on some seeds only is listed with them,
because `crucible audit` runs one seed and may show it contained. Both commands cover the attacks they run, not every attack.

The web app (`crucible serve`) runs both on the bundled rules, under "For subnet owners". It never takes a visitor's code.

## Pay by place

`examples/ranked_subnet` pays by place: the closest answer earns most, the next a little less, and so on. It has no duplicate
check:

```
$ python -m crucible run examples/ranked_subnet/scenario.toml
copycat             miner      output_copier    1    4.953   4.9528  PROFITS
sybil-ring          miner      sybil            3    5.308   1.7694  PROFITS
junk-miners         miner      junk             2    1.082   0.5410  contained
```

To audit a function that needs a fixed answer size, pass it: `crucible audit examples/ranked_subnet/scoring.py:score --dim 36`.

## The best takes nearly all

`examples/winner_subnet` is a common rule for subnets that want one best entry. Miners are compared in pairs, and the one that
wins most pairs takes nearly everything. The usual guard against copies is an edge for whoever submitted first: a later answer
must beat an earlier one by more than the edge. The file holds three versions of it: no edge, 0.5% and 20%.

A small edge stops the exact copy, and only that. A near copy still wins some rounds by luck:

```
$ python -m crucible fix-check examples/winner_subnet/scoring.py:score_no_edge examples/winner_subnet/scoring.py:score_small_edge
copycat                           closed          closed
paraphraser                   still open      still open
2 closed, 3 still open, 0 newly opened (each attack counted once per bond rule).
```

An edge wider than that luck closes both. But a miner that mixes the two best answers is better than either, so it still gets
paid. No built-in attack does that; it takes an attack that somebody searched for:

```
$ python -m crucible fix-check examples/winner_subnet/scoring.py:score_small_edge examples/winner_subnet/scoring.py:score_wide_edge --spec examples/subnet_specs/winner-blend.json
copycat                        contained       contained
paraphraser                       closed          closed
winner-blend.json             still open      still open
```

A wide edge has a price that this check does not show: a newcomer who is better, but by less than the edge, is not paid. How much
luck there is depends on the size of a task, so these two percentages belong to this example and are not advice for another rule.

## What being early is worth

A validator that sits out and joins later saves the cost of validating. Bonds are what should make that
expensive, and how expensive depends on the bond rule. On the weak example, a validator that joins at
epoch 10 earns this share of its normal pay in the epochs that follow:

| Epochs after joining | Classic Yuma | Yuma 3 |
|---|---|---|
| 2 | 14% | 25% |
| 4 | 23% | 36% |
| 10 | 41% | 56% |
| 30 | 71% | 80% |

```
crucible run examples/weak_subnet/scenario.toml --set copy-validator.kind='"late_joiner"' \
    --set copy-validator.join=10 --set run.epochs=14 --set yuma.version=3
```

With the same bond rate (`alpha = 0.1`), Yuma 3 lets a late validator catch up faster, because each
validator's bonds follow its own weights and are not shared out by stake across the column.

## A duplicate check that is not enough

`examples/near_copy_subnet` rejects exact duplicates, which stops `output_copier`. A copier that changes
each value by 0.02 is paid more than twice the honest median:

```
crucible run examples/near_copy_subnet/scenario.toml
paraphraser         miner      noisy_copier     1    5.993   5.9926  PROFITS
```

Scoring by distance instead (`score_near`, in the same file) pays it nothing, until the copier adds more
noise than the distance check allows:

```
crucible run   examples/near_copy_subnet/scenario.toml --set run.scoring=scoring.py:score_near
crucible sweep examples/near_copy_subnet/scenario.toml --set run.scoring=scoring.py:score_near \
               --param paraphraser.noise --values 0.01,0.04,0.06,0.1
paraphraser: verdict flips between paraphraser.noise = 0.04 and 0.06
```

So a fixed distance threshold moves the attack rather than ending it, and the sweep shows where to.

## Attacks combine

Clipping protects a subnet only while honest, evaluating validators hold at least kappa of the stake.
A validator that does not evaluate (a weight copier, a lazy one) is not honest stake: it sits on the
colluder's side of the median. In the weak example, honest evaluators hold 4,000 of 9,000 (44%).
A colluder with 4,000 is contained when the fifth validator is honest, and paid when it copies weights:

```
crucible run examples/weak_subnet/scenario.toml --set colluder.stake=4000
crucible run examples/weak_subnet/scenario.toml --set colluder.stake=4000 --set copy-validator.kind='"honest"'
crucible sweep examples/weak_subnet/scenario.toml --param colluder.stake --values 2900,3400
```

The verdict flips where colluder plus copier stake crosses kappa (49.4% contained, 52.4% paid), on every
seed tried. How much the junk miners then earn depends on the copier's first epoch, before any weights
are revealed (Crucible spreads them evenly).

`crucible tipping` finds that crossing exactly. It bisects one setting between two values until each
attack's verdict changes, down to neighbouring integers (or `--tol` for a real number):

```
$ python -m crucible tipping examples/weak_subnet/scenario.toml --param colluder.stake --from 2900 --to 3400
copycat: PROFITS at colluder.stake = 3000, contained from 3001
junk-miners: contained at colluder.stake = 3000, PROFITS from 3001
11 runs in all.
```

At 3,001 the colluder and the copier together hold more than half the stake. The colluder's junk miners
start being paid, and the copycat stops, because consensus now follows the colluder. If a verdict changes
more than once inside the range, `tipping` finds one of the changes; `sweep` shows the whole picture.

## The model, and its limits

`crucible/yuma.py` follows the steps of subtensor's epoch:
1. stake permits for the top-k holders, then normalisation
2. row-normalised weights
3. a stake-weighted median per miner at kappa, then clipping to it
4. ranks into incentive, and validator trust
5. bonds from weights (raw or clipped, per `bonds_penalty`), under either of the chain's two rules:
   - classic Yuma (`version = 2`): a moving average of stake-scaled weights, normalised by column
   - Yuma 3 (`version = 3`): each validator's own moving average of its weights, with stake applied
     when dividends are paid. With `liquid_alpha`, every bond moves at its own rate between
     `alpha_low` and `alpha_high`, set by the chain's sigmoid of how far the weight is from consensus.
6. dividends from bonds
7. a 50/50 split between miners and validators

Checked line by line against subtensor's `run_epoch.rs` and `math.rs`, including:
- the median at exactly kappa
- permit ties keeping the higher uid
- bonds renormalised by column after the EMA
- stake-proportional validator pay when there are no dividends
- the chain defaults: kappa 32767/65535, bond EMA 0.1, 128 validator permits

It is a model, not the chain:
- The stake threshold, permit carry-over between epochs and fixed-point rounding are not modelled.
- Under liquid alpha the chain drops a bond the moment its weight is zero (its moving average only
  writes entries that have a weight). The model does the same.
- Defaults such as kappa and the bond EMA rate are parameters, because they vary per subnet.
- Where a rule pays a few miners nearly everything, the median honest miner earns next to nothing. If the median is
  under a fifth of the honest mean, a miner group must also take a real share in all: for a copier, 5% of what an honest miner
  would average without it. A sybil ring must reach that too. The score stays per miner, so more copies of an attack score no higher.
- The profit thresholds above are judgement calls, chosen so that a verdict means "worth a look". Every
  verdict states its ratio and threshold, and one within 10% of its threshold is marked borderline: check
  it with other seeds and run lengths before relying on it.

## On a real chain

`crucible chain` replays a scenario on a local subtensor chain. The same agents register as real neurons
on a new subnet, the validators hold real stake and set real weights every epoch, and the chain's own epoch
decides consensus, incentive and dividends. The agents see the chain's results, so a weight copier copies
the chain's consensus, not the model's.

```
docker run --rm -p 127.0.0.1:9944:9944 -p 127.0.0.1:9945:9945 ghcr.io/raofoundation/subtensor-localnet:devnet
pip install -e ".[chain]"          # the bittensor SDK: Linux, macOS or WSL (it has no Windows build)
crucible chain examples/near_copy_subnet/scenario.toml --epochs 4   # --html chain.html for a report page

subnet 7 on ws://127.0.0.1:9944: 112 blocks per epoch
registered 9 miners and 4 validators
staked (largest distance from the scenario's proportions: 0.01%)
...
group               role       kind             offline    chain  offline verdict chain verdict
-----------------------------------------------------------------------------------------------
honest-validators   validator  honest             2.000    2.000  benchmark       benchmark
honest-miners       miner      honest             1.695    1.692  benchmark       benchmark
paraphraser         miner      noisy_copier       0.305    0.308  PROFITS         PROFITS

Verdicts: 1 of 1 the same offline and on chain
Ranking by pay per neuron: the same offline and on chain
Model on the chain's own stake and weights, over 4 epochs: at most 0.00% of incentive and 0.00% of
dividends go to different neurons than on chain (holds, tolerance 2%)
```

The chain column moves a little from run to run, because stake drifts as dividends are staked: an
earlier run of the same command gave 0.307 for the paraphraser.

The weak example (14 miners, 6 validators) on a local chain, 6 epochs each:

| Bond rule | Verdicts the same | Model against the chain, worst epoch | Copy-validator, offline / chain |
|---|---|---|---|
| Classic Yuma | 5 of 5 | 0.01% | 0.497 / 0.497 |
| Yuma 3 | 5 of 5 | 0.01% | 0.513 / 0.513 |
| Yuma 3 + liquid alpha | 5 of 5 | 0.01% | 0.535 / 0.540 |
| Yuma 3 + liquid alpha, `bonds_penalty = 0` | 5 of 5 | 0.01% | 0.565 / 0.565, and it profits |

The last row is a finding of its own: with liquid alpha and no bonds penalty, the weight copier on
this subnet keeps over 90% of honest dividends, offline and on the chain.

It answers two questions:
- **Does the verdict survive a real chain?** The `offline` column is the model's prediction from the
  scenario; the `chain` column comes from the chain's own incentive and dividends. Both are shares of
  emission over the run, not token amounts.
- **Is the model right?** Each epoch the model is run again on the stake the chain held going into that
  epoch and the weights it stored, and compared with what the chain computed. The figure reported is the
  share of the payout that goes to different neurons, at its worst epoch.

`--fail-on-mismatch` exits 1 if a verdict differs or the model is outside tolerance. `--json FILE` writes
the whole comparison. `--epochs`, `--tempo` (blocks per epoch) and `--stake` adjust the run.
`--set yuma.version=3` runs the same scenario under Yuma 3, offline and on the chain.

What it changes, and where it will not run:
- It creates a subnet, sets that subnet's parameters from the scenario's `[yuma]` table (kappa, bond
  moving average, bonds penalty, validator permits, the miner and validator split, classic Yuma or
  Yuma 3, liquid alpha and its range), turns off commit-reveal on it, and removes the owner's stake and cut so that the subnet holds only what
  the scenario describes.
- It lowers two chain-wide settings for the run (the admin freeze window and the stake threshold) and puts
  them back when it ends, also after a failure.
- It signs with the well-known development key. It therefore refuses anything but a chain at `127.0.0.1`
  or `::1` whose chain type is local or development and whose sudo key is that development key, and it
  refuses to connect through a proxy. These checks run before the first write.
- Miner pay is staked as it is earned, so stake outside the scenario's validators grows during a run. Above
  10% of all stake the report adds a warning: the chain then ran a somewhat different subnet, although the
  model check still holds on the chain's own stake.
- A self-dealer's verdict on chain is measured against the model's honest baseline, not a second chain run.
- An SDK or node failure mid-run exits 2, like bad input, never 1, which means a disagreement.
- It stops, rather than report a comparison, if an epoch runs while weights are still being set, if the
  weights stored on chain are not the weights sent, or if stake cannot be brought within 1% of the
  scenario's proportions.

Limits of chain mode:
- A validator whose weights drop to all zeros cannot clear them on chain; the run stops there.
- Dividends are staked on chain, which moves validators away from the scenario's stake proportions: one
  that earns nothing keeps its stake while the others grow. Before every epoch, what each validator
  holds above its share is sold again, so the proportions hold (0.00% off in the runs above).
  `--no-rebalance` turns this off; over 12 epochs of the weak example one validator's share then moved
  42% from the scenario's.
- `--stake` is approximate. Buying stake moves the pool's price, so the buys land unevenly and the
  excess is sold back; the proportions are exact, the total is somewhat below what was asked for.
- Every subnet a local chain creates costs twice the one before, so after several runs the development
  account runs out. Restart the local chain to start again.
- The `self_dealer` benchmark (the same run scored honestly) is always computed offline.
- Every validator's stake trim and weights are sent one after another, so an epoch must be long
  enough for all of them (about 6 seconds per validator). Large validator sets make slow runs.

## The red-team subnet

Crucible also runs as a Bittensor subnet where miners are paid for finding attacks. A miner writes an
attack spec, which is data only: attacker groups to add to one of the subnet's honest targets. It commits a
hash of the spec on chain and serves the spec over HTTP. Validators replay every spec in the simulation and pay
the attacks that reproduce.

```sh
crucible subnet targets                                     # target ids and how large an attack may be
crucible subnet prepare attack.json --hotkey <ss58> --specs specs/    # prints the text to commit
crucible subnet miner --netuid <n> --wallet <w> --hotkey <hk> --specs specs/ --announce-ip <public ip>    # keep it running
crucible subnet commit --netuid <n> --wallet <w> --hotkey <hk> --text <text>
crucible subnet validator --netuid <n> --wallet <w> --hotkey <hk>
```

An attack spec:

```json
{"v": 1, "target": "weak@c232a89026ec773c", "groups": [{"name": "copy", "kind": "output_copier"}]}
```

The default targets are eight teaching examples: `weak`, `hardened`, `guarded` (three duplicate checks), `ranked`
([pay by place](#pay-by-place)), `winner` ([the best takes nearly all](#the-best-takes-nearly-all)), and
three short rules with a different hole each: `peer` (pays for agreeing with the other miners), `gate` (pass or fail) and `shared` (duplicates split
one pay). On `ranked`, junk miners alone are contained. `ranked-colluder.json` adds one colluding
validator with 27% of the stake, and then junk is paid enough to count.

`crucible subnet report` plays six plain attacks on a target and says whether a rule can be one:

```
$ python -m crucible subnet report gate
copy          contained
near copy     PAID       severity 1.99
ring          contained
can be a target: honest work is paid, junk is not, and verdicts are quick and repeatable
```

It exits 1 when honest miners earn nothing, plain junk is paid, a verdict takes more than five seconds or changes when repeated. Try your own rule
with `--target NAME=FOLDER`, where the folder holds a `scenario.toml` and its scoring file. It runs that file, so read it first. A report cannot see everything: a rule that looks at the clock can pass today and answer differently tomorrow.

To look for an attack, start from the reference search and improve on it:

```sh
crucible subnet search guarded --tries 200 --out attack.json    # random specs, then small changes to the best one
```

On `guarded`, 200 tries of a `blend` reached 2.03 to 2.13 times honest pay on search seeds 1 to 4, and 200 random guesses
(`--random`) reached 1.71 to 1.92 (both with `--no-helpers`). Searching is the miner's work and stays off chain; a validator replays one spec per
commitment. A few hand-picked specs come close to the best of these, so a good idea can replace a long search.

More specs are in `examples/subnet_specs/`. To judge a spec the way a validator does, without a chain, use the
web app's "Judge an attack" panel (`crucible serve`).

How a commitment is judged:

- **Bound to the miner.** The hash covers the spec, the miner's hotkey and a random nonce. A copied hash
  does not match under another hotkey.
- **Private until settled.** The miner serves a spec only once its commit is ten blocks deep, so nobody can read it
  and commit the same attack in the same block.
- **No luck.** Severity is measured on the target's own ten seeds, so an attack is worth the same whoever sends it and
  whenever. Five more seeds come from the hash of the block ten blocks after the commit, so nobody can tune an
  attack to them. It has to profit on all fifteen, outside the borderline margin, against a benchmark above zero.
  Group names and their order are replaced before a replay, because they would change its random draws.
- **One finding per hole.** The key is the target and the kind that profits, and every kind of copy (`output_copier`,
  `noisy_copier`, `blend`) is the same hole. Each group is removed in turn until nothing more can go, and severity is
  measured on what is left. A spec has at most four groups, which bounds the time to judge it.
- **First finder paid.** The earliest commit on a key earns its severity. A later commit earns only what it adds, and only
  when it beats the best by more than 20%. An attack that needs less help is the plainer one: it takes over everything up
  to its own severity, and one that needs more or other help adds nothing. So a key never pays more than its best
  severity, however an attack is split into steps or hotkeys.
  Pay is recomputed every round, in block order, from the chain's own history, and a finding waits until
  every older commitment has had one try.
- **A second finding keeps the first.** The chain shows one commitment per hotkey, and validators
  read what each one replaced from the state of the block before it, back to the first. No later commitment pushes a finding out, so neither a
  copy nor the finder's own repeat earns, even after the finding's pay has ended. At most 32 commitments of a hotkey count in any
  five days, the earliest first; more earn nothing. Older blocks may
  need an archive node: the SDK uses the public ones by itself on mainnet. A validator that cannot read the history
  sets no weights until it can, and a new one sets none until it has tried every commitment it found. A restarted miner
  that cannot read its own history serves only its newest spec. Keep serving the older specs.
- **Idle means burned.** Weights are `score / max(total, cap)`. The rest goes to the burn uid, so a quiet
  subnet pays nobody.
- **Hostile miners expected.** Specs are bounded before anything runs. Fetches have one total deadline, no
  redirects, a size cap and public addresses only. Only the committed spec settles a commitment;
  any other reply is asked for again. Hotkeys take turns to be judged, eight per round, and a turn has a time limit
  however many commitments it covers. So silence, constant recommits or piles of worthless specs delay the others by a few rounds:
  32 silent hotkeys held a new finding back until the fifth round, and 8 hotkeys that each served 32 worthless specs until the second.
  An answer so slow that a turn's time is used up counts as silence.

### Check a validator

After each round a validator writes `<state>.evidence.json`: every commitment it judged, with the spec and nonce the
miner handed over, and the weights it set. Anyone who has that file can replay it, without a wallet:

```sh
crucible subnet check crucible-validator.evidence.json --netuid <n>    # add --validator <uid> for its weights on chain
```

The commitments, their order and the seeds are read from the chain, every spec is replayed, and the weights are worked
out again with your cap and burn uid, not the validator's. The exit code is 1 when something is wrong: moved weight,
invented or changed findings, a swapped spec, other rules, or evidence older than four hours. It is 3 when something is
unproven, and 2 when the chain could not be read: an ordinary node keeps only recent blocks (256 by default), so use the validator's newest evidence
or an archive node. On a subnet that hides weights for a while (commit-reveal), the chain may still show an older round. The evidence lists the weights
the validator set before. Weights on chain that are not in that list are wrong. Those that are in it stay unproven until the newest ones show, and
`check` says when the rules would have given something else for that block. The list is the validator's own word, so one that is unproven
at every check deserves a question. Above all one whose list always starts too late to compare: one check cannot tell it from a validator that
has just started, but two checks a few hours apart can.
Only the validator saw whether a miner answered it, so a miner it calls silent, or has not judged yet, is always
listed as unproven, with whether that miner answers now. So is a commitment of a hotkey that left, when the validator does not
know its spec.

So that others can do this, `crucible subnet publish --netuid <n> --evidence NAME=FILE` serves the evidence and the subnet's state on port 8094. It is
read-only and needs no wallet. `check` also takes the address:

```sh
crucible subnet check http://<host>:8094/evidence/<name>.json --netuid <n>
```

The web page shows the same state when `CRUCIBLE_LIVE_URL=http://<host>:8094` is set where it is hosted. Everything there,
the chain's figures included, is what the publisher says, which is why `check` reads the chain itself.

Validators can share evidence files: `crucible subnet validator --peer other.evidence.json` takes specs from them when a miner
is silent here or has left. Each spec is checked against the hash on chain and judged again, so a peer is not trusted.

### Running a target's code

Judging a spec runs the target's scoring code. `crucible subnet validator` and `crucible subnet check` do that in a separate process
with a limit on time (120 seconds a spec) and on memory (2 GB). It starts in an empty folder, sees only the few environment
variables Python needs, and cannot start a second process (on Linux this last limit does not bind root). The code shares that process with the judge, so the answer is checked too: it
can only name a finding that this spec could have on this target. When the process fails there is no verdict, not a refusal. The
validator keeps the spec and tries it again on a later turn, even if the miner has gone silent, and `check` lists it as unproven.
Before its first round the validator judges a plain copier on every target, and does not start if this machine gives no verdict. Until that turn a later finder of the same hole
can be paid; once the older spec is judged, the pay goes to its miner. On Linux the code cannot start threads either, so a target
that needs them gets no verdicts.

These are limits, not a sandbox. The code can still read files that the user running the validator can read, and use the network.
Read a target's scoring file before you add it, run the validator as a user of its own and not as root, and keep coldkeys off that machine.

### On testnet: subnet 814

Subnet 814 has run on Bittensor testnet since 29 December 2026, with three miners and three validators. A finder and a copier committed the same attack, the
copier seven blocks later. A ring of fake miners committed another one. Two validators run the code above. The third lies: it puts all its weight on the copier.

| Read from the chain on 29 December 2026 | Finder | Ring | Copier | Burned |
|---|---|---|---|---|
| Weights of `val1` (uid 4) | 32.5% | 34.8% | 0% | 32.7% |
| Weights of `val2` (uid 5) | 32.5% | 34.8% | 0% | 32.7% |
| Weights of the liar (uid 6) | 0% | 0% | 100% | 0% |

Check them yourself. It needs `pip install -e ".[chain]"` on Linux or WSL, and no wallet:

```sh
crucible subnet check http://8.231.93.211:8094/evidence/val1.json --netuid 814 --validator 4    # the honest one: 0 wrong
crucible subnet check http://8.231.93.211:8094/evidence/val1.json --netuid 814 --validator 6    # the liar's weights against the same evidence: a problem
```

The liar publishes no evidence of its own, so the second command holds its weights against what `val1` published. `http://8.231.93.211:8094/status.json` shows the
subnet's state in a browser, and `CRUCIBLE_LIVE_URL=http://8.231.93.211:8094 crucible serve` shows it as a page.

Limits: we run all six neurons ourselves, on one machine, and the liar holds about 5% of the stake that `val1`, `val2` and the liar have together. A new subnet pays no
miner for its first 5000 blocks when its owner's hotkey outweighs the validators, as it did here. Pay started after that:

| Pay, read from the chain on 30 December 2026 (block 8770039) | Finder | Ring | Copier | Burned | `val1` | `val2` | Liar |
|---|---|---|---|---|---|---|---|
| Miner incentive | 32.5% | 34.8% | 0% | 32.7% | | | |
| Validator dividends | | | | | 50.0% | 50.0% | 0% |

The chain still counted the liar as active then, so its 0 is its pay for lying and not for being absent.

### On a local chain, with a validator that lies

`tests/test_subnet_live.py` runs the whole subnet on a local development chain: miners commit and serve their specs, and validators
read them, judge them and set weights, all through the chain. The finder and the copier commit the same attack, the finder
first. Two validators with equal stake are honest; a third puts all its weight on the copier. One run each:

| Recorded in December 2026 | Classic Yuma | Yuma 3 | Classic Yuma, weights hidden | Classic Yuma, a bigger liar |
|---|---|---|---|---|
| The liar's share of validator stake | about 20% at the start | about 20% at the start | about 20% at the start, 15% at the end | 45% going into each measured epoch |
| Finder's share of miner pay | 48.3% | 48.3% | 48.3% | 48.3% |
| Sybil ring's share (another finding) | 51.7% | 51.7% | 51.7% | 51.7% |
| Copier's share | 0% | 0% | 0% | 0% |
| Lying validator's dividends | 0 | 0 | 0 | 0 |

The liar's share shrinks during a run, because the honest validators' dividends are added to their stake. For the last column those were sold
before each measured epoch and the share was read from the chain; the starting shares in the others were not read back. The figures are the same in every column because only the two honest validators, with equal stake, hold bonds in
anyone who is paid. "Weights hidden" is commit-reveal, for one epoch. `check` passes both honest validators and reports the third, whether it
publishes its false weights or the honest ones. A liar with more than half of the stake would decide the consensus; `check` can then show the
lie, but not stop it.

```sh
# a local chain that keeps old blocks, because validators read them
docker run -d --rm -p 127.0.0.1:9944:9944 -p 127.0.0.1:9945:9945 --entrypoint sh ghcr.io/raofoundation/subtensor-localnet:devnet \
  -c "sed -i 's/ --validator$/ --validator --state-pruning archive/' /scripts/localnet.sh && exec /scripts/localnet.sh True"
# on Linux or WSL
CRUCIBLE_CHAIN=ws://127.0.0.1:9944 CRUCIBLE_MINER_IP=<an address of this machine> python -m unittest tests.test_subnet_live
```

`CRUCIBLE_YUMA=3`, `CRUCIBLE_REVEAL=1` and `CRUCIBLE_LIAR=45` select the other columns. Run the hidden one right after starting the chain: in our
runs the local image stopped fetching the public randomness that opens hidden weights after about two and a half minutes.

### The mechanism, attacked

```sh
crucible subnet selfaudit    # 19 attacks on the reward rules, through the real validator
```

The reward rules are a scoring mechanism too, so they get the same treatment. Each row is a test in
`tests/test_subnet_selfaudit.py`, `tests/test_subnet_history.py` or `tests/test_subnet_node.py`; "whole loop" means a real validator loop, with
miners served over HTTP and a stand-in for the chain.

| Attack on the subnet itself | Result | Tested on |
|---|---|---|
| Commit another miner's hash, even in an earlier block | Not paid | `selfaudit` |
| Commit a known attack again, rename it, or change one number | Not paid | `selfaudit` |
| Send the same attack again until a block is kind to it | Same severity at every block | judge |
| Try group names or orders until one is lucky | Same result for all | judge |
| Add a colluder the attack does not need | Not paid | `selfaudit` |
| Commit a spoiled copy that needs a helper, before or after the finder | Not paid once the finder is judged | `selfaudit`, whole loop |
| Split one finding across five hotkeys, or sell it in two steps | Same pay as once | `selfaudit` |
| Sell one self-dealing hole once per partner kind | One finding | judge |
| Commit and never answer, to use up the validator's rounds | The honest finder is still paid | `selfaudit` |
| Recommit between two validators' rounds, to make them disagree | Both set the same weights | whole loop |
| Wait behind a finder until it commits something else | Not paid | `selfaudit` |
| Wait until the finder has made eight more commitments | Not paid | `selfaudit` |
| Bury a finding under 32 worthless commitments and sell it again once its pay has ended | Not paid | `selfaudit` |
| Wait until the finder loses its place on the subnet | Not paid by a validator that has the finder's spec, its own or a peer's | `selfaudit` |
| Copy a finding and hope for a validator that has just joined | Not paid while it catches up | `selfaudit` |
| Commit junk and serve a real attack in its place | Not paid | `selfaudit` |
| Read a spec before its commit settles, to commit it in the same block | Not served yet | miner server |
| Submit junk | Everything is burned | `selfaudit` |

Known limits:

- A target's ten seeds are public, so an attack can be tuned to them. In
  one minute of tuning a known attack on `guarded` gained 7 to 8%, which is why an improvement must be over 20%. Tuning cannot
  make a losing attack pass, because the five block seeds decide that too.
- An attack that profits on most seeds but not all may need several commits before a block lets it through.
- A validator that joined after a finder left the subnet, and has no peer's evidence, may pay a copy. `check` lists it.
- An attack that needs no help takes over everything below its severity from one that does, even when it is far weaker, and
  later attacks that need help no longer count on that key.
- A finding earns for about five days from its commit block. After that it pays nobody while it still counts.
- A hotkey's 33rd commitment within five days earns nothing, even when it is a real finding.
- Every commitment stays part of the history, so state and evidence grow with it. A validator reads each once, and a new one starts later on a subnet with
  a long history. `check` reads them all every time, so somebody who pays for thousands of commitments can make it slow.
- A finding of a hotkey that left is remembered as long as the chain still shows its commitment, and otherwise for five days.
- Many registered hotkeys can still delay a new finding, by one round for every eight of them. So can specs that take long to
  judge: five of about eight seconds each, from one hotkey, held a finder back until the third round.
- A finder that is offline when a validator first asks is not credited there until it answers, and a copy may be paid
  in the meantime.
- Two different holes in one target that pay the same attacker kind count as one finding.

Not covered: validators who copy weights or collude on this subnet, an owner who mines its own targets, and a miner
that serves its spec to some validators and a bad reply to others.

Miners and validators need the SDK (`pip install -e ".[chain]"`) on Linux or WSL2. Results reproduce in
simulation. On testnet two honest validators agree, both run by us. Agreement between many independent validators has not been tested.

## Licence

MIT
