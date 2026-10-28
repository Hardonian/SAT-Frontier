"""Independently recheck every saved formula and exact holdout result."""
import argparse
import csv
import json
from pathlib import Path

from sat_frontier.core import oracle, parse_dimacs
from sat_frontier.generate import generate
from sat_frontier.holdout_analysis import summarize
from sat_frontier.holdout_guard import ROOT, check_overlap, digest
from sat_frontier.policy_holdout import CONFIG, FIXED, OUT, PREREG, git_bytes


def require(test, message):
    if not test:
        raise ValueError(message)


def verify(run=OUT):
    return _verify(run, ROOT, FIXED)


def _verify(run, root, fixed):
    run = Path(run).resolve()
    root = Path(root).resolve()
    complete = json.loads((run / 'complete.json').read_text())
    meta = json.loads((run / 'metadata.json').read_text())
    claim = json.loads((run / 'reservation.json').read_text())
    commit = meta['preregistration_commit']
    raw_reg = git_bytes(root, 'show', commit + ':' + PREREG)
    reg = json.loads(raw_reg)
    require(digest(raw_reg) == meta['preregistration_sha256'] == claim['preregistration_sha256'], 'preregistration mismatch')
    require(claim['status'] == 'consumed', 'split not marked consumed')
    for name, expected in reg['source_sha256'].items():
        require(digest(git_bytes(root, 'show', commit + ':' + name)) == expected, 'historical source mismatch: ' + name)
    cfg = json.loads((run / 'config.json').read_text())
    require(cfg == fixed == reg['config'] and json.loads(git_bytes(root, 'show', commit + ':' + CONFIG)) == cfg, 'config mismatch')
    paths = {str(p.relative_to(run)) for p in run.rglob('*') if p.is_file() and p.name != 'complete.json'}
    require(paths == set(complete['artifact_sha256']), 'artifact inventory mismatch')
    for name, expected in complete['artifact_sha256'].items():
        require(digest((run / name).read_bytes()) == expected, 'artifact mismatch: ' + name)
    expected_instances = len(cfg['families']) * len(cfg['seeds'])
    expected_runs = expected_instances * cfg['repeats'] * 2
    require(complete['status'] == 'complete' and complete['runs'] == reg['expected_runs'] == expected_runs and
            complete['instances'] == expected_instances, 'incomplete campaign')
    instances = {}
    saved_data = []
    for family in cfg['families']:
        for seed in cfg['seeds']:
            f = generate(family, cfg['n'], cfg['ratio'], seed)
            data = f.dimacs().encode()
            instance = digest(data)
            require((run / 'instances' / (instance + '.cnf')).read_bytes() == data, 'formula mismatch')
            require(parse_dimacs(data.decode()) == f, 'DIMACS roundtrip mismatch')
            instances[(family, seed)] = (instance, oracle(f))
            saved_data.append(data)
    prior = {digest(p.read_bytes()) for p in (root / 'evidence').rglob('*.cnf')
             if p.is_file() and not p.resolve().is_relative_to(run)}
    require(prior and len(prior) == reg['prior_unique_cnf_count'] and
            digest(('\n'.join(sorted(prior)) + '\n').encode()) == reg['prior_unique_cnf_hashes_sha256'], 'prior inventory mismatch')
    check_overlap(saved_data, prior)
    rows = [json.loads(line) for line in (run / 'runs.jsonl').read_text().splitlines()]
    expected = {(family, seed, repeat, name) for family in cfg['families'] for seed in cfg['seeds']
                for repeat in range(cfg['repeats']) for name in ('control', 'component')}
    keys = [(r['family'], r['seed'], r['repeat'], r['candidate']) for r in rows]
    require(len(keys) == len(expected) == len(set(keys)) and set(keys) == expected, 'run grid mismatch')
    for row in rows:
        instance, count = instances[(row['family'], row['seed'])]
        require(row['instance_sha256'] == instance and row['oracle_count'] == count, 'oracle or instance mismatch')
        if row['status'] == 'exact':
            require(row['count'] == count and row['validation'] == 'oracle_pass', 'wrong exact count')
        else:
            require(row['status'] == 'unknown' and row['count'] is None and row['validation'] == 'not_exact', 'invalid non-result')
    with (run / 'runs.csv').open(newline='') as handle:
        csv_rows = list(csv.DictReader(handle))
    require(len(csv_rows) == len(rows), 'CSV count mismatch')
    for r, c in zip(rows, csv_rows):
        require(all(c[k] == ('' if r.get(k) is None else str(r[k])) for k in c), 'CSV row mismatch')
    require(summarize(rows, cfg) == json.loads((run / 'summary.json').read_text()), 'summary mismatch')
    return {'status': 'verified', 'instances': len(instances), 'runs': len(rows),
            'exact_oracle_pass': sum(r['status'] == 'exact' for r in rows),
            'unknown': sum(r['status'] == 'unknown' for r in rows)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('run', nargs='?', default=OUT)
    print(json.dumps(verify(parser.parse_args().run), sort_keys=True))
