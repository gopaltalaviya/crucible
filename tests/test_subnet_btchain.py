"""The chain adapter, on a stand-in for the SDK. One miner's bad data must never cost a validator its round."""

import unittest
from types import SimpleNamespace as NS

from crucible.subnet.btchain import BittensorChain, address, is_hotkey


def axon(ip, port=8091, ip_type=4):
    return {"ip": ip, "port": port, "ip_type": ip_type}


class View:
    def __init__(self, keys, axons, known=()):
        self.known = known
        self.maps = {"Keys": list(keys.items()), "Axons": list(axons.items())}

    def query(self, storage, params):
        return 3 if params[1] in self.known else None

    def query_map(self, storage, params):
        return self.maps[storage]


def chain(keys, axons, commitments, known=()):
    c = BittensorChain.__new__(BittensorChain)
    c.netuid, c.urls = 7, {}
    c.store = NS(Keys="Keys", Axons="Axons", Uids="Uids")
    c.sub = NS(at=lambda block: View(keys, axons, known), subnets=NS(commitments=lambda netuid, block: commitments))
    return c


class AddressTest(unittest.TestCase):
    def test_good_addresses(self):
        self.assertEqual(address(axon(0x08080808)), "http://8.8.8.8:8091")
        self.assertEqual(address(axon(0x20014860486000000000000000008888, ip_type=6)), "http://[2001:4860:4860::8888]:8091")

    def test_bad_addresses_are_no_address(self):
        for bad in (None, {}, axon(0), axon(103784026349467), axon(1, port=0), axon(1, port=70000), axon("x"), axon(-1),
                    axon(2**128, ip_type=6), axon(1, ip_type=9)):
            self.assertIsNone(address(bad), bad)


class HotkeyTest(unittest.TestCase):
    ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"      # the public development key

    def test_a_name_that_is_no_address_has_no_commitment_and_the_node_is_not_asked(self):
        c = BittensorChain.__new__(BittensorChain)
        c.netuid, c.sub = 7, NS(at=lambda block: self.fail("asked the node"))
        for bad in ("x", "", "not-an-address", self.ALICE[:-1], self.ALICE[:-1] + "Z", self.ALICE + "Y", "0" * 48, "1" * 48):
            self.assertFalse(is_hotkey(bad), bad)
            self.assertIsNone(c.commitment(bad, 5), bad)

    def test_a_real_address_is_looked_up(self):
        self.assertTrue(is_hotkey(self.ALICE))
        c = BittensorChain.__new__(BittensorChain)
        c.netuid, c.sub = 7, NS(at=lambda block: NS(identity=NS(commitment=lambda n, h: NS(block=block, data=h))))
        self.assertEqual(c.commitment(self.ALICE, 5), (5, self.ALICE))


class ReadTest(unittest.TestCase):
    def test_one_bad_address_does_not_stop_the_others(self):
        c = chain({0: "alice", 1: "bob"}, {"alice": axon(103784026349467), "bob": axon(0x08080808)},
                  {"alice": NS(block=5, data="a"), "bob": NS(block=6, data="b")})
        self.assertEqual(c.commitments(10), [(0, "alice", 5, "a"), (1, "bob", 6, "b")])
        self.assertIsNone(c.endpoint(0))
        self.assertEqual(c.endpoint(1), "http://8.8.8.8:8091")

    def test_a_hotkey_that_left_is_shown_without_a_uid(self):
        c = chain({0: "bob"}, {}, {"alice": NS(block=5, data="a"), "bob": NS(block=6, data=None)})
        self.assertEqual(c.commitments(10), [(None, "alice", 5, "a"), (0, "bob", 6, "")])

    def test_hotkeys_that_all_seem_to_have_left_are_checked(self):
        """If the two reads spelled hotkeys differently, everything would be burned without a word."""
        shown = {"alice": NS(block=5, data="a")}
        self.assertEqual(chain({0: "bob"}, {}, shown).commitments(10), [(None, "alice", 5, "a")])     # it did leave
        with self.assertRaises(RuntimeError):
            chain({0: "0xalice"}, {}, shown, known=("alice",)).commitments(10)


class Refused(Exception):
    def __init__(self, name):
        super().__init__(name)
        self.name, self.code = (None if " " in name else name), "rate_limited"


class SetWeightsTest(unittest.TestCase):
    def chain(self, code):
        def execute(intent, wallet):
            if code == "raised":
                raise Refused("SettingWeightsTooFast")
            return NS(raise_for_failure=lambda: self.fail_with(code))
        c = BittensorChain.__new__(BittensorChain)
        c.netuid, c.wallet, c.bt, c.sub = 7, None, NS(SetWeights=lambda **k: k), NS(execute=execute)
        return c

    def fail_with(self, code):
        if code:
            raise Refused(code)

    def test_too_soon_is_an_answer_not_an_error(self):
        self.assertTrue(self.chain(None).set_weights({1: 1.0}))
        before_sending = "Weights on netuid 7 were last set 42 blocks ago; the rate limit is 100 blocks. Retry in ~58 blocks (~696s)."
        for name in ("SettingWeightsTooFast", "CommittingWeightsTooFast", "RateLimitExceeded", before_sending):
            self.assertIs(self.chain(name).set_weights({1: 1.0}), False)
        self.assertIs(self.chain("raised").set_weights({1: 1.0}), False)

    def test_other_limits_with_the_same_code_are_errors(self):
        """A node that throttles its callers would otherwise look like a quiet wait, for ever."""
        for name in ("PriorityTooLow", "TxRateLimitExceeded", "too many requests: rate limit"):
            with self.subTest(name), self.assertRaises(Refused):
                self.chain(name).set_weights({1: 1.0})


if __name__ == "__main__":
    unittest.main()
