import csv
import os
from django.conf import settings
from django.core.management.base import BaseCommand

CLASSES = ['Critical', 'High', 'Normal']


def read_csv_rows(path):
    """Read a CSV file using utf-8-sig and return a list of row dicts."""
    rows = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
    return rows


def calculate_agreement_and_kappa(labels_a, labels_b, classes):
    """Calculate compared count, agree count, percent agreement, Cohen's kappa, and 3x3 table."""
    n_classes = len(classes)
    class_to_idx = {}
    for i in range(n_classes):
        class_to_idx[classes[i]] = i

    # Rows = labeller A, Columns = labeller B
    table = []
    for _ in range(n_classes):
        table.append([0] * n_classes)

    total = 0
    for a_val, b_val in zip(labels_a, labels_b):
        if a_val in class_to_idx and b_val in class_to_idx:
            row_idx = class_to_idx[a_val]
            col_idx = class_to_idx[b_val]
            table[row_idx][col_idx] += 1
            total += 1

    if total == 0:
        return 0, 0, 0.0, 0.0, table

    agree_count = 0
    for i in range(n_classes):
        agree_count += table[i][i]

    po = agree_count / total
    percent_agreement = po * 100.0

    # Expected agreement by chance from row totals (A) and column totals (B)
    pe = 0.0
    for k in range(n_classes):
        row_sum = sum(table[k])
        col_sum = 0
        for r in range(n_classes):
            col_sum += table[r][k]
        pe += (row_sum / total) * (col_sum / total)

    if 1.0 - pe == 0.0:
        kappa = 1.0 if po == 1.0 else 0.0
    else:
        kappa = (po - pe) / (1.0 - pe)

    return total, agree_count, percent_agreement, kappa, table


