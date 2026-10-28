"""One-shot, locally guarded fixed policy holdout. See preregistration."""
import argparse
import csv
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

from .core import oracle
from .generate import generate
from .holdout_analysis import summarize
from .holdout_guard import ROOT, check_overlap, digest, prior_instance_hashes, reserve_once, verify_train_freeze, _fsync_dir
from .policy_train import isolated

CONFIG = 'configs/policy-holdout-v02.json'
PREREG = 'docs/POLICY_HOLDOUT_V02_PREREG.json'
OUT = ROOT / 'evidence/policy-holdout-v02-consumed'
FIXED = {'split': 'policy-holdout-v02', 'families': ['random', 'planted', 'disconnected', 'contradictory'],
         'n': 12, 'ratio': 4, 'seeds': list(range(30001, 30031)), 'repeats': 5,
         'seconds': 0.5, 'max_nodes': 25, 'cache_limit': 10000,
         'bootstrap_seed': 91309, 'bootstrap_samples': 2000}


def source_paths(root):
    return sorted([str(p.relative_to(root)) for p in (root / 'sat_frontier').glob('*.py')] +
                  [CONFIG, 'verify_policy_holdout.py', 'verify_policy_evidence.py', 'pyproject.toml',
                   'configs/policy-train-v02.json', 'docs/POLICY_PREREGISTRATION.md',
                   'tests/test_policy_holdout.py', 'tests/test_holdout_guard.py',
                   'docs/POLICY_HOLDOUT_V02_PROTOCOL.md'])


