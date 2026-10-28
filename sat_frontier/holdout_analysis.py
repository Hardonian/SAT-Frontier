"""Fixed instance-cluster analysis for the policy holdout."""
from collections import Counter, defaultdict
import statistics

from .policy_train import bootstrap


def summarize(rows, cfg):
    groups = defaultdict(list)
    for row in rows:
        groups[(row['family'], row['seed'], row['candidate'])].append(row)
    output = {}
    for family in cfg['families']:
        output[family] = {}
        for candidate in ('control', 'component'):
            pairs = [(groups[(family, seed, candidate)], groups[(family, seed, 'control')])
                     for seed in cfg['seeds']]
            own = [r for left, _ in pairs for r in left]
            diffs = [sum(r['status'] == 'exact' for r in left) / len(left) -
                     sum(r['status'] == 'exact' for r in right) / len(right)
                     for left, right in pairs]
            ratios = []
            instance_pairs = []
            for seed, (left, right), difference in zip(cfg['seeds'], pairs, diffs):
                ratio = None
                if all(r['status'] == 'exact' and r.get('elapsed_seconds', 0) > 0
                       for r in left + right):
                    ratio = statistics.mean(r['elapsed_seconds'] for r in right) / statistics.mean(r['elapsed_seconds'] for r in left)
                    ratios.append(ratio)
                instance_pairs.append({'seed': seed, 'instance_sha256': left[0]['instance_sha256'],
                                       'candidate_statuses': dict(Counter(r['status'] for r in left)),
                                       'control_statuses': dict(Counter(r['status'] for r in right)),
                                       'paired_solved_difference': difference,
                                       'conditional_speed_ratio_control_over_candidate': ratio})
            nodes = [r['nodes'] for r in own if r.get('nodes') is not None]
            rss = [r['peak_rss_kib'] for r in own if r.get('peak_rss_kib') is not None]
            walls = [r['wall_seconds'] for r in own if r.get('wall_seconds') is not None]
            output[family][candidate] = {
                'instances': len(pairs), 'runs': len(own), 'paired_instances': instance_pairs,
                'status_counts': dict(Counter(r['status'] for r in own)),
                'reason_counts': dict(Counter(r.get('reason') or r.get('error') for r in own
                                              if r.get('reason') or r.get('error'))),
                'exact_fraction': sum(r['status'] == 'exact' for r in own) / len(own),
                'unknown_fraction': sum(r['status'] == 'unknown' for r in own) / len(own),
                'error_fraction': sum(r['status'] == 'error' for r in own) / len(own),
                'paired_solved_difference': statistics.mean(diffs),
                'paired_solved_difference_bootstrap_95': bootstrap(diffs, cfg['bootstrap_seed'], cfg['bootstrap_samples'], statistics.mean),
                'solved_regression_instances': sum(x < 0 for x in diffs),
                'solved_improvement_instances': sum(x > 0 for x in diffs),
                'conditional_exact_pair_instances': len(ratios),
                'conditional_median_speed_ratio_control_over_candidate': statistics.median(ratios) if ratios else None,
                'conditional_speed_ratio_bootstrap_95': bootstrap(ratios, cfg['bootstrap_seed'], cfg['bootstrap_samples'], statistics.median),
                'conditional_timing_regression_instances': sum(x < 1 for x in ratios),
                'median_nodes_available': statistics.median(nodes) if nodes else None,
                'median_wall_seconds_available': statistics.median(walls) if walls else None,
                'peak_worker_rss_kib_max': max(rss) if rss else None,
            }
    return output