class Command(BaseCommand):
    help = 'Compare two labeled CSV files (--a and --b), report agreement/kappa, or build final labeled CSV with --final.'

    def add_arguments(self, parser):
        parser.add_argument('--a', required=True, help='Path to labeller A CSV file.')
        parser.add_argument('--b', required=True, help='Path to labeller B CSV file.')
        parser.add_argument('--final', required=False, default=None, help='Path to filled disagreements CSV file.')

    def handle(self, *args, **options):
        path_a = options['a']
        path_b = options['b']
        path_final = options['final']

        if not os.path.exists(path_a):
            self.stdout.write(self.style.ERROR(f"File A not found: {path_a}"))
            return
        if not os.path.exists(path_b):
            self.stdout.write(self.style.ERROR(f"File B not found: {path_b}"))
            return

        rows_a = read_csv_rows(path_a)
        rows_b = read_csv_rows(path_b)

        map_a = {}
        order_ids = []
        for row in rows_a:
            req_id = str(row.get('id', '')).strip()
            if req_id:
                map_a[req_id] = row
                order_ids.append(req_id)

        map_b = {}
        for row in rows_b:
            req_id = str(row.get('id', '')).strip()
            if req_id:
                map_b[req_id] = row

        dataset_dir = os.path.join(settings.BASE_DIR, 'dataset')
        os.makedirs(dataset_dir, exist_ok=True)

        # Mode 2: Build holdout_to_label_labeled.csv using --final
        if path_final is not None:
            labeled_out_path = os.path.join(dataset_dir, 'holdout_to_label_labeled.csv')
            if os.path.exists(labeled_out_path):
                self.stdout.write(self.style.ERROR(
                    f"Output file already exists at {labeled_out_path}. Stopping without overwriting."
                ))
                return

            if not os.path.exists(path_final):
                self.stdout.write(self.style.ERROR(f"Final disagreements file not found: {path_final}"))
                return

            final_rows = read_csv_rows(path_final)
            final_by_id = {}
            for row in final_rows:
                req_id = str(row.get('id', '')).strip()
                if req_id:
                    final_by_id[req_id] = str(row.get('final', '')).strip()

            output_rows = []
            bad_ids = []
            missing_in_b = []

            for req_id in order_ids:
                row_a = map_a[req_id]
                row_b = map_b.get(req_id)
                if row_b is None:
                    missing_in_b.append(req_id)
                    continue

                label_a = str(row_a.get('true_priority', '')).strip()
                label_b = str(row_b.get('true_priority', '')).strip()

                if label_a == label_b:
                    if label_a in CLASSES:
                        chosen_priority = label_a
                    else:
                        bad_ids.append(req_id)
                        continue
                else:
                    final_val = final_by_id.get(req_id, '')
                    if final_val in CLASSES:
                        chosen_priority = final_val
                    else:
                        bad_ids.append(req_id)
                        continue

                output_rows.append({
                    'id': req_id,
                    'title': row_a.get('title', ''),
                    'description': row_a.get('description', ''),
                    'category': row_a.get('category', ''),
                    'city': row_a.get('city', ''),
                    'urgency': row_a.get('urgency', ''),
                    'true_priority': chosen_priority,
                    'true_best_ngo': str(row_a.get('true_best_ngo', '')).strip(),
                })

            if missing_in_b:
                self.stdout.write(self.style.WARNING(
                    f"Warning: IDs in file A missing from file B: {', '.join(missing_in_b)}"
                ))

            if bad_ids:
                self.stdout.write(self.style.ERROR(
                    f"Cannot build labeled file: empty or invalid 'final' (or invalid agreed priority) for IDs: {', '.join(bad_ids)}"
                ))
                return

            fields = ['id', 'title', 'description', 'category', 'city', 'urgency', 'true_priority', 'true_best_ngo']
            with open(labeled_out_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(output_rows)

            self.stdout.write(self.style.SUCCESS(
                f"Saved {len(output_rows)} rows to {labeled_out_path}"
            ))
            return

        # Mode 1: Compare A and B without --final
        report_lines = []

        def log(msg=""):
            self.stdout.write(msg)
            report_lines.append(msg)

        log("==================================================")
        log("PHILANTHRO HEAVEN — LABEL AGREEMENT REPORT")
        log("==================================================\n")

        # Check for IDs present in one file only
        only_in_a = [i for i in order_ids if i not in map_b]
        only_in_b = [str(r.get('id', '')).strip() for r in rows_b if str(r.get('id', '')).strip() not in map_a]
        if only_in_a:
            log(f"Warning: {len(only_in_a)} ID(s) in file A not found in file B: {', '.join(only_in_a)}")
        if only_in_b:
            log(f"Warning: {len(only_in_b)} ID(s) in file B not found in file A: {', '.join(only_in_b)}")

        valid_labels_a = []
        valid_labels_b = []
        disagreements = []
        warnings = []

        for req_id in order_ids:
            row_a = map_a[req_id]
            row_b = map_b.get(req_id)
            if row_b is None:
                continue

            label_a = str(row_a.get('true_priority', '')).strip()
            label_b = str(row_b.get('true_priority', '')).strip()

            if label_a == '':
                warnings.append(f"Warning: ID {req_id} has an empty true_priority in file A.")
            elif label_a not in CLASSES:
                warnings.append(f"Warning: ID {req_id} has invalid true_priority '{label_a}' in file A.")

            if label_b == '':
                warnings.append(f"Warning: ID {req_id} has an empty true_priority in file B.")
            elif label_b not in CLASSES:
                warnings.append(f"Warning: ID {req_id} has invalid true_priority '{label_b}' in file B.")

            if label_a in CLASSES and label_b in CLASSES:
                valid_labels_a.append(label_a)
                valid_labels_b.append(label_b)

            if label_a != label_b:
                disagreements.append({
                    'id': req_id,
                    'title': row_a.get('title', ''),
                    'description': row_a.get('description', ''),
                    'category': row_a.get('category', ''),
                    'city': row_a.get('city', ''),
                    'urgency': row_a.get('urgency', ''),
                    'label_a': label_a,
                    'label_b': label_b,
                    'final': '',
                })

        for w in warnings:
            log(w)
        if warnings:
            log("")

        compared, agree_count, pct_agree, kappa, table = calculate_agreement_and_kappa(
            valid_labels_a, valid_labels_b, CLASSES
        )

        log(f"Rows compared (valid Critical/High/Normal in both A and B): {compared}")
        log(f"Exact matches: {agree_count}/{compared}")
        log(f"Percent agreement: {pct_agree:.2f}%")
        log(f"Cohen's kappa: {kappa:.4f}\n")

        log("3x3 Confusion Table (Rows = Labeller A, Columns = Labeller B):")
        log(f"               B Critical     B High         B Normal")
        for i, c in enumerate(CLASSES):
            log(f"A {c:<12} {table[i][0]:<14} {table[i][1]:<14} {table[i][2]:<14}")

        log(f"\nDisagreements found: {len(disagreements)}")

        disagreements_path = os.path.join(dataset_dir, 'holdout_disagreements.csv')
        dis_fields = ['id', 'title', 'description', 'category', 'city', 'urgency', 'label_a', 'label_b', 'final']
        with open(disagreements_path, 'w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=dis_fields)
            writer.writeheader()
            writer.writerows(disagreements)

        log(f"Disagreements CSV saved to: {disagreements_path}")

        report_path = os.path.join(dataset_dir, 'label_agreement_report.txt')
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write("\n".join(report_lines))

        self.stdout.write(self.style.SUCCESS(f"Report saved to {report_path}"))
