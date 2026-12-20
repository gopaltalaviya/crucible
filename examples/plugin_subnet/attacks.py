"""An attack plug-in: a miner that submits the average of everything submitted before it.

Name it in a scenario as  kind = "attacks.py:Averager". A plug-in subclasses crucible.agents.Miner
(output) or Validator (weights); Crucible takes the role from the base class and judges it like the
built-in attacks. Optional class settings:
  profit_share    the share of the honest median (miners) or of honest dividends per unit stake
                  (validators) at which the attack counts as profiting. Default: judged like a copier.
  extra_settings  names of extra group settings the plug-in reads from self.params.
"""

import numpy as np

from crucible.agents import Miner


class Averager(Miner):
    """Does no work: waits for the others, then submits the mean of their outputs.

    Averaging cancels much of each miner's own error, so the mean is usually more accurate than
    any single honest answer, and it is never a near-copy of any one of them."""

    phase = 1   # submit after the miners that do original work
    extra_settings = ("min_sources",)

    def output(self, ctx):
        others = np.flatnonzero(ctx.submitted)
        if others.size < int(self.params.get("min_sources", 2)):
            return np.zeros_like(ctx.truth)
        return ctx.outputs[others].mean(axis=0)
