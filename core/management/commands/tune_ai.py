import csv
import os
import random
from django.core.management.base import BaseCommand
from django.conf import settings
from core.models import HelpRequest, NGOProfile
from core.ai_engine import calculate_priority, match_score, haversine_km, DEFAULT_PARAMS
from core.management.commands.evaluate_ai import calculate_multiclass_metrics

CLASSES = ['Critical', 'High', 'Normal']

# Priority grid values for 2-fold search
PRIORITY_GRID = {
    'urgency_high': [0.4, 0.5, 0.6],
    'critical_bonus': [0.0, 0.1, 0.2, 0.3],
    'critical_threshold': [0.5, 0.6, 0.7, 0.8],
    'high_threshold': [0.2, 0.3, 0.4, 0.5],
}

# Fixed candidate weights for matching evaluation
CANDIDATE_MATCH_WEIGHTS = {
    'category': 0.05,
    'urgency': 0.15,
    'proximity': 0.55,
    'trust': 0.25,
}

# Phase-1 default values (old values before adopting tuned defaults)
PHASE1_DEFAULTS = {
    'urgency_high': 0.5,
    'urgency_medium': 0.25,
    'urgency_low': 0.0,
    'critical_bonus': 0.4,
    'healthcare_bonus': 0.1,
    'critical_threshold': 0.7,
    'high_threshold': 0.4,
    'category': 0.35,
    'urgency': 0.25,
    'proximity': 0.25,
    'trust': 0.15,
}

def evaluate_priority_rows(rows, params=None):
    """Run calculate_priority on a list of (row, HelpRequest) pairs and return accuracy, macro_f1, class_metrics."""
    y_true = []
    y_pred = []
    for row, req in rows:
        y_true.append(row['true_priority'].strip())
        _, pred_label = calculate_priority(
            req.title, req.description, req.category, req.urgency, params=params
        )
        y_pred.append(pred_label)
    acc, macro_f1, cm, class_metrics = calculate_multiclass_metrics(y_true, y_pred, CLASSES)
    return acc, macro_f1, cm, class_metrics

def evaluate_priority_baseline(rows):
    """Urgency field baseline: high=Critical, medium=High, low=Normal."""
    y_true = [row['true_priority'].strip() for row, _ in rows]
    y_pred = []
    for row, req in rows:
        u = req.urgency.strip().lower()
        if u == 'high':
            y_pred.append('Critical')
        elif u == 'medium':
            y_pred.append('High')
        else:
            y_pred.append('Normal')
    acc, macro_f1, _, _ = calculate_multiclass_metrics(y_true, y_pred, CLASSES)
    return acc, macro_f1

def evaluate_matching_rows(rows, candidate_ngos_map, params=None):
    """Run match_score on a list of (row, HelpRequest) pairs and return top1_acc, top3_acc, top1_hits, top3_hits."""
    total = len(rows)
    if total == 0:
        return 0.0, 0.0, 0, 0

    top1_hits = 0
    top3_hits = 0

    for row, req in rows:
        true_ngo = row['true_best_ngo'].strip().lower()
        candidates = candidate_ngos_map.get(req.id, [])
        if not candidates:
            continue

        scored = []
        for ngo in candidates:
            s = match_score(req, ngo, params=params)
            scored.append((ngo, s))

        # Sort high to low by score
        scored.sort(key=lambda x: x[1], reverse=True)
        top3_names = [ngo.ngo_name.strip().lower() for ngo, _ in scored[:3]]

        if top3_names and top3_names[0] == true_ngo:
            top1_hits += 1
        if true_ngo in top3_names:
            top3_hits += 1

    return top1_hits / total, top3_hits / total, top1_hits, top3_hits

def evaluate_matching_baseline(rows, candidate_ngos_map):
    """Nearest NGO among candidate NGOs that support the category."""
    total = len(rows)
    if total == 0:
        return 0.0, 0
    hits = 0
    for row, req in rows:
        true_ngo = row['true_best_ngo'].strip().lower()
        candidates = candidate_ngos_map.get(req.id, [])
        if candidates:
            nearest = min(
                candidates,
                key=lambda ngo: haversine_km(req.latitude, req.longitude, ngo.latitude, ngo.longitude)
            )
            if nearest.ngo_name.strip().lower() == true_ngo:
                hits += 1
    return hits / total, hits

