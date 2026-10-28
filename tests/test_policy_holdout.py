import json
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from sat_frontier import policy_holdout as holdout
from sat_frontier.holdout_guard import digest, reserve_once


def slow_executor(formula, policy, cfg):
    time.sleep(0.15)
    return {'status': 'unknown', 'count': None, 'reason': 'fixture_limit', 'wall_seconds': 0.15}


def interrupted_fixture(out):
    cfg = dict(holdout.FIXED, families=['random'], seeds=[41], repeats=5)
    reserve_once(out, 'a' * 64)
    holdout.run_reserved(out, cfg, {'weights': {}}, set(), 'fixture', 'a' * 64, slow_executor)


class IntegratedHoldoutTests(unittest.TestCase):
    def _repo(self, root):
        for name in holdout.source_paths(holdout.ROOT):
            dst = root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(holdout.ROOT / name, dst)
        prior = root / 'evidence' / 'old.cnf'
        prior.parent.mkdir()
        prior.write_bytes(b'p cnf 1 1\n1 0\n')
        winner = {'fixture': True}
        hashes = {digest(prior.read_bytes())}
        reg = {'config': holdout.FIXED, 'winner': winner, 'expected_runs': 1200,
               'source_sha256': {p: digest((root / p).read_bytes()) for p in holdout.source_paths(root)},
               'prior_unique_cnf_count': len(hashes),
               'prior_unique_cnf_hashes_sha256': digest(('\n'.join(sorted(hashes)) + '\n').encode())}
        (root / holdout.PREREG).write_text(json.dumps(reg))
        for cmd in (['git', 'init', '-q'], ['git', 'add', '.'],
                    ['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'freeze']):
            subprocess.run(cmd, cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, check=True, stdout=subprocess.PIPE).stdout.decode().strip()
        return commit, winner

    def test_committed_prereg_config_source_and_prior_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commit, winner = self._repo(root)
            with patch.object(holdout, 'verify_train_freeze', return_value=winner):
                self.assertEqual(holdout.preflight(root, commit)[1], winner)
                for relative in (holdout.PREREG, holdout.CONFIG, 'sat_frontier/holdout_analysis.py', 'evidence/old.cnf'):
                    path = root / relative
                    original = path.read_bytes()
                    path.write_bytes(original + b' ')
                    with self.subTest(path=relative), self.assertRaises(ValueError):
                        holdout.preflight(root, commit)
                    path.write_bytes(original)
                with self.assertRaises(ValueError):
                    holdout.preflight(root, '0' * 40)
                self.assertFalse((root / 'evidence/policy-holdout-v02-consumed').exists())

    def test_actual_sigkill_mid_campaign_preserves_reservation_and_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'consumed'
            ctx = mp.get_context('spawn')
            proc = ctx.Process(target=interrupted_fixture, args=(out,))
            proc.start()
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    log = out / 'runs.jsonl'
                    if log.exists() and log.stat().st_size:
                        break
                    if not proc.is_alive():
                        self.fail('fixture exited before first row')
                    time.sleep(0.01)
                else:
                    self.fail('no durable first result')
                self.assertIsNotNone(proc.pid)
                if proc.pid is None:
                    self.fail('child process has no PID')
                os.kill(proc.pid, signal.SIGKILL)
                proc.join(10)
                self.assertEqual(proc.exitcode, -signal.SIGKILL)
                self.assertTrue(json.loads(log.read_text().splitlines()[0])['status'] == 'unknown')
                self.assertFalse((out / 'complete.json').exists())
                with self.assertRaises(FileExistsError):
                    reserve_once(out, 'a' * 64)
            finally:
                if proc.is_alive():
                    proc.kill()
                    proc.join()

    def test_integrated_overlap_and_duplicate_consume_and_stop_before_runs(self):
        from sat_frontier.generate import generate
        cfg = dict(holdout.FIXED, families=['random'], seeds=[41], repeats=1)
        data = generate('random', 12, 4, 41).dimacs().encode()
        for seeds, prior, error in [([41], {digest(data)}, 'overlaps'), ([41, 41], set(), 'duplicate')]:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / 'consumed'
                reserve_once(out, 'a' * 64)
                with self.assertRaisesRegex(ValueError, error):
                    holdout.run_reserved(out, dict(cfg, seeds=seeds), {'weights': {}}, prior, 'fixture', 'a' * 64, slow_executor)
                self.assertFalse((out / 'runs.jsonl').exists())
                with self.assertRaises(FileExistsError):
                    reserve_once(out, 'a' * 64)

    def test_real_spawned_workers_and_truth_table_in_fixture(self):
        from sat_frontier.core import oracle, parse_dimacs
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'consumed'
            reserve_once(out, 'a' * 64)
            cfg = dict(holdout.FIXED, families=['random'], seeds=[41, 42], n=5, repeats=2, bootstrap_samples=20)
            winner = {'weights': {'component_size': 1, 'occurrence': 1, 'polarity': 1, 'short_clause': 1}}
            result = holdout.run_reserved(out, cfg, winner, set(), 'fixture', 'a' * 64)
            self.assertEqual((result['runs'], result['instances']), (8, 2))
            rows = [json.loads(line) for line in (out / 'runs.jsonl').read_text().splitlines()]
            for row in rows:
                f = parse_dimacs((out / 'instances' / (row['instance_sha256'] + '.cnf')).read_text())
                self.assertEqual(row['oracle_count'], oracle(f))
                if row['status'] == 'exact':
                    self.assertEqual(row['count'], oracle(f))
                else:
                    self.assertEqual((row['status'], row['count']), ('unknown', None))
            self.assertEqual(len(rows), 8)
            self.assertTrue((out / 'summary.json').exists())

    def test_verifier_recomputes_and_rejects_rehashed_wrong_count(self):
        from verify_policy_holdout import _verify
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._repo(root)
            cfg = dict(holdout.FIXED, families=['random'], seeds=[41, 42], n=5, repeats=2, bootstrap_samples=20)
            (root / holdout.CONFIG).write_text(json.dumps(cfg))
            reg_path = root / holdout.PREREG
            reg = json.loads(reg_path.read_text())
            reg['config'] = cfg
            reg['expected_runs'] = 8
            reg['source_sha256'][holdout.CONFIG] = digest((root / holdout.CONFIG).read_bytes())
            reg_path.write_text(json.dumps(reg))
            subprocess.run(['git', 'add', '.'], cwd=root, check=True)
            subprocess.run(['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture freeze'], cwd=root, check=True)
            commit = holdout.git_bytes(root, 'rev-parse', 'HEAD').decode().strip()
            claim_hash = digest(reg_path.read_bytes())
            out = root / 'evidence' / 'consumed'
            reserve_once(out, claim_hash)
            winner = {'weights': {'component_size': 1, 'occurrence': 1, 'polarity': 1, 'short_clause': 1}}
            holdout.run_reserved(out, cfg, winner, {digest((root / 'evidence/old.cnf').read_bytes())}, commit, claim_hash)
            self.assertEqual(_verify(out, root, cfg)['runs'], 8)
            path = out / 'runs.jsonl'
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            exact = next(r for r in rows if r['status'] == 'exact')
            exact['count'] += 1
            path.write_text(''.join(json.dumps(r, sort_keys=True) + '\n' for r in rows))
            manifest_path = out / 'complete.json'
            manifest = json.loads(manifest_path.read_text())
            manifest['artifact_sha256']['runs.jsonl'] = digest(path.read_bytes())
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'wrong exact count'):
                _verify(out, root, cfg)

    def test_worker_error_logged_and_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'consumed'
            reserve_once(out, 'a' * 64)
            cfg = dict(holdout.FIXED, families=['random'], seeds=[41], repeats=1)
            def bad(*args):
                raise RuntimeError('fixture failure')
            with self.assertRaisesRegex(RuntimeError, 'worker failure'):
                holdout.run_reserved(out, cfg, {'weights': {}}, set(), 'fixture', 'a' * 64, bad)
            row = json.loads((out / 'runs.jsonl').read_text())
            self.assertEqual((row['status'], row['count'], row['validation']), ('error', None, 'not_exact'))
            self.assertFalse((out / 'complete.json').exists())


if __name__ == '__main__':
    unittest.main()
