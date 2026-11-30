import csv
import os
from django.conf import settings
from django.core.management.base import BaseCommand
from core.ai_engine import haversine_km
from core.models import HelpRequest, Match, NGOProfile
from core.management.commands.evaluate_ai import (
    calculate_binary_metrics,
    calculate_multiclass_metrics,
)
from core.management.commands.tune_ai import (
    CLASSES,
    PHASE1_DEFAULTS,
    evaluate_matching_baseline,
    evaluate_matching_rows,
    evaluate_priority_baseline,
    evaluate_priority_rows,
)


def read_csv_utf8_sig(path):
    """Read a CSV file with utf-8-sig encoding and return a list of row dicts."""
    rows = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
    return rows


def get_candidate_ngos_for_request(req, verified_ngos):
    """Return verified NGOs supporting the request category, or all verified NGOs as fallback."""
    matching_ngos = []
    req_cat = req.category.strip().lower()
    for ngo in verified_ngos:
        causes = [c.strip().lower() for c in ngo.causes.split(',') if c.strip()]
        if req_cat in causes:
            matching_ngos.append(ngo)
    if not matching_ngos:
        return list(verified_ngos)
    return matching_ngos


class Command(BaseCommand):
    help = 'Evaluate the AI system on the independent holdout dataset and compare current vs Phase-1 defaults.'

    def handle(self, *args, **options):
        dataset_dir = os.path.join(settings.BASE_DIR, 'dataset')
        labeled_path = os.path.join(dataset_dir, 'holdout_to_label_labeled.csv')
        sys_out_path = os.path.join(dataset_dir, 'holdout_system_output.csv')
        ngo_list_path = os.path.join(dataset_dir, 'ngo_list.csv')

        if not os.path.exists(labeled_path):
            self.stdout.write(self.style.ERROR(
                f"Labeled holdout file not found at {labeled_path}. "
                "Please save your labeled holdout file as dataset/holdout_to_label_labeled.csv and run again."
            ))
            return

        if not os.path.exists(sys_out_path):
            self.stdout.write(self.style.ERROR(
                f"Holdout system output not found at {sys_out_path}. Please run seed_holdout first."
            ))
            return

        labeled_rows = read_csv_utf8_sig(labeled_path)
        sys_rows = read_csv_utf8_sig(sys_out_path)
        ngo_csv_rows = read_csv_utf8_sig(ngo_list_path) if os.path.exists(ngo_list_path) else []

        labeled_data = {str(row['id']).strip(): row for row in labeled_rows}
        system_data = {str(row['id']).strip(): row for row in sys_rows}

        requests_by_id = {str(req.id): req for req in HelpRequest.objects.all()}
        verified_ngos = list(NGOProfile.objects.filter(is_verified=True))

        report_lines = []

        def log(msg=""):
            self.stdout.write(msg)
            report_lines.append(msg)

        log("INDEPENDENT HOLDOUT: these requests were not used to choose any value.")
        log("==================================================")
        log("PHILANTHRO HEAVEN — INDEPENDENT HOLDOUT EVALUATION")
        log("==================================================")
        log(f"Labeled rows loaded: {len(labeled_rows)} | NGO reference rows (ngo_list.csv): {len(ngo_csv_rows)}\n")

        # --------------------------------------------------
        # PART 1: DUPLICATE DETECTION EVALUATION
        # --------------------------------------------------
        dup_y_true = []
        dup_y_pred = []
        for req_id, row in labeled_data.items():
            sys_row = system_data.get(req_id, {})
            is_dup_str = (sys_row.get('is_duplicate_truth') or row.get('is_duplicate_truth', '')).strip()
            if is_dup_str in ['0', '1']:
                dup_y_true.append(int(is_dup_str))
                dup_y_pred.append(int(sys_row.get('system_is_duplicate') or 0))

        n_dup = len(dup_y_true)
        log(f"1. DUPLICATE DETECTION (Rows used: {n_dup})")
        if n_dup > 0:
            tp, fp, fn, tn, prec, rec, f1 = calculate_binary_metrics(dup_y_true, dup_y_pred)
            log(f"   TP: {tp} | FP: {fp} | FN: {fn} | TN: {tn}")
            log(f"   Precision: {prec:.4f} | Recall: {rec:.4f} | F1-score: {f1:.4f}")
            log("   Confusion Matrix (Rows = True, Columns = System):")
            log(f"                Predicted 0    Predicted 1")
            log(f"   Actual 0     {tn:<14} {fp:<14}")
            log(f"   Actual 1     {fn:<14} {tp:<14}\n")
        else:
            log("   No duplicate truth labels found.\n")

        # --------------------------------------------------
        # PART 2: SUSPICIOUS DETECTION EVALUATION
        # --------------------------------------------------
        susp_y_true = []
        susp_y_pred = []
        for req_id, row in labeled_data.items():
            sys_row = system_data.get(req_id, {})
            is_susp_str = (sys_row.get('is_suspicious_truth') or row.get('is_suspicious_truth', '')).strip()
            if is_susp_str in ['0', '1']:
                susp_y_true.append(int(is_susp_str))
                susp_y_pred.append(int(sys_row.get('system_is_suspicious') or 0))

        n_susp = len(susp_y_true)
        log(f"2. SUSPICIOUS DETECTION (Rows used: {n_susp})")
        if n_susp > 0:
            tp, fp, fn, tn, prec, rec, f1 = calculate_binary_metrics(susp_y_true, susp_y_pred)
            log(f"   TP: {tp} | FP: {fp} | FN: {fn} | TN: {tn}")
            log(f"   Precision: {prec:.4f} | Recall: {rec:.4f} | F1-score: {f1:.4f}")
            log("   Confusion Matrix (Rows = True, Columns = System):")
            log(f"                Predicted 0    Predicted 1")
            log(f"   Actual 0     {tn:<14} {fp:<14}")
            log(f"   Actual 1     {fn:<14} {tp:<14}\n")
        else:
            log("   No suspicious truth labels found.\n")

        # --------------------------------------------------
        # PART 3: PRIORITY EVALUATION (CURRENT vs PHASE-1 vs BASELINES)
        # --------------------------------------------------
        prio_y_true = []
        prio_y_pred = []
        normal_preds = []
        prio_pairs = []

        for req_id, row in labeled_data.items():
            true_prio = row.get('true_priority', '').strip()
            if true_prio in CLASSES:
                prio_y_true.append(true_prio)
                sys_row = system_data.get(req_id, {})
                sys_prio = sys_row.get('system_priority', 'Normal').strip()
                if sys_prio not in CLASSES:
                    sys_prio = 'Normal'
                prio_y_pred.append(sys_prio)
                normal_preds.append('Normal')

                req = requests_by_id.get(req_id)
                if req:
                    prio_pairs.append((row, req))

        n_prio = len(prio_y_true)
        log(f"3. PRIORITY EVALUATION (Rows used: {n_prio})")
        if n_prio == 0:
            log("   Priority labels not filled yet.\n")
        else:
            acc, macro_f1, cm, class_metrics = calculate_multiclass_metrics(prio_y_true, prio_y_pred, CLASSES)
            log(f"   Current Defaults (System) Accuracy: {acc:.4f} | Macro F1: {macro_f1:.4f}")
            log("   Per-Class Metrics (Current Defaults):")
            for c in CLASSES:
                m = class_metrics[c]
                log(f"     - {c:<9}: Precision={m['precision']:.4f}, Recall={m['recall']:.4f}, F1={m['f1']:.4f}")

            log("\n   3x3 Confusion Matrix (Rows = True, Columns = System):")
            log(f"               Pred Critical   Pred High      Pred Normal")
            for i, c in enumerate(CLASSES):
                log(f"   Actual {c:<9} {cm[i][0]:<14} {cm[i][1]:<14} {cm[i][2]:<14}")

            # Side-by-side comparison using tune_ai helpers (Phase-1 vs Current vs Baselines)
            base_norm_acc, base_norm_f1, _, _ = calculate_multiclass_metrics(prio_y_true, normal_preds, CLASSES)
            if prio_pairs:
                p1_acc, p1_f1, _, _ = evaluate_priority_rows(prio_pairs, params=PHASE1_DEFAULTS)
                cur_acc, cur_f1, _, _ = evaluate_priority_rows(prio_pairs, params=None)
                base_urg_acc, base_urg_f1 = evaluate_priority_baseline(prio_pairs)
            else:
                p1_acc, p1_f1 = 0.0, 0.0
                cur_acc, cur_f1 = acc, macro_f1
                base_urg_acc, base_urg_f1 = 0.0, 0.0

            log("\n   Side-by-Side Comparison (Old Phase-1 Defaults vs Current Defaults vs Baselines):")
            log(f"   {'Configuration':<30} {'Accuracy':<14} {'Macro F1':<14}")
            log(f"   {'-'*58}")
            log(f"   {'Phase-1 Defaults (Old)':<30} {p1_acc:<14.4f} {p1_f1:<14.4f}")
            log(f"   {'Current Defaults (Tuned)':<30} {cur_acc:<14.4f} {cur_f1:<14.4f}")
            log(f"   {'Baseline: Always Normal':<30} {base_norm_acc:<14.4f} {base_norm_f1:<14.4f}")
            log(f"   {'Baseline: Urgency Field Only':<30} {base_urg_acc:<14.4f} {base_urg_f1:<14.4f}\n")

        # --------------------------------------------------
        # PART 4: MATCHING EVALUATION (CURRENT vs PHASE-1 vs BASELINES)
        # --------------------------------------------------
        match_rows_evaluated = 0
        sys_top1_correct = 0
        sys_top3_correct = 0
        base_all_top1_correct = 0
        match_pairs = []
        candidate_ngos_map = {}

        for req_id, row in labeled_data.items():
            true_ngo_name = row.get('true_best_ngo', '').strip()
            if not true_ngo_name:
                continue

            help_req = requests_by_id.get(req_id)
            if not help_req:
                continue

            match_rows_evaluated += 1
            match_pairs.append((row, help_req))
            candidate_ngos_map[help_req.id] = get_candidate_ngos_for_request(help_req, verified_ngos)

            # System Match rows stored for this request
            system_matches = Match.objects.filter(request=help_req).order_by('rank')[:3]
            sys_top3_names = [m.ngo.ngo_name.strip() for m in system_matches]

            if sys_top3_names and sys_top3_names[0].lower() == true_ngo_name.lower():
                sys_top1_correct += 1
            if any(name.lower() == true_ngo_name.lower() for name in sys_top3_names):
                sys_top3_correct += 1

            # Baseline (a): Nearest NGO among all verified NGOs
            if verified_ngos:
                nearest_all = min(
                    verified_ngos,
                    key=lambda ngo: haversine_km(help_req.latitude, help_req.longitude, ngo.latitude, ngo.longitude)
                )
                if nearest_all.ngo_name.strip().lower() == true_ngo_name.lower():
                    base_all_top1_correct += 1

        log(f"4. MATCHING EVALUATION (Rows used: {match_rows_evaluated})")
        if match_rows_evaluated == 0:
            log("   NGO labels not filled yet.\n")
        else:
            sys_t1_acc = sys_top1_correct / match_rows_evaluated
            sys_t3_acc = sys_top3_correct / match_rows_evaluated
            base_all_acc = base_all_top1_correct / match_rows_evaluated

            p1_t1, p1_t3, p1_h1, p1_h3 = evaluate_matching_rows(match_pairs, candidate_ngos_map, params=PHASE1_DEFAULTS)
            cur_t1, cur_t3, cur_h1, cur_h3 = evaluate_matching_rows(match_pairs, candidate_ngos_map, params=None)
            base_cat_acc, base_cat_hits = evaluate_matching_baseline(match_pairs, candidate_ngos_map)

            log(f"   Stored Match Top-1 Accuracy: {sys_t1_acc:.4f} ({sys_top1_correct}/{match_rows_evaluated})")
            log(f"   Stored Match Top-3 Accuracy: {sys_t3_acc:.4f} ({sys_top3_correct}/{match_rows_evaluated})")

            log("\n   Side-by-Side Comparison (Old Phase-1 Defaults vs Current Defaults vs Baselines):")
            log(f"   {'Configuration':<36} {'Top-1 Accuracy':<20} {'Top-3 Accuracy':<20}")
            log(f"   {'-'*76}")
            p1_t1_str = f"{p1_t1:.4f} ({p1_h1}/{match_rows_evaluated})"
            p1_t3_str = f"{p1_t3:.4f} ({p1_h3}/{match_rows_evaluated})"
            cur_t1_str = f"{cur_t1:.4f} ({cur_h1}/{match_rows_evaluated})"
            cur_t3_str = f"{cur_t3:.4f} ({cur_h3}/{match_rows_evaluated})"
            ba_t1_str = f"{base_all_acc:.4f} ({base_all_top1_correct}/{match_rows_evaluated})"
            bc_t1_str = f"{base_cat_acc:.4f} ({base_cat_hits}/{match_rows_evaluated})"

            log(f"   {'Phase-1 Defaults (Old)':<36} {p1_t1_str:<20} {p1_t3_str:<20}")
            log(f"   {'Current Defaults (Tuned)':<36} {cur_t1_str:<20} {cur_t3_str:<20}")
            log(f"   {'Baseline: Nearest NGO (All)':<36} {ba_t1_str:<20} {'N/A':<20}")
            log(f"   {'Baseline: Nearest NGO (Category)':<36} {bc_t1_str:<20} {'N/A':<20}\n")

        log("==================================================")
        log("HOLDOUT EVALUATION COMPLETE")
        log("==================================================")

        report_path = os.path.join(dataset_dir, 'holdout_report.txt')
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write("\n".join(report_lines))

        self.stdout.write(self.style.SUCCESS(f"\nHoldout evaluation report saved to {report_path}"))