def compute_effective_ranking_weights(params):
    """Compute effective ranking weights for matching: category, proximity, and trust scaled to sum to 1.0."""
    c = params.get('category', DEFAULT_PARAMS['category'])
    p = params.get('proximity', DEFAULT_PARAMS['proximity'])
    t = params.get('trust', DEFAULT_PARAMS['trust'])
    total = c + p + t
    if total > 0:
        return {
            'category': round(c / total, 4),
            'proximity': round(p / total, 4),
            'trust': round(t / total, 4),
        }
    return {'category': 0.0, 'proximity': 0.0, 'trust': 0.0}

def find_edge_params(best_params, param_grid):
    """Check if any best parameter value sits at the min or max edge of its grid."""
    edge_list = []
    for name in param_grid:
        grid_vals = param_grid[name]
        best_val = best_params[name]
        if best_val == grid_vals[0]:
            edge_list.append(f"{name}={best_val} (min)")
        elif best_val == grid_vals[-1]:
            edge_list.append(f"{name}={best_val} (max)")
    return edge_list

def tune_priority_fold(tune_rows, test_rows):
    """Perform grid search on tune_rows and evaluate default, best tuned, and baseline on test_rows."""
    urgency_high_vals = PRIORITY_GRID['urgency_high']
    critical_bonus_vals = PRIORITY_GRID['critical_bonus']
    critical_thresh_vals = PRIORITY_GRID['critical_threshold']
    high_thresh_vals = PRIORITY_GRID['high_threshold']

    best_params = None
    best_tune_f1 = -1.0
    best_tune_acc = -1.0

    for u_high in urgency_high_vals:
        for c_bonus in critical_bonus_vals:
            for c_thresh in critical_thresh_vals:
                for h_thresh in high_thresh_vals:
                    if h_thresh >= c_thresh:
                        continue
                    candidate_params = {
                        'urgency_high': u_high,
                        'critical_bonus': c_bonus,
                        'critical_threshold': c_thresh,
                        'high_threshold': h_thresh,
                    }
                    acc, macro_f1, _, _ = evaluate_priority_rows(tune_rows, params=candidate_params)
                    if (macro_f1 > best_tune_f1) or (macro_f1 == best_tune_f1 and acc > best_tune_acc):
                        best_tune_f1 = macro_f1
                        best_tune_acc = acc
                        best_params = candidate_params

    def_tune_acc, def_tune_f1, _, _ = evaluate_priority_rows(tune_rows, params=PHASE1_DEFAULTS)
    def_test_acc, def_test_f1, _, _ = evaluate_priority_rows(test_rows, params=PHASE1_DEFAULTS)
    best_test_acc, best_test_f1, _, _ = evaluate_priority_rows(test_rows, params=best_params)
    base_test_acc, base_test_f1 = evaluate_priority_baseline(test_rows)
    edge_params = find_edge_params(best_params, PRIORITY_GRID)

    return {
        'best_params': best_params,
        'edge_params': edge_params,
        'def_tune_acc': def_tune_acc,
        'def_tune_f1': def_tune_f1,
        'best_tune_acc': best_tune_acc,
        'best_tune_f1': best_tune_f1,
        'def_test_acc': def_test_acc,
        'def_test_f1': def_test_f1,
        'best_test_acc': best_test_acc,
        'best_test_f1': best_test_f1,
        'base_test_acc': base_test_acc,
        'base_test_f1': base_test_f1,
    }

