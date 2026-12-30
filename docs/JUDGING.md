# A guide for judges

Crucible is a subnet that pays miners to find attacks on incentive mechanisms. Each part below gives the claim, how to check it, and its limit.
No wallet, chain or key is needed unless a line says so.

**Start with the [web app](https://crucible-115456848943.asia-south1.run.app).** It has the judge, the tools for subnet owners and the live subnet, with nothing to install.

**The subnet is live on Bittensor testnet: NetUID 814.** Its state is at `http://8.231.93.211:8094/status.json`. To replay a validator's evidence against the
chain (Linux or WSL, after `pip install -e ".[chain]"`, still no wallet):

```sh
crucible subnet check http://8.231.93.211:8094/evidence/val1.json --netuid 814 --validator 4    # honest: 0 wrong
crucible subnet check http://8.231.93.211:8094/evidence/val1.json --netuid 814 --validator 6    # a validator that lies: a problem
```

The rest runs on any system:

```sh
git clone https://github.com/gopaltalaviya/crucible && cd crucible && pip install -e .
crucible subnet selfaudit                                   # 19 attacks on our own reward rules
crucible audit examples/weak_subnet/scoring.py:score        # every built-in attack on one scoring function
crucible serve                                              # then open "Judge an attack" or "For subnet owners"
```

## Incentive design

| Claim | Check it | Limit |
|---|---|---|
| Only attacks that reproduce are paid | "Judge an attack": the copier is a finding on `weak` and contained on `hardened` | Reproduced in a simulation of the consensus, not on a live subnet |
| Copying a finding pays nothing, also after the finder commits other attacks or leaves | `crucible subnet selfaudit` | A finder that is offline when first asked is not credited until it answers |
| A finding is sold once: no number of later commitments makes it payable again | `crucible subnet selfaudit` | A new validator reads every commitment back to the first, so a long history takes it longer to start |
| Splitting a finding over hotkeys or steps pays the same as once | `crucible subnet selfaudit` | Two holes that pay the same attacker kind on one target count as one |
| Luck does not pay | Ten fixed seeds set the severity and five from a later block must agree: `crucible/subnet/verify.py` | The ten are public, so tuning gains a little; an improvement must be over 20% |
| Nothing found, nothing paid | `crucible subnet selfaudit`: junk burns everything | |

The rules in full, and every known limit: [README, "The red-team subnet"](../README.md#the-red-team-subnet).
To mine on subnet 814: [MINE.md](MINE.md). To run a subnet of your own: [TESTNET.md](TESTNET.md).

## Technical execution

| Claim | Check it | Limit |
|---|---|---|
| It runs on public testnet: the finder is paid, the copier and the lying validator get nothing, and two honest validators set the same weights | [Subnet 814](../README.md#on-testnet-subnet-814) and the two commands above | We run all six neurons ourselves |
| The whole subnet runs on a chain: commit, serve, judge, set weights | [Recorded results](../README.md#on-a-local-chain-with-a-validator-that-lies); the command below them repeats the run (needs Docker and Linux or WSL) | A local development chain |
| A lying validator with 45% of the stake earns nothing and is caught | Same results | A majority would decide the consensus |
| Anyone can replay a validator's work | `crucible subnet check` | What only the validator saw is reported as unproven, never as ok |
| The consensus model matches the chain | [On a real chain](../README.md#on-a-real-chain): within 0.01% on the weak example | Measured on a local chain |
| The numbers in the README are real | `python -m unittest tests.test_readme` recomputes the command output it quotes | Chain results are recorded |

## Use and market fit

- Any team can test its own scoring function in one command, before it registers a subnet: [the audit](../README.md#audit-a-scoring-function-in-one-command).
- One number for a rule, the validator stake it takes to break it, and a before-and-after check of a fix:
  [price to break](../README.md#price-to-break) and [did the fix work](../README.md#did-the-fix-work).
- The same check runs on every change as a [GitHub Action](../README.md#in-ci).
- Limit: the default targets are eight teaching examples. `crucible subnet report` says whether another rule can be one. Outside targets are read by a person first, because every validator runs them. They
  run in a [process with limits](../README.md#running-a-targets-code), which is not a sandbox.

## Fit with Bittensor

- Finding a hole is open-ended search and checking one is a replay: hard to find, easy to verify.
- Attacks can use miners and validators together, stake and bonds, under classic Yuma and Yuma 3. `examples/subnet_specs/ranked-colluder.json` is one:
  junk alone is contained on `ranked`, and with a colluding validator it is paid.

## Scale

- Searching is done by miners, off chain. A validator replays one spec per commitment, at most four groups, on fifteen seeds.
- At most 32 commitments per hotkey count in any five days, hotkeys take turns, eight per round, and each turn has a deadline and a size cap, so the work per round is bounded.
  The history itself grows: `check` reads every commitment each time.
- Limit: on testnet two honest validators agree, both ours. Agreement among many independent ones has not been tested.
