import unittest

from sat_frontier.generate import generate
from sat_frontier.holdout_guard import check_overlap, prior_instance_hashes
from sat_frontier.policy_holdout import FIXED, ROOT


class HoldoutTests(unittest.TestCase):
    def test_holdout_instances_have_no_prior_overlap(self):
        # The frozen-constant preflight (CONFIG_SHA256/PREREG_SHA256, candidate
        # weights, train-freeze winner) is covered by tests/test_policy_holdout.py,
        # which exercises the commit-based preregistration mechanism. This test
        # keeps the real-evidence overlap guard against the stored CNFs.
        prior = set()
        for d in ['smoke-train', 'policy-train-v02', 'v02-integrated-development-001', 'sharpsat-legacy-disagreement']:
            prior.update(prior_instance_hashes(ROOT / 'evidence' / d))
        instances = [
            generate(family, FIXED['n'], FIXED['ratio'], seed).dimacs().encode()
            for family in FIXED['families']
            for seed in FIXED['seeds']
        ]
        self.assertEqual(len(instances), 120)
        seen = check_overlap(instances, prior)
        self.assertEqual(len(seen), 120)


if __name__ == '__main__':
    unittest.main()