def tune_matching_fold(tune_rows, test_rows, candidate_ngos_map):
    """Perform grid search on tune_rows and evaluate default, best tuned, and baseline on test_rows."""
    best_params = None
    best_tune_top1 = -1.0
    best_tune_top3 = -1.0

    # Weights from 0.05 to 0.60 in steps of 0.05, summing to 1.00 (20 steps of 0.05)
    for c_step in range(1, 13):
        for u_step in range(1, 13):
            for p_step in range(1, 13):
                t_step = 20 - c_step - u_step - p_step
                if 1 <= t_step <= 12:
                    w_params = {
                        'category': round(c_step * 0.05, 2),
                        'urgency': round(u_step * 0.05, 2),
                        'proximity': round(p_step * 0.05, 2),
                        'trust': round(t_step * 0.05, 2),
                    }
                    top1_acc, top3_acc, _, _ = evaluate_matching_rows(tune_rows, candidate_ngos_map, params=w_params)
                    if (top1_acc > best_tune_top1) or (top1_acc == best_tune_top1 and top3_acc > best_tune_top3):
                        best_tune_top1 = top1_acc
                        best_tune_top3 = top3_acc
                        best_params = w_params

    def_tune_t1, def_tune_t3, _, _ = evaluate_matching_rows(tune_rows, candidate_ngos_map, params=PHASE1_DEFAULTS)
    def_test_t1, def_test_t3, def_t1_hits, def_t3_hits = evaluate_matching_rows(test_rows, candidate_ngos_map, params=PHASE1_DEFAULTS)
    best_test_t1, best_test_t3, best_t1_hits, best_t3_hits = evaluate_matching_rows(test_rows, candidate_ngos_map, params=best_params)
    base_test_t1, base_hits = evaluate_matching_baseline(test_rows, candidate_ngos_map)
    effective_weights = compute_effective_ranking_weights(best_params)

    return {
        'best_params': best_params,
        'effective_weights': effective_weights,
        'def_tune_t1': def_tune_t1,
        'def_tune_t3': def_tune_t3,
        'best_tune_t1': best_tune_top1,
        'best_tune_t3': best_tune_top3,
        'def_test_t1': def_test_t1,
        'def_test_t3': def_test_t3,
        'best_test_t1': best_test_t1,
        'best_test_t3': best_test_t3,
        'base_test_t1': base_test_t1,
        'def_t1_hits': def_t1_hits,
        'best_t1_hits': best_t1_hits,
        'base_hits': base_hits,
        'test_count': len(test_rows),
    }

