from django.test import TestCase
from django.contrib.auth import get_user_model
from core.ai_engine import haversine_km, calculate_priority, check_duplicate, get_top_matches, match_score
from core.models import HelpRequest, NGOProfile
from core.cities import CITIES
from core.management.commands.evaluate_ai import calculate_binary_metrics, calculate_multiclass_metrics
from core.management.commands.tune_ai import find_edge_params, compute_effective_ranking_weights, PHASE1_DEFAULTS
from core.management.commands.seed_holdout import pick_urgency_for_tier, make_near_duplicate_text
from core.management.commands.evaluate_holdout import get_candidate_ngos_for_request
from core.management.commands.label_agreement import calculate_agreement_and_kappa, CLASSES

User = get_user_model()

class AIEngineTestCase(TestCase):
    def setUp(self):
        # Create a test beneficiary user
        self.beneficiary = User.objects.create_user(
            username='testbeneficiary',
            password='password123',
            role='beneficiary',
            city='Chennai'
        )

    def test_haversine_km(self):
        # Chennai coordinates (13.0827, 80.2707) to Bangalore coordinates (12.9716, 77.5946)
        # Expected distance is roughly ~290 km
        lat1, lon1 = CITIES['Chennai']
        lat2, lon2 = CITIES['Bangalore']
        distance = haversine_km(lat1, lon1, lat2, lon2)
        self.assertTrue(280 <= distance <= 300, f"Distance {distance} is not around 290 km")

    def test_calculate_priority(self):
        # A surgery request with urgency high should be Critical (score >= 0.7)
        score, label = calculate_priority("Urgent surgery needed", "Patient needs emergency surgery immediately.", "Healthcare", "high")
        self.assertEqual(label, "Critical")
        self.assertGreaterEqual(score, 0.7)

    def test_check_duplicate(self):
        # Create first request
        req1 = HelpRequest.objects.create(
            beneficiary=self.beneficiary,
            title="Need food supplies",
            category="Food",
            description="Our family has no food for today.",
            city="Chennai",
            urgency="medium"
        )

        # Create identical second request
        req2 = HelpRequest.objects.create(
            beneficiary=self.beneficiary,
            title="Need food supplies",
            category="Food",
            description="Our family has no food for today.",
            city="Chennai",
            urgency="medium"
        )

        is_dup = check_duplicate(req2)
        self.assertTrue(is_dup)

    def test_get_top_matches_category_filtering(self):
        # Create an Education NGO
        edu_user = User.objects.create_user(username='edungo', password='password123', role='ngo', city='Chennai')
        edu_ngo = NGOProfile.objects.create(
            user=edu_user,
            ngo_name='Education Trust',
            registration_number='REG-EDU',
            causes='Education',
            city='Chennai',
            is_verified=True,
            rating=5.0
        )

        # Create a Healthcare NGO
        health_user = User.objects.create_user(username='healthngo', password='password123', role='ngo', city='Chennai')
        health_ngo = NGOProfile.objects.create(
            user=health_user,
            ngo_name='Health Care Foundation',
            registration_number='REG-HLT',
            causes='Healthcare',
            city='Chennai',
            is_verified=True,
            rating=3.0
        )

        # Create a Healthcare request
        health_req = HelpRequest.objects.create(
            beneficiary=self.beneficiary,
            title='Medical treatment needed',
            category='Healthcare',
            description='Patient needs urgent medicine and care.',
            city='Chennai',
            urgency='high'
        )

        top_matches = get_top_matches(health_req, how_many=3)
        top_ngo_ids = [ngo.id for ngo, score in top_matches]

        # The Health NGO must be in top matches, and Education NGO must not be in top matches
        self.assertIn(health_ngo.id, top_ngo_ids)
        self.assertNotIn(edu_ngo.id, top_ngo_ids)

    def test_evaluation_binary_metrics_helper(self):
        # Tiny example where answers can be checked by hand
        # y_true = [1, 1, 0, 0]
        # y_pred = [1, 0, 0, 1]
        # TP = 1, FN = 1, FP = 1, TN = 1
        y_true = [1, 1, 0, 0]
        y_pred = [1, 0, 0, 1]
        tp, fp, fn, tn, prec, rec, f1 = calculate_binary_metrics(y_true, y_pred)
        self.assertEqual(tp, 1)
        self.assertEqual(fp, 1)
        self.assertEqual(fn, 1)
        self.assertEqual(tn, 1)
        self.assertAlmostEqual(prec, 0.5)
        self.assertAlmostEqual(rec, 0.5)
        self.assertAlmostEqual(f1, 0.5)

    def test_evaluation_multiclass_metrics_helper(self):
        # Tiny 3-class example: classes = ['Critical', 'High', 'Normal']
        y_true = ['Critical', 'High', 'Normal', 'Critical']
        y_pred = ['Critical', 'Normal', 'Normal', 'High']
        acc, macro_f1, cm, class_metrics = calculate_multiclass_metrics(y_true, y_pred, ['Critical', 'High', 'Normal'])
        self.assertEqual(acc, 0.5) # 2 correct out of 4
        self.assertIn('Critical', class_metrics)
        self.assertIn('High', class_metrics)
        self.assertIn('Normal', class_metrics)

    def test_ignore_phrases_rule(self):
        # "post-surgery" and "dental surgery" / "minor surgery" must NOT get the +0.2 critical bonus
        score_post, label_post = calculate_priority(
            "Post-surgery recovery care",
            "Patient discharged after surgery needs healthy meals.",
            "Healthcare",
            "medium"
        )
        # 0.25 (medium) + 0.1 (Healthcare) = 0.35 -> High under new defaults (high_threshold=0.3, no +0.2 bonus)
        self.assertAlmostEqual(score_post, 0.35)
        self.assertEqual(label_post, "High")

        score_dental, label_dental = calculate_priority(
            "Dental surgery financial aid",
            "Severe tooth infection requiring minor surgery.",
            "Healthcare",
            "low"
        )
        # 0.0 (low) + 0.1 (Healthcare) = 0.1 -> Normal (no +0.2 bonus)
        self.assertAlmostEqual(score_dental, 0.1)
        self.assertEqual(label_dental, "Normal")

        # Real critical word outside ignore phrases still gets +0.2 bonus under new defaults
        score_icu, label_icu = calculate_priority(
            "Post surgery complication",
            "Patient moved to ICU and needs emergency care.",
            "Healthcare",
            "medium"
        )
        # 0.25 + 0.2 + 0.1 = 0.55 -> High (new critical_threshold is 0.6)
        self.assertAlmostEqual(score_icu, 0.55)
        self.assertEqual(label_icu, "High")

    def test_params_argument(self):
        # Test calculate_priority with custom params
        custom_prio_params = {
            'urgency_high': 0.3,
            'critical_bonus': 0.2,
            'healthcare_bonus': 0.1,
            'critical_threshold': 0.8,
            'high_threshold': 0.3,
        }
        score, label = calculate_priority(
            "Emergency surgery", "Patient needs help.", "Healthcare", "high", params=custom_prio_params
        )
        # 0.3 + 0.2 + 0.1 = 0.6 -> High (since critical_threshold is 0.8)
        self.assertAlmostEqual(score, 0.6)
        self.assertEqual(label, "High")

        # Test match_score with custom weights
        ngo_user = User.objects.create_user(username='paramngo', password='password123', role='ngo', city='Chennai')
        ngo = NGOProfile.objects.create(
            user=ngo_user,
            ngo_name='Param NGO',
            registration_number='REG-PARAM',
            causes='Food',
            city='Chennai',
            is_verified=True,
            rating=5.0
        )
        req = HelpRequest.objects.create(
            beneficiary=self.beneficiary,
            title='Need food',
            category='Food',
            description='Need ration kit.',
            city='Chennai',
            urgency='low',
            priority=0.0
        )
        # All weight on trust (rating 5/5 = 1.0) -> score should be 1.0
        custom_match_params = {
            'category': 0.0,
            'urgency': 0.0,
            'proximity': 0.0,
            'trust': 1.0,
        }
        m_score = match_score(req, ngo, params=custom_match_params)
        self.assertAlmostEqual(m_score, 1.0)

    def test_tune_ai_helpers(self):
        # Test edge detection for priority grid search
        grid = {
            'urgency_high': [0.4, 0.5, 0.6],
            'critical_bonus': [0.0, 0.1, 0.2, 0.3],
            'critical_threshold': [0.5, 0.6, 0.7, 0.8],
            'high_threshold': [0.2, 0.3, 0.4, 0.5],
        }
        inside_params = {
            'urgency_high': 0.5,
            'critical_bonus': 0.2,
            'critical_threshold': 0.6,
            'high_threshold': 0.3,
        }
        self.assertEqual(find_edge_params(inside_params, grid), [])

        edge_params = {
            'urgency_high': 0.4,
            'critical_bonus': 0.3,
            'critical_threshold': 0.6,
            'high_threshold': 0.3,
        }
        edges = find_edge_params(edge_params, grid)
        self.assertEqual(len(edges), 2)

        # Test effective ranking weights calculation for candidate matching weights
        cand_weights = {
            'category': 0.05,
            'urgency': 0.15,
            'proximity': 0.55,
            'trust': 0.25,
        }
        eff = compute_effective_ranking_weights(cand_weights)
        self.assertAlmostEqual(eff['category'] + eff['proximity'] + eff['trust'], 1.0, places=4)
        self.assertAlmostEqual(eff['proximity'], round(0.55 / 0.85, 4))

    def test_new_defaults_vs_phase1_defaults(self):
        # With no params, calculate_priority uses the new defaults (critical_bonus=0.2, critical_threshold=0.6)
        new_score, new_label = calculate_priority(
            "Emergency ICU care", "Patient needs ICU support.", "Healthcare", "medium"
        )
        self.assertAlmostEqual(new_score, 0.55)
        self.assertEqual(new_label, "High")

        # Passing PHASE1_DEFAULTS gives the old Phase-1 behavior (critical_bonus=0.4, critical_threshold=0.7)
        old_score, old_label = calculate_priority(
            "Emergency ICU care", "Patient needs ICU support.", "Healthcare", "medium", params=PHASE1_DEFAULTS
        )
        self.assertAlmostEqual(old_score, 0.75)
        self.assertEqual(old_label, "Critical")

    def test_holdout_helpers(self):
        # Test pick_urgency_for_tier always returns valid urgency choices
        for tier in ['emergency', 'serious', 'normal']:
            urg = pick_urgency_for_tier(tier)
            self.assertIn(urg, ['low', 'medium', 'high'])

        # Test make_near_duplicate_text for all 3 difficulty groups
        sample_src = {
            'title': 'Bicycle to reach high school',
            'description': 'Student Kavitha, age 14, needs Rs 4,500 for a bicycle.',
            'category': 'Education',
            'city': 'Chennai',
            'name': 'Kavitha',
            'age': 14,
            'amount': '4,500',
            'place': 'Gandhi Nagar',
        }
        t0, d0 = make_near_duplicate_text(sample_src, 0)
        t4, d4 = make_near_duplicate_text(sample_src, 4)
        t8, d8 = make_near_duplicate_text(sample_src, 8)
        self.assertNotEqual(t0, sample_src['title'])
        self.assertNotEqual(d4, sample_src['description'])
        self.assertIn('Kavitha', t8)
        self.assertIn('Chennai', d8)

        # Test get_candidate_ngos_for_request filters by category and falls back to all
        ngo_u1 = User.objects.create_user(username='h_ngo1', password='password123', role='ngo', city='Chennai')
        ngo1 = NGOProfile.objects.create(
            user=ngo_u1, ngo_name='Food Trust', registration_number='REG-H1',
            causes='Food', city='Chennai', is_verified=True, rating=4.0
        )
        ngo_u2 = User.objects.create_user(username='h_ngo2', password='password123', role='ngo', city='Chennai')
        ngo2 = NGOProfile.objects.create(
            user=ngo_u2, ngo_name='Edu Trust', registration_number='REG-H2',
            causes='Education', city='Chennai', is_verified=True, rating=4.0
        )
        req_food = HelpRequest.objects.create(
            beneficiary=self.beneficiary, title='Food pack', category='Food',
            description='Need rations', city='Chennai', urgency='low'
        )
        req_other = HelpRequest.objects.create(
            beneficiary=self.beneficiary, title='Cane', category='Other',
            description='Need walking cane', city='Chennai', urgency='low'
        )
        self.assertEqual(get_candidate_ngos_for_request(req_food, [ngo1, ngo2]), [ngo1])
        self.assertEqual(get_candidate_ngos_for_request(req_other, [ngo1, ngo2]), [ngo1, ngo2])

    def test_label_agreement_kappa_helper(self):
        # Hand-checked 4-row example:
        # 3 agreements out of 4 -> 75.0% agreement
        # Row totals (A): Critical=2, High=1, Normal=1
        # Col totals (B): Critical=1, High=2, Normal=1
        # pe = (2/4)*(1/4) + (1/4)*(2/4) + (1/4)*(1/4) = 5/16 = 0.3125
        # kappa = (0.75 - 0.3125) / (1 - 0.3125) = 0.4375 / 0.6875 = 7/11
        labels_a = ['Critical', 'High', 'Normal', 'Critical']
        labels_b = ['Critical', 'High', 'Normal', 'High']
        total, agree_count, pct_agree, kappa, table = calculate_agreement_and_kappa(
            labels_a, labels_b, CLASSES
        )
        self.assertEqual(total, 4)
        self.assertEqual(agree_count, 3)
        self.assertAlmostEqual(pct_agree, 75.0)
        self.assertAlmostEqual(kappa, 7.0 / 11.0, places=4)
        self.assertEqual(table, [
            [1, 1, 0],
            [0, 1, 0],
            [0, 0, 1],
        ])
