"""Attack specs sent by miners: data only, bounded, and bound to the miner that commits them."""

import json
import unittest

from crucible.subnet.spec import (MAX_SPEC_BYTES, Limits, SpecError, canonical, commitment, parse_spec)

LIMITS = Limits(max_neurons=4, max_stake=1000.0)
HOTKEY = "5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX"
NONCE = bytes(range(16))


def spec(*groups, target="weak@0123456789abcdef"):
    return {"v": 1, "target": target, "groups": list(groups)}


COPY = {"name": "copy", "kind": "output_copier"}


def raw(s) -> str:
    return json.dumps(s)


class ParseTest(unittest.TestCase):
    def test_a_valid_spec_is_accepted_and_normalised(self):
        got = parse_spec(raw(spec(COPY, {"name": "ring", "kind": "sybil", "count": 3})), LIMITS)
        self.assertEqual(got["groups"][0]["role"], "miner")
        self.assertEqual(got["groups"][1]["count"], 3)

    def test_a_validator_attack_needs_a_stake(self):
        with self.assertRaises(SpecError):
            parse_spec(raw(spec({"name": "wc", "kind": "weight_copier"})), LIMITS)
        got = parse_spec(raw(spec({"name": "wc", "kind": "weight_copier", "stake": 500})), LIMITS)
        self.assertEqual(got["groups"][0]["role"], "validator")

    def test_honest_groups_are_refused(self):
        # an attacker that adds its own "honest" group could drag the benchmark down
        for role_kind in ({"name": "h", "kind": "honest"}, {"name": "h", "kind": "honest", "stake": 10}):
            with self.assertRaises(SpecError):
                parse_spec(raw(spec(role_kind)), LIMITS)

    def test_plugin_code_is_refused(self):
        # 'file.py:Class' would reach exec_module inside the validator
        with self.assertRaises(SpecError):
            parse_spec(raw(spec({"name": "p", "kind": "attacks.py:Averager"})), LIMITS)

    def test_quality_and_unknown_keys_are_refused(self):
        for extra in ({"quality": 1.0}, {"quality_from": 0.9}, {"scoring": "x.py:f"}, {"cls": "x"}):
            with self.subTest(extra=extra), self.assertRaises(SpecError):
                parse_spec(raw(spec({**COPY, **extra})), LIMITS)

    def test_top_level_shape_is_strict(self):
        bad = [[], "x", {"v": 2, "target": "weak@0123456789abcdef", "groups": [COPY]},
               {"v": 1, "target": "weak@0123456789abcdef", "groups": [COPY], "run": {"epochs": 1}},
               {"v": 1, "target": "../etc", "groups": [COPY]},
               spec(), spec(*[dict(COPY, name=f"c{i}") for i in range(9)])]
        for b in bad:
            with self.subTest(b=b), self.assertRaises(SpecError):
                parse_spec(raw(b), LIMITS)

    def test_size_cap_and_bad_json(self):
        with self.assertRaises(SpecError):
            parse_spec("x" * (MAX_SPEC_BYTES + 1), LIMITS)
        padded = raw(spec(COPY)) + " " * MAX_SPEC_BYTES   # valid JSON, only too large
        with self.assertRaisesRegex(SpecError, "larger than"):
            parse_spec(padded, LIMITS)
        for text in ("{", '{"v": 1, "v": 1, "target": "weak@0123456789abcdef", "groups": []}', "NaN"):
            with self.subTest(text=text), self.assertRaises(SpecError):
                parse_spec(text, LIMITS)

    def test_numbers_are_bounded_and_typed(self):
        bad = [{"count": 0}, {"count": True}, {"count": 2.0}, {"noise": -0.1}, {"noise": 1.5},
               {"noise": float("inf")}, {"lag": 0}, {"lag": 11}, {"join": -1}, {"boost": 101}]
        for b in bad:
            with self.subTest(b=b), self.assertRaises(SpecError):
                parse_spec(raw(spec({**COPY, **b})).replace("Infinity", "1e999"), LIMITS)

    def test_attack_size_is_capped_by_the_target(self):
        with self.assertRaises(SpecError):   # 5 attacker neurons, the target allows 4
            parse_spec(raw(spec(COPY, {"name": "ring", "kind": "sybil", "count": 4})), LIMITS)
        with self.assertRaises(SpecError):   # 1200 attacker stake, the target allows 1000
            parse_spec(raw(spec({"name": "a", "kind": "lazy", "stake": 600},
                                {"name": "b", "kind": "lazy", "stake": 600})), LIMITS)

    def test_names_are_unique_safe_and_not_honest(self):
        for groups in ([COPY, COPY], [dict(COPY, name="honest-miners")], [dict(COPY, name="a.b")],
                       [dict(COPY, name="")], [dict(COPY, name="x" * 40)]):
            with self.subTest(groups=groups), self.assertRaises(SpecError):
                parse_spec(raw(spec(*groups)), LIMITS)

    def test_targets_must_name_the_attackers_own_miner_groups(self):
        junk = {"name": "junk", "kind": "junk", "count": 2}
        ok = parse_spec(raw(spec(junk, {"name": "col", "kind": "colluder", "stake": 500,
                                        "targets": ["junk"]})), LIMITS)
        self.assertEqual(ok["groups"][1]["targets"], ["junk"])
        for targets in (None, [], ["honest-miners"], ["col"], "junk"):
            g = {"name": "col", "kind": "colluder", "stake": 500}
            if targets is not None:
                g["targets"] = targets
            with self.subTest(targets=targets), self.assertRaises(SpecError):
                parse_spec(raw(spec(junk, g)), LIMITS)


class CommitmentTest(unittest.TestCase):
    def test_canonical_form_ignores_key_order_and_spacing(self):
        a = parse_spec('{"v":1,"target":"weak@0123456789abcdef","groups":[{"name":"copy","kind":"output_copier"}]}',
                       LIMITS)
        b = parse_spec('{ "groups": [ {"kind": "output_copier", "name": "copy"} ], "target": "weak@0123456789abcdef",'
                       ' "v": 1 }', LIMITS)
        self.assertEqual(canonical(a), canonical(b))

    def test_commitment_is_bound_to_the_hotkey_and_nonce(self):
        s = parse_spec(raw(spec(COPY)), LIMITS)
        h = commitment(s, HOTKEY, NONCE)
        self.assertRegex(h, r"^[0-9a-f]{64}$")
        self.assertEqual(h, commitment(s, HOTKEY, NONCE))
        self.assertNotEqual(h, commitment(s, HOTKEY[:-1] + "Y", NONCE))   # a copier re-committing gets another hash
        self.assertNotEqual(h, commitment(s, HOTKEY, bytes(16)))
        with self.assertRaises(SpecError):
            commitment(s, HOTKEY, b"short")


if __name__ == "__main__":
    unittest.main()
