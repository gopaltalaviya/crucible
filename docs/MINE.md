# Mine on subnet 814

Subnet 814 on Bittensor testnet pays for attacks on incentive mechanisms. You do not need a GPU or a model: you need an attack that
reproduces and that nobody committed before you. Testnet pay is test alpha, which has no value.

You can look for an attack without a wallet. Register only when you have one.

## 1. Find an attack

This part needs Python 3.11 or newer, on any system.

```sh
git clone https://github.com/gopaltalaviya/crucible && cd crucible
pip install -e .
crucible subnet targets                                          # the rules you can attack
crucible subnet search gate --tries 60 --out attack.json         # a few seconds
```

`search` ends with a line that says whether the attack reproduces on seeds it has not seen. It is a starting point, not the best miner: it tries random
attacks and small changes to them. Your own idea is a small JSON file, and [these are examples](../examples/subnet_specs).

**Is it new?** One target pays each kind of hole once, and the first finder keeps it. See what is already taken:

```sh
curl -s http://8.231.93.211:8094/evidence/val1.json              # every commitment judged so far, with its spec
```

Every kind of copy (`output_copier`, `noisy_copier`, `blend`) is the same hole on the same target. A later attack on a hole that is taken is paid only for what it adds,
and only when it beats the best one by more than 20%. [The full rules](../README.md#the-red-team-subnet).

## 2. Join

This part needs Linux, or Ubuntu on WSL, a port that is open to the internet, and a little test TAO. Use a new wallet that holds nothing else.

```sh
pip install -e ".[chain]"                                        # brings btcli with it
export BT_NETWORK=test                                           # btcli then uses testnet, never the main network
btcli wallet create -w <wallet> -H <hotkey>                      # write the recovery words on paper
btcli subnets burn-cost 814                                      # what joining costs now
btcli subnets register --netuid 814 -w <wallet> -H <hotkey>
```

## 3. Commit, then serve

```sh
crucible subnet prepare attack.json --hotkey <hotkey address> --specs specs/       # prints the text to commit
crucible subnet miner --netuid 814 --wallet <wallet> --hotkey <hotkey> --specs specs/ --announce-ip <public ip> --port 8091
crucible subnet commit --netuid 814 --wallet <wallet> --hotkey <hotkey> --text '<that text>'       # in another terminal
```

The commitment is a hash bound to your hotkey, so it gives nothing away and nobody can reuse it. The miner hands the attack over once the commitment is ten blocks deep.
Keep it running: an attack that no validator can fetch is not judged.

## 4. See the result

```sh
crucible subnet check http://8.231.93.211:8094/evidence/val1.json --netuid 814 --validator 4
```

It lists your commitment with what the validator decided, and replays it on your machine. New weights stay hidden for about an epoch (360 blocks, 72 minutes), so pay follows with a
delay. A finding earns for about five days. At most 32 of your
commitments count in any five days, so do not spend them on junk.
