# Run the subnet on testnet

One subnet with three miners and three validators, one of which lies. The commands need Linux, or Ubuntu on WSL, and about 10 test TAO. Prices move, and
`btcli` shows each one before it spends anything. This guide has not been run from start to end on testnet yet; [the same
subnet on a local chain](../README.md#on-a-local-chain-with-a-validator-that-lies) has.

**Keys.** Make new wallets for this and use them for nothing else. `wallet create` prints recovery words: write them on paper, never in a file or a
chat. The machines that run miners and validators need the hotkeys only, so keep the coldkey somewhere else.

## 1. Install

```sh
git clone https://github.com/gopaltalaviya/crucible && cd crucible
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[chain]"    # brings btcli with it
export BT_NETWORK=test        # btcli then uses testnet, never the main network
crucible subnet selfaudit     # needs no chain: the reward rules hold on this machine
```

## 2. Wallet

```sh
btcli wallet create -w crucible -H owner
for h in finder copier ring val1 val2 val3; do btcli wallet new-hotkey -w crucible -H $h; done
btcli wallet list
```

Send test TAO to the coldkey address it shows.

## 3. Subnet

```sh
btcli subnets create-cost
btcli subnets create -w crucible -H owner          # prints the netuid
export N=<netuid>
btcli sudo check-start --netuid $N
btcli sudo start --netuid $N -w crucible -H owner
for h in finder copier ring val1 val2 val3; do btcli subnets register --netuid $N -w crucible -H $h; done
btcli stake add --netuid $N --hotkey <val1 address> --amount-tao 2 -w crucible
btcli stake add --netuid $N --hotkey <val2 address> --amount-tao 2 -w crucible
btcli stake add --netuid $N --hotkey <val3 address> --amount-tao 1 -w crucible     # the one that lies
btcli subnets metagraph $N                         # the uid of each hotkey
```

A subnet takes few registrations at a time. When one is refused, wait 20 minutes and repeat it. The burn uid below is the owner's, normally 0.

## 4. Miners

Each miner needs a port that is open to the internet, because validators fetch specs from it.

```sh
crucible subnet prepare examples/subnet_specs/copier.json --hotkey <finder address> --specs ~/specs/finder     # prints the text to commit
crucible subnet miner --netuid $N --wallet crucible --hotkey finder --specs ~/specs/finder --announce-ip <public ip> --port 8091
crucible subnet commit --netuid $N --wallet crucible --hotkey finder --text '<that text>'                       # in another terminal
```

Then the same for `copier`, with `copier.json` and port 8092, once the finder's commitment is in a block, and for `ring` with `sybil-ring.json` and port 8093.

## 5. Validators

```sh
crucible subnet validator --netuid $N --wallet crucible --hotkey val1 --state ~/val1.json --burn-uid 0
crucible subnet validator --netuid $N --wallet crucible --hotkey val2 --state ~/val2.json --burn-uid 0
btcli weights set --netuid $N --uids <copier uid> --weights 1 -w crucible -H val3        # the lie: repeat it once a day
```

To keep one running after a restart, make it a service, `/etc/systemd/system/crucible-val1.service`:

```ini
[Unit]
Description=Crucible validator
After=network-online.target
Wants=network-online.target

[Service]
User=crucible
WorkingDirectory=/opt/crucible
ExecStart=/opt/crucible/.venv/bin/crucible subnet validator --netuid <netuid> --wallet crucible --hotkey val1 --state /var/lib/crucible/val1.json --burn-uid 0
StateDirectory=crucible
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

Use a user of its own, not root: [the validator runs the targets' code](../README.md#running-a-targets-code). A miner's service differs only in
`ExecStart`. Then `systemctl enable --now crucible-val1` and `journalctl -fu crucible-val1`.

## 6. What to expect

- The finder and the ring are paid. The copier gets nothing from the two honest validators, and the liar's dividends fall.
- `not sent: the chain takes new weights later` is normal: a validator may set weights once in so many blocks.
- `catching up on older commitments` is normal at the start: a new validator sets no weights until it has tried every commitment.
- `<state> could not be read` after a crash is safe: the validator puts the file aside and judges everything again from the chain.

## 7. Check a validator

```sh
crucible subnet check ~/val1.evidence.json --netuid $N --validator <val1 uid>
```

It needs no wallet, so anyone with the evidence file can run it. A subnet that hides new weights for a while gives `unproven` on the chain comparison at first.
[What each result means](../README.md#check-a-validator).