def git_bytes(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout


def preflight(root, commit):
    root = Path(root).resolve()
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('full preregistration commit required')
    if git_bytes(root, 'rev-parse', 'HEAD').decode().strip() != commit:
        raise ValueError('HEAD does not match preregistration commit')
    raw = (root / PREREG).read_bytes()
    if raw != git_bytes(root, 'show', commit + ':' + PREREG):
        raise ValueError('preregistration not identical to committed bytes')
    reg = json.loads(raw)
    if set(reg['source_sha256']) != set(source_paths(root)):
        raise ValueError('source inventory mismatch')
    for name, expected in reg['source_sha256'].items():
        data = (root / name).read_bytes()
        if digest(data) != expected or data != git_bytes(root, 'show', commit + ':' + name):
            raise ValueError('source mismatch: ' + name)
    cfg = json.loads((root / CONFIG).read_bytes())
    if cfg != FIXED or reg['config'] != cfg:
        raise ValueError('configuration differs from declared campaign')
    prior = prior_instance_hashes(root / 'evidence')
    if digest(('\n'.join(sorted(prior)) + '\n').encode()) != reg['prior_unique_cnf_hashes_sha256'] or len(prior) != reg['prior_unique_cnf_count']:
        raise ValueError('prior CNF inventory mismatch')
    winner = verify_train_freeze()
    if reg['winner'] != winner or reg['expected_runs'] != 1200:
        raise ValueError('winner or campaign size mismatch')
    return cfg, winner, prior, digest(raw)


def write_new(path, data):
    with path.open('xb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _fsync_dir(path.parent)


def durable_line(handle, line):
    handle.write(line)
    handle.flush()
    os.fsync(handle.fileno())


def run_reserved(out, cfg, winner, prior, commit, prereg_hash, executor=isolated):
    """Run only after reservation; arguments allow isolated, non-holdout tests."""
    out = Path(out)
    instances = out / 'instances'
    instances.mkdir()
    _fsync_dir(out)
    meta = {'status': 'running', 'preregistration_commit': commit, 'preregistration_sha256': prereg_hash,
            'python': sys.version, 'platform': platform.platform(),
            'load_at_start': list(os.getloadavg()) if hasattr(os, 'getloadavg') else None,
            'cpu_affinity': sorted(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else None,
            'execution': 'sequential spawned CPU workers, no warm-up, no GPU',
            'rss': 'Linux worker ru_maxrss KiB includes inherited/startup high-water floor; null if unavailable'}
    write_new(out / 'metadata.json', (json.dumps(meta, sort_keys=True, indent=2) + '\n').encode())
    write_new(out / 'config.json', (json.dumps(cfg, sort_keys=True, indent=2) + '\n').encode())
    rows = []
    prepared = []
    # Reserve before generating any formula; save each even if subsequent overlap fails.
    for family in cfg['families']:
        for seed in cfg['seeds']:
            formula = generate(family, cfg['n'], cfg['ratio'], seed)
            data = formula.dimacs().encode()
            instance = digest(data)
            # Duplicate bytes have the same filename; preserve the occurrence in memory.
            if not (instances / (instance + '.cnf')).exists():
                write_new(instances / (instance + '.cnf'), data)
            prepared.append((family, seed, formula, data, instance))
    check_overlap((x[3] for x in prepared), prior)
    fields = ['family', 'seed', 'instance_sha256', 'repeat', 'candidate', 'oracle_count',
              'status', 'count', 'validation', 'reason', 'error', 'nodes', 'elapsed_seconds',
              'wall_seconds', 'peak_rss_kib', 'algorithm', 'cache_entries', 'cache_hits',
              'component_splits', 'unit_assignments']
    policies = {'control': None, 'component': winner['weights']}
    with (out / 'runs.jsonl').open('x', encoding='utf-8') as log, (out / 'runs.csv').open('x', encoding='utf-8', newline='') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fields, extrasaction='raise')
        writer.writeheader()
        csvfile.flush()
        os.fsync(csvfile.fileno())
        _fsync_dir(out)
        for index, (family, seed, formula, _, instance) in enumerate(prepared):
            expected = oracle(formula)
            for repeat in range(cfg['repeats']):
                names = list(policies)
                offset = (index + repeat) % 2
                for name in names[offset:] + names[:offset]:
                    try:
                        r = executor(formula, policies[name], cfg)
                        if r.get('status') not in ('exact', 'unknown', 'error'):
                            raise ValueError('invalid worker status')
                        if r['status'] != 'exact' and r.get('count') is not None:
                            raise ValueError('non-exact worker returned a count')
                    except Exception as exc:
                        r = {'status': 'error', 'count': None, 'error': type(exc).__name__ + ': ' + str(exc)}
                    row = {'family': family, 'seed': seed, 'instance_sha256': instance,
                           'repeat': repeat, 'candidate': name, 'oracle_count': expected, **r}
                    row['validation'] = ('oracle_pass' if r.get('count') == expected else 'oracle_fail') if r['status'] == 'exact' else 'not_exact'
                    durable_line(log, json.dumps(row, sort_keys=True) + '\n')
                    writer.writerow(row)
                    csvfile.flush()
                    os.fsync(csvfile.fileno())
                    rows.append(row)
                    if row['validation'] == 'oracle_fail' or row['status'] == 'error':
                        raise RuntimeError('correctness or worker failure; split consumed and raw evidence preserved')
    summary = summarize(rows, cfg)
    write_new(out / 'summary.json', (json.dumps(summary, indent=2, sort_keys=True) + '\n').encode())
    artifacts = {str(p.relative_to(out)): digest(p.read_bytes()) for p in out.rglob('*') if p.is_file()}
    complete = {'status': 'complete', 'runs': len(rows), 'instances': len(prepared),
                'artifact_sha256': artifacts}
    write_new(out / 'complete.json', (json.dumps(complete, indent=2, sort_keys=True) + '\n').encode())
    return complete


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--prereg-commit', required=True)
    args = parser.parse_args()
    cfg, winner, prior, prereg_hash = preflight(ROOT, args.prereg_commit)
    reserve_once(OUT, prereg_hash)
    result = run_reserved(OUT, cfg, winner, prior, args.prereg_commit, prereg_hash)
    print(json.dumps({'status': result['status'], 'runs': result['runs'], 'instances': result['instances']}))


if __name__ == '__main__':
    main()