class Command(BaseCommand):
    help = 'Run 2-fold cross-validation (tune A / test B and tune B / test A) for priority and matching.'

    def handle(self, *args, **options):
        dataset_dir = os.path.join(settings.BASE_DIR, 'dataset')
        labeled_path = os.path.join(dataset_dir, 'to_label_labeled.csv')

        if not os.path.exists(labeled_path):
            self.stdout.write(self.style.ERROR(
                f"Labeled file not found at {labeled_path}. Please save your labeled file as dataset/to_label_labeled.csv first."
            ))
            return

        # Read labeled CSV
        csv_rows = []
        with open(labeled_path, 'r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                csv_rows.append(row)

        requests_by_id = {req.id: req for req in HelpRequest.objects.all()}
        verified_ngos = list(NGOProfile.objects.filter(is_verified=True))

        prio_pairs = []
        match_pairs = []
        missing_ids = 0

        for row in csv_rows:
            req_id_str = str(row.get('id', '')).strip()
            if not req_id_str.isdigit():
                continue
            req_id = int(req_id_str)
            req = requests_by_id.get(req_id)
            if not req:
                missing_ids += 1
                continue

            if row.get('true_priority', '').strip() in CLASSES:
                prio_pairs.append((row, req))
            if row.get('true_best_ngo', '').strip():
                match_pairs.append((row, req))

        if missing_ids > 0:
            self.stdout.write(self.style.WARNING(
                f"Warning: {missing_ids} CSV rows did not match any HelpRequest id in the database."
            ))

        # Split 50/50 into Half A and Half B with random.seed(42)
        random.seed(42)
        random.shuffle(prio_pairs)
        prio_mid = len(prio_pairs) // 2
        prio_half_a = prio_pairs[:prio_mid]
        prio_half_b = prio_pairs[prio_mid:]

        random.seed(42)
        random.shuffle(match_pairs)
        match_mid = len(match_pairs) // 2
        match_half_a = match_pairs[:match_mid]
        match_half_b = match_pairs[match_mid:]

        # Precompute candidate NGOs per request
        candidate_ngos_map = {}
        for _, req in match_pairs:
            matching_ngos = []
            for ngo in verified_ngos:
                causes = [c.strip().lower() for c in ngo.causes.split(',') if c.strip()]
                if req.category.lower() in causes:
                    matching_ngos.append(ngo)
            if not matching_ngos:
                matching_ngos = list(verified_ngos)
            candidate_ngos_map[req.id] = matching_ngos

        report_lines = []

        def log(msg=""):
            self.stdout.write(msg)
            report_lines.append(msg)

        log("==================================================")
        log("PHILANTHRO HEAVEN — AI 2-FOLD TUNING & TEST REPORT")
        log("==================================================")
        log("NOTE: 'Default' rows below use PHASE1_DEFAULTS (the old Phase-1 values) so this report shows before and after.\n")

        # --------------------------------------------------
        # PART 1: PRIORITY TUNING (2 FOLDS)
        # --------------------------------------------------
        log(f"1. PRIORITY TUNING (Total: {len(prio_pairs)} | Half A: {len(prio_half_a)} | Half B: {len(prio_half_b)})\n")

        if not prio_half_a or not prio_half_b:
            log("   Not enough priority labels to tune and test.\n")
            prio_res_1 = None
            prio_res_2 = None
        else:
            # Fold 1: Tune on A, Test on B
            prio_res_1 = tune_priority_fold(prio_half_a, prio_half_b)
            p1_params = prio_res_1['best_params']
            p1_edges = prio_res_1['edge_params']
            log("--- Priority Fold 1 (Tune on Half A, Test on Half B) ---")
            log(f"Best values: urgency_high={p1_params['urgency_high']}, critical_bonus={p1_params['critical_bonus']}, "
                f"critical_threshold={p1_params['critical_threshold']}, high_threshold={p1_params['high_threshold']}")
            if p1_edges:
                log(f"Edge check: YES - at grid edge: {', '.join(p1_edges)}")
            else:
                log("Edge check: NO - all best values are strictly inside the grid.")
            log(f"Tuning Result: Default Acc={prio_res_1['def_tune_acc']:.4f}, Macro F1={prio_res_1['def_tune_f1']:.4f} | "
                f"Best Tuned Acc={prio_res_1['best_tune_acc']:.4f}, Macro F1={prio_res_1['best_tune_f1']:.4f}")
            log(f"Test Result:   Default Acc={prio_res_1['def_test_acc']:.4f}, Macro F1={prio_res_1['def_test_f1']:.4f}")
            log(f"               Best Tuned Acc={prio_res_1['best_test_acc']:.4f}, Macro F1={prio_res_1['best_test_f1']:.4f}")
            log(f"               Baseline (Urgency) Acc={prio_res_1['base_test_acc']:.4f}, Macro F1={prio_res_1['base_test_f1']:.4f}\n")

            # Fold 2: Swapped fold (Tune on B, Test on A)
            prio_res_2 = tune_priority_fold(prio_half_b, prio_half_a)
            p2_params = prio_res_2['best_params']
            p2_edges = prio_res_2['edge_params']
            log("--- Priority Fold 2 (Tune on Half B, Test on Half A) ---")
            log(f"Best values: urgency_high={p2_params['urgency_high']}, critical_bonus={p2_params['critical_bonus']}, "
                f"critical_threshold={p2_params['critical_threshold']}, high_threshold={p2_params['high_threshold']}")
            if p2_edges:
                log(f"Edge check: YES - at grid edge: {', '.join(p2_edges)}")
            else:
                log("Edge check: NO - all best values are strictly inside the grid.")
            log(f"Tuning Result: Default Acc={prio_res_2['def_tune_acc']:.4f}, Macro F1={prio_res_2['def_tune_f1']:.4f} | "
                f"Best Tuned Acc={prio_res_2['best_tune_acc']:.4f}, Macro F1={prio_res_2['best_tune_f1']:.4f}")
            log(f"Test Result:   Default Acc={prio_res_2['def_test_acc']:.4f}, Macro F1={prio_res_2['def_test_f1']:.4f}")
            log(f"               Best Tuned Acc={prio_res_2['best_test_acc']:.4f}, Macro F1={prio_res_2['best_test_f1']:.4f}")
            log(f"               Baseline (Urgency) Acc={prio_res_2['base_test_acc']:.4f}, Macro F1={prio_res_2['base_test_f1']:.4f}\n")

            # Average Test Result across the two folds
            avg_prio_def_acc = (prio_res_1['def_test_acc'] + prio_res_2['def_test_acc']) / 2.0
            avg_prio_def_f1 = (prio_res_1['def_test_f1'] + prio_res_2['def_test_f1']) / 2.0
            avg_prio_best_acc = (prio_res_1['best_test_acc'] + prio_res_2['best_test_acc']) / 2.0
            avg_prio_best_f1 = (prio_res_1['best_test_f1'] + prio_res_2['best_test_f1']) / 2.0
            avg_prio_base_acc = (prio_res_1['base_test_acc'] + prio_res_2['base_test_acc']) / 2.0
            avg_prio_base_f1 = (prio_res_1['base_test_f1'] + prio_res_2['base_test_f1']) / 2.0

            log("--- Priority: Average Test Results Across 2 Folds ---")
            log(f"{'Configuration':<25} {'Average Test Accuracy':<24} {'Average Test Macro F1':<24}")
            log(f"{'-'*73}")
            log(f"{'Default Params':<25} {avg_prio_def_acc:<24.4f} {avg_prio_def_f1:<24.4f}")
            log(f"{'Best Tuned Params':<25} {avg_prio_best_acc:<24.4f} {avg_prio_best_f1:<24.4f}")
            log(f"{'Baseline (Urgency Only)':<25} {avg_prio_base_acc:<24.4f} {avg_prio_base_f1:<24.4f}\n")

        # --------------------------------------------------
        # PART 2: MATCHING TUNING (2 FOLDS)
        # --------------------------------------------------
        log(f"2. MATCHING TUNING (Total: {len(match_pairs)} | Half A: {len(match_half_a)} | Half B: {len(match_half_b)})\n")

        default_eff = compute_effective_ranking_weights(PHASE1_DEFAULTS)
        log(f"Default Weights (Phase-1): category={PHASE1_DEFAULTS['category']}, urgency={PHASE1_DEFAULTS['urgency']}, "
            f"proximity={PHASE1_DEFAULTS['proximity']}, trust={PHASE1_DEFAULTS['trust']}")
        log(f"Default Effective Ranking Weights (category + proximity + trust = 1.0):")
        log(f"  category:  {default_eff['category']:.4f} ({default_eff['category']*100:.1f}%)")
        log(f"  proximity: {default_eff['proximity']:.4f} ({default_eff['proximity']*100:.1f}%)")
        log(f"  trust:     {default_eff['trust']:.4f} ({default_eff['trust']*100:.1f}%)\n")

        if not match_half_a or not match_half_b:
            log("   Not enough NGO labels to tune and test.\n")
        else:
            # Fold 1: Tune on A, Test on B
            match_res_1 = tune_matching_fold(match_half_a, match_half_b, candidate_ngos_map)
            m1_params = match_res_1['best_params']
            m1_eff = match_res_1['effective_weights']
            log("--- Matching Fold 1 (Tune on Half A, Test on Half B) ---")
            log(f"Best values: category={m1_params['category']}, urgency={m1_params['urgency']}, "
                f"proximity={m1_params['proximity']}, trust={m1_params['trust']}")
            log(f"Effective Ranking Weights (category + proximity + trust = 1.0):")
            log(f"  category:  {m1_eff['category']:.4f} ({m1_eff['category']*100:.1f}%)")
            log(f"  proximity: {m1_eff['proximity']:.4f} ({m1_eff['proximity']*100:.1f}%)")
            log(f"  trust:     {m1_eff['trust']:.4f} ({m1_eff['trust']*100:.1f}%)")
            log(f"Tuning Result: Default Top-1={match_res_1['def_tune_t1']:.4f}, Top-3={match_res_1['def_tune_t3']:.4f} | "
                f"Best Tuned Top-1={match_res_1['best_tune_t1']:.4f}, Top-3={match_res_1['best_tune_t3']:.4f}")
            log(f"Test Result:   Default Top-1={match_res_1['def_test_t1']:.4f}, Top-3={match_res_1['def_test_t3']:.4f} ({match_res_1['def_t1_hits']}/{match_res_1['test_count']})")
            log(f"               Best Tuned Top-1={match_res_1['best_test_t1']:.4f}, Top-3={match_res_1['best_test_t3']:.4f} ({match_res_1['best_t1_hits']}/{match_res_1['test_count']})")
            log(f"               Baseline (Nearest in Cat.) Top-1={match_res_1['base_test_t1']:.4f} ({match_res_1['base_hits']}/{match_res_1['test_count']})\n")

            # Fold 2: Swapped fold (Tune on B, Test on A)
            match_res_2 = tune_matching_fold(match_half_b, match_half_a, candidate_ngos_map)
            m2_params = match_res_2['best_params']
            m2_eff = match_res_2['effective_weights']
            log("--- Matching Fold 2 (Tune on Half B, Test on Half A) ---")
            log(f"Best values: category={m2_params['category']}, urgency={m2_params['urgency']}, "
                f"proximity={m2_params['proximity']}, trust={m2_params['trust']}")
            log(f"Effective Ranking Weights (category + proximity + trust = 1.0):")
            log(f"  category:  {m2_eff['category']:.4f} ({m2_eff['category']*100:.1f}%)")
            log(f"  proximity: {m2_eff['proximity']:.4f} ({m2_eff['proximity']*100:.1f}%)")
            log(f"  trust:     {m2_eff['trust']:.4f} ({m2_eff['trust']*100:.1f}%)")
            log(f"Tuning Result: Default Top-1={match_res_2['def_tune_t1']:.4f}, Top-3={match_res_2['def_tune_t3']:.4f} | "
                f"Best Tuned Top-1={match_res_2['best_tune_t1']:.4f}, Top-3={match_res_2['best_tune_t3']:.4f}")
            log(f"Test Result:   Default Top-1={match_res_2['def_test_t1']:.4f}, Top-3={match_res_2['def_test_t3']:.4f} ({match_res_2['def_t1_hits']}/{match_res_2['test_count']})")
            log(f"               Best Tuned Top-1={match_res_2['best_test_t1']:.4f}, Top-3={match_res_2['best_test_t3']:.4f} ({match_res_2['best_t1_hits']}/{match_res_2['test_count']})")
            log(f"               Baseline (Nearest in Cat.) Top-1={match_res_2['base_test_t1']:.4f} ({match_res_2['base_hits']}/{match_res_2['test_count']})\n")

            # Average Test Result across the two folds
            avg_match_def_t1 = (match_res_1['def_test_t1'] + match_res_2['def_test_t1']) / 2.0
            avg_match_def_t3 = (match_res_1['def_test_t3'] + match_res_2['def_test_t3']) / 2.0
            avg_match_best_t1 = (match_res_1['best_test_t1'] + match_res_2['best_test_t1']) / 2.0
            avg_match_best_t3 = (match_res_1['best_test_t3'] + match_res_2['best_test_t3']) / 2.0
            avg_match_base_t1 = (match_res_1['base_test_t1'] + match_res_2['base_test_t1']) / 2.0

            log("--- Matching: Average Test Results Across 2 Folds ---")
            log(f"{'Configuration':<28} {'Average Test Top-1':<22} {'Average Test Top-3':<22}")
            log(f"{'-'*72}")
            log(f"{'Default Weights':<28} {avg_match_def_t1:<22.4f} {avg_match_def_t3:<22.4f}")
            log(f"{'Best Tuned Weights':<28} {avg_match_best_t1:<22.4f} {avg_match_best_t3:<22.4f}")
            log(f"{'Baseline (Nearest in Cat.)':<28} {avg_match_base_t1:<22.4f} {'N/A':<22}\n")

            # Fixed candidate weight set evaluation
            cand_eff = compute_effective_ranking_weights(CANDIDATE_MATCH_WEIGHTS)
            log("--- Matching: Fixed Candidate Weight Set Evaluation ---")
            log(f"Candidate Weights: category={CANDIDATE_MATCH_WEIGHTS['category']}, "
                f"urgency={CANDIDATE_MATCH_WEIGHTS['urgency']}, "
                f"proximity={CANDIDATE_MATCH_WEIGHTS['proximity']}, "
                f"trust={CANDIDATE_MATCH_WEIGHTS['trust']}")
            log("Effective Ranking Weights (category + proximity + trust = 1.0, because urgency is the same for every NGO of one request):")
            log(f"  category:  {cand_eff['category']:.4f} ({cand_eff['category']*100:.1f}%)")
            log(f"  proximity: {cand_eff['proximity']:.4f} ({cand_eff['proximity']*100:.1f}%)")
            log(f"  trust:     {cand_eff['trust']:.4f} ({cand_eff['trust']*100:.1f}%)\n")

            def_a_t1, def_a_t3, _, _ = evaluate_matching_rows(match_half_a, candidate_ngos_map, params=PHASE1_DEFAULTS)
            def_b_t1, def_b_t3, _, _ = evaluate_matching_rows(match_half_b, candidate_ngos_map, params=PHASE1_DEFAULTS)
            def_all_t1, def_all_t3, def_all_h1, def_all_h3 = evaluate_matching_rows(match_pairs, candidate_ngos_map, params=PHASE1_DEFAULTS)

            cand_a_t1, cand_a_t3, _, _ = evaluate_matching_rows(match_half_a, candidate_ngos_map, params=CANDIDATE_MATCH_WEIGHTS)
            cand_b_t1, cand_b_t3, _, _ = evaluate_matching_rows(match_half_b, candidate_ngos_map, params=CANDIDATE_MATCH_WEIGHTS)
            cand_all_t1, cand_all_t3, cand_all_h1, cand_all_h3 = evaluate_matching_rows(match_pairs, candidate_ngos_map, params=CANDIDATE_MATCH_WEIGHTS)

            base_a_t1, _ = evaluate_matching_baseline(match_half_a, candidate_ngos_map)
            base_b_t1, _ = evaluate_matching_baseline(match_half_b, candidate_ngos_map)
            base_all_t1, base_all_h1 = evaluate_matching_baseline(match_pairs, candidate_ngos_map)

            n_all = len(match_pairs)
            all_t1_hdr = f"All {n_all} Top-1"
            all_t3_hdr = f"All {n_all} Top-3"
            log(f"{'Configuration':<28} {'Half A Top-1':<14} {'Half A Top-3':<14} {'Half B Top-1':<14} {'Half B Top-3':<14} {all_t1_hdr:<14} {all_t3_hdr:<14}")
            log(f"{'-'*112}")
            log(f"{'Default Weights':<28} {def_a_t1:<14.4f} {def_a_t3:<14.4f} {def_b_t1:<14.4f} {def_b_t3:<14.4f} {def_all_t1:<14.4f} {def_all_t3:<14.4f}")
            log(f"{'Candidate Weights':<28} {cand_a_t1:<14.4f} {cand_a_t3:<14.4f} {cand_b_t1:<14.4f} {cand_b_t3:<14.4f} {cand_all_t1:<14.4f} {cand_all_t3:<14.4f}")
            log(f"{'Baseline (Nearest in Cat.)':<28} {base_a_t1:<14.4f} {'N/A':<14} {base_b_t1:<14.4f} {'N/A':<14} {base_all_t1:<14.4f} {'N/A':<14}")
            log(f"All {n_all} hits -> Default: {def_all_h1}/{n_all} Top-1, {def_all_h3}/{n_all} Top-3 | "
                f"Candidate: {cand_all_h1}/{n_all} Top-1, {cand_all_h3}/{n_all} Top-3 | "
                f"Baseline: {base_all_h1}/{n_all} Top-1\n")

        log("==================================================")
        log("2-FOLD TUNING COMPLETE (Default rows use PHASE1_DEFAULTS)")
        log("==================================================")

        report_path = os.path.join(dataset_dir, 'tuning_report.txt')
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write("\n".join(report_lines))

        self.stdout.write(self.style.SUCCESS(f"\nTuning report saved to {report_path}"))
