# -*- coding: utf-8 -*-
"""Deterministic unit tests for lean_proto symbolic verifier (zero network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verifier import find_lean_exe, verify_case  # noqa: E402


class TestLeanProtoVerifier(unittest.TestCase):
    def test_b71_holds_when_all_three_premises_true(self):
        out = verify_case("B71", {
            "recursiveSelfSampling": True,
            "externalSourceCut": True,
            "unfilteredFeedback": True,
        })
        self.assertEqual(out["status"], "HOLDS")
        self.assertIn("B71_Holds", out["lean_snippet"])

    def test_b71_refuted_on_q5_negative_control(self):
        out = verify_case("B71", {
            "recursiveSelfSampling": True,
            "externalSourceCut": False,
            "unfilteredFeedback": False,
        })
        self.assertEqual(out["status"], "REFUTED")
        broken_ids = [b["premise"] for b in out["broken_premises"]]
        self.assertIn("externalSourceCut", broken_ids)
        self.assertIn("unfilteredFeedback", broken_ids)
        self.assertIn("¬ AbstractMap.B71_Holds", out["lean_snippet"])

    def test_b71_conditional_when_premise_unknown(self):
        out = verify_case("B71", {
            "recursiveSelfSampling": True,
            "externalSourceCut": "unknown",
            "unfilteredFeedback": True,
        })
        self.assertEqual(out["status"], "CONDITIONAL")
        self.assertEqual(out["missing_premises"][0]["premise"], "externalSourceCut")

    def test_b75_q1_base_rate_holds_and_refutes(self):
        out = verify_case("B75", {
            "total": 100000,
            "actual_pos": 100,
            "sensitivity": 1.0,
            "fpr": 0.01,
        })
        self.assertEqual(out["status"], "HOLDS")
        self.assertAlmostEqual(out["metrics"]["ppv"], 100 / 1099, places=5)
        self.assertIn("⟨100, 999⟩", out["lean_snippet"])

        ref = verify_case("B75", {
            "total": 1000,
            "actual_pos": 200,
            "sensitivity": 1.0,
            "fpr": 0.01,
        })
        self.assertEqual(ref["status"], "REFUTED")
        self.assertIn("b75_refuted_of_tp_ge_fp", ref["lean_snippet"])

    def test_b76_q2_simpson_holds_even_if_ab_swapped(self):
        out = verify_case("B76", {
            "a1": 640, "na1": 800, "a2": 196, "na2": 200,
            "b1": 70, "nb1": 100, "b2": 855, "nb2": 900,
        })
        self.assertEqual(out["status"], "HOLDS")
        self.assertIn("B76_SimpsonReversal", out["lean_snippet"])

        swapped = verify_case("B76", {
            "a1": 70, "na1": 100, "a2": 855, "na2": 900,
            "b1": 640, "nb1": 800, "b2": 196, "nb2": 200,
        })
        self.assertEqual(swapped["status"], "HOLDS")

    def test_b78_q3_ergodicity_and_nondecay_refutation(self):
        out = verify_case("B78", {"win_mult": 1.5, "lose_mult": 0.6, "win_prob": 0.5})
        self.assertEqual(out["status"], "HOLDS")
        self.assertAlmostEqual(out["metrics"]["ensemble_mult"], 1.05, places=5)
        self.assertLess(out["metrics"]["time_geom_mult"], 1.0)
        self.assertIn("B78_DiscreteErgodicityBreaking", out["lean_snippet"])

        # X1 asymmetric 65% / 35%
        x1 = verify_case("B78", {"outcomes": [{"prob": 0.65, "mult": 1.41}, {"prob": 0.35, "mult": 0.52}]})
        self.assertEqual(x1["status"], "HOLDS")
        self.assertIn("⟨13, 141⟩, ⟨7, 52⟩", x1["lean_snippet"])

        # X6 three-outcome distribution with 5% ruin tail
        x6 = verify_case("B78", {"outcomes": [{"prob": 0.5, "mult": 1.8}, {"prob": 0.45, "mult": 0.8}, {"prob": 0.05, "mult": 0}]})
        self.assertEqual(x6["status"], "HOLDS")
        self.assertAlmostEqual(x6["metrics"]["ensemble_mult"], 1.26, places=5)
        self.assertIn("⟨10, 9⟩, ⟨9, 4⟩, ⟨1, 0⟩", x6["lean_snippet"])

        # Probability conservation guard: dropped branch MUST return CONDITIONAL, never fake REFUTED
        bad = verify_case("B78", {"outcomes": [{"prob": 0.5, "mult": 1.8}, {"prob": 0.05, "mult": 0}]})
        self.assertEqual(bad["status"], "CONDITIONAL")
        self.assertIn("probability_conservation", bad["missing_premises"])

        safe = verify_case("B78", {"win_mult": 1.5, "lose_mult": 0.8, "win_prob": 0.5})
        self.assertEqual(safe["status"], "REFUTED")
        self.assertIn("b78d_refuted_of_time_nondecay", safe["lean_snippet"])

    def test_real_lean4_kernel_on_all_generated_snippets(self):
        if not find_lean_exe():
            self.skipTest("lean binary not installed")
        cases = [
            ("B71_hold", "B71", {"recursiveSelfSampling": True, "externalSourceCut": True, "unfilteredFeedback": True}),
            ("B71_ref_unk", "B71", {"recursiveSelfSampling": "unknown", "externalSourceCut": False, "unfilteredFeedback": False}),
            ("B75_hold", "B75", {"total": 100000, "actual_pos": 100, "sensitivity": 1.0, "fpr": 0.01}),
            ("B75_ref", "B75", {"total": 1000, "actual_pos": 200, "sensitivity": 1.0, "fpr": 0.01}),
            ("B76_hold", "B76", {"a1": 640, "na1": 800, "a2": 196, "na2": 200, "b1": 70, "nb1": 100, "b2": 855, "nb2": 900}),
            ("B78_q3", "B78", {"win_mult": 1.5, "lose_mult": 0.6, "win_prob": 0.5}),
            ("B78_x1_asym", "B78", {"outcomes": [{"prob": 0.65, "mult": 1.41}, {"prob": 0.35, "mult": 0.52}]}),
            ("B78_x6_3out", "B78", {"outcomes": [{"prob": 0.5, "mult": 1.8}, {"prob": 0.45, "mult": 0.8}, {"prob": 0.05, "mult": 0}]}),
            ("B78_ref", "B78", {"win_mult": 1.5, "lose_mult": 0.8, "win_prob": 0.5}),
        ]
        for label, aid, slots in cases:
            out = verify_case(aid, slots, run_lean=True)
            lk = out.get("lean_kernel") or {}
            self.assertTrue(lk.get("verified"), f"{label} failed Lean 4 kernel: {lk.get('output')}")


if __name__ == "__main__":
    unittest.main()
