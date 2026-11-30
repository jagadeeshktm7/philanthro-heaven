import csv
import os
import random
from datetime import timedelta
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.ai_engine import calculate_priority, check_duplicate, check_suspicious, get_top_matches
from core.cities import CITIES, CATEGORIES
from core.models import HelpRequest, Match, NGOProfile

User = get_user_model()

# 10 brand-new templates per category: (title, description, tier)
# tiers: 'emergency' (~10%), 'serious' (~25%), 'normal' (~65%)
HOLDOUT_TEMPLATES = {
    'Education': [
        ("Science fair project materials for {name}", "Teenager {name}, aged {age}, in {place} area of {city} needs Rs {amount} to buy circuits and charts for a district science exhibition.", "normal"),
        ("Bus pass renewal for college student", "{name} (age {age}) commutes daily from {place} in {city} and lacks Rs {amount} for this semester public transit pass.", "normal"),
        ("Braille slate and audio reader aid", "Visually challenged pupil {name}, aged {age}, in {city} ({place}) is looking for Rs {amount} to obtain tactile learning tools.", "normal"),
        ("Bicycle to reach high school", "Student {name}, age {age}, walks six kilometers each morning from {place} near {city}; Rs {amount} would cover a used bicycle.", "normal"),
        ("Hostel mess dues before final term", "{name} (age {age}) staying near {place} in {city} must clear Rs {amount} in dormitory dining charges within {days} days to keep housing.", "serious"),
        ("Dictionary and atlas set for {name}", "Primary pupil {name}, aged {age}, living in {place}, {city} requires Rs {amount} for language workbooks and reference maps.", "normal"),
        ("Admission seat confirmation deposit", "{name}, aged {age}, from {place} in {city} qualified for polytechnic diploma entry and must pay Rs {amount} within {days} days.", "serious"),
        ("Evening tutoring center fees", "Working parents in {place}, {city} seek Rs {amount} so {name} (age {age}) can attend after-school math guidance.", "normal"),
        ("Solar study lamp for evening reading", "Power cuts in {place} settlement of {city} interrupt {name} (age {age}) homework; Rs {amount} needed for a rechargeable lamp.", "normal"),
        ("Nursing college practical kit", "Trainee {name}, age {age}, at {place} campus in {city} needs Rs {amount} in {days} days for clinical uniforms and stethoscope.", "serious"),
    ],
    'Food': [
        ("Acute hunger crisis for bedridden elders", "Two frail seniors aged {age} in {place}, {city} have been trapped indoors with zero edible provisions for {days} days and need emergency food within 24 hours.", "emergency"),
        ("Midday porridge supplies for daycare", "A small daycare near {place} in {city} caring for {age}-year-old toddlers needs Rs {amount} of grains and pulses within {days} days.", "serious"),
        ("Cooking gas cylinder refill help", "Daily-wage household of {name} (age {age}) in {place}, {city} cannot afford Rs {amount} to refill their kitchen LPG cylinder this week.", "normal"),
        ("Fresh fruit basket for anemia recovery", "Pregnant resident {name}, aged {age}, in {place} ward of {city} was advised iron-rich produce costing Rs {amount}.", "normal"),
        ("Clean drinking water jars for hamlet", "Contaminated borewell in {place}, {city} left {name} (age {age}) and neighbors needing Rs {amount} for safe water cans for {days} days.", "serious"),
        ("Poultry eggs and millet for teens", "Community youth hostel in {place}, {city} seeks Rs {amount} to add protein-rich breakfast items for residents around age {age}.", "normal"),
        ("Starving infant needs immediate formula", "Newborn rescued near {place} in {city} with mother {name} (age {age}) is severely malnourished and needs emergency infant formula today.", "emergency"),
        ("Spice and grain staples for widow", "Elderly widow {name}, age {age}, living alone in {place}, {city} asks for Rs {amount} worth of wheat flour and cooking oil.", "normal"),
        ("Tiffin meals during caregiver illness", "With {name} (age {age}) hospitalized in {city}, three dependents in {place} need cooked meal packets for {days} days.", "serious"),
        ("Festival meal box for street sweepers", "Volunteer group in {place}, {city} is collecting Rs {amount} to pack wholesome lunches for sanitation workers.", "normal"),
    ],
    'Healthcare': [
        ("Severe chest trauma from highway crash", "{name}, aged {age}, was rushed to trauma ward near {place} in {city} with internal bleeding and requires emergency ICU operation within hours.", "emergency"),
        ("Snakebite antivenom needed immediately", "Farmer {name} (age {age}) from {place} outside {city} is in critical condition and urgently needs Rs {amount} for ICU antivenom vials today.", "emergency"),
        ("Pediatric asthma nebulizer machine", "Child {name}, age {age}, in {place}, {city} has worsening wheezing attacks and needs a Rs {amount} home nebulizer within {days} days.", "serious"),
        ("Cataract lens checkup for grandparent", "Retired weaver {name}, aged {age}, in {place}, {city} needs Rs {amount} for eye screening and reading spectacles.", "normal"),
        ("Physiotherapy sessions after fracture", "Recovering mason {name} (age {age}) in {place}, {city} needs Rs {amount} for four outpatient limb mobility visits.", "normal"),
        ("Dengue platelet count monitoring tests", "{name}, aged {age}, in {place}, {city} has high fever for {days} days and needs Rs {amount} for urgent lab blood panels and IV fluids.", "serious"),
        ("Orthopedic back brace for driver", "Autorickshaw driver {name} (age {age}) near {place}, {city} seeks Rs {amount} for a lumbar support belt recommended by clinic.", "normal"),
        ("Critical respiratory failure oxygen help", "Patient {name}, age {age}, in {place} clinic of {city} is gasping for breath and needs emergency ICU ventilator deposit of Rs {amount} immediately.", "emergency"),
        ("Skin allergy ointment and checkup", "{name}, aged {age}, living in {place}, {city} needs Rs {amount} for dermatology consultation and topical creams.", "normal"),
        ("Maternity delivery ward deposit", "Expectant mother {name} (age {age}) in {place}, {city} is due within {days} days and lacks Rs {amount} for safe hospital admission.", "serious"),
    ],
    'Shelter': [
        ("House swept away by flash flood", "Sudden floodwaters near {place} in {city} destroyed {name} (age {age}) home tonight; family is homeless and needs emergency shelter within 24 hours.", "emergency"),
        ("Tarpaulin sheets for cyclone hut", "Strong coastal winds tore off sheeting in {place}, {city}; {name} (age {age}) needs Rs {amount} for waterproof covers within {days} days.", "serious"),
        ("Mosquito nets and floor mats", "Seasonal workers staying near {place} in {city} need Rs {amount} for sleeping mats and insect netting.", "normal"),
        ("Bathroom door and lock installation", "Single woman {name}, age {age}, in {place}, {city} seeks Rs {amount} to fit a sturdy latch and tin door for privacy.", "normal"),
        ("Termite-damaged ceiling beam replacement", "Old ceiling beams in {place}, {city} where {name} (age {age}) lives could fail; Rs {amount} needed within {days} days for steel props.", "serious"),
        ("Solar ceiling fan for hot tin shed", "Elderly resident {name}, aged {age}, in {place} lane of {city} needs Rs {amount} for ventilation in a cramped room.", "normal"),
        ("Gas cylinder blast left family homeless", "Kitchen explosion in {place}, {city} gutted {name} (age {age}) dwelling; four people are homeless on the street and need immediate emergency lodging.", "emergency"),
        ("Drainage pipe repair outside cottage", "Stagnant rainwater pools beside {name} (age {age}) doorway in {place}, {city}; Rs {amount} needed for concrete piping.", "normal"),
        ("Night shelter beds for elderly travelers", "A small transit room in {place}, {city} needs Rs {amount} within {days} days for six folding cots and pillows.", "serious"),
        ("Whitewash and damp-proofing paint", "Damp walls in {place}, {city} cause coughing for {name} (age {age}); Rs {amount} requested for lime plastering.", "normal"),
    ],
    'Skill Development': [
        ("Carpentry hand-plane and chisel set", "Apprentice {name}, age {age}, in {place}, {city} seeks Rs {amount} for basic woodworking tools to take local orders.", "normal"),
        ("Beautician and salon starter kit", "{name} (age {age}) in {place}, {city} completed a parlor certificate and needs Rs {amount} for scissors, dryer, and skincare stock.", "normal"),
        ("Plumbing toolkit for daily earner", "Helper {name}, aged {age}, from {place}, {city} needs Rs {amount} for pipe wrenches and cutter to work independently.", "normal"),
        ("Commercial driving license test fee", "{name}, age {age}, in {place}, {city} has a truck-helper job offer if Rs {amount} license fee is paid within {days} days.", "serious"),
        ("Bakery oven for home food stall", "Self-help member {name} (age {age}) in {place}, {city} wants Rs {amount} for a small electric oven to sell buns locally.", "normal"),
        ("Solar panel installer workshop fee", "Youth {name}, aged {age}, in {place}, {city} seeks Rs {amount} to join a four-week rooftop solar technician course.", "normal"),
        ("Pottery wheel motor upgrade", "Village potter {name} (age {age}) near {place}, {city} needs Rs {amount} for a foot-pedal motor to double clay output.", "normal"),
        ("Tailoring embroidery attachment fee", "Home seamstress {name}, age {age}, in {place}, {city} needs Rs {amount} within {days} days to buy a zigzag attachment for bulk school orders.", "serious"),
        ("Accounting spreadsheet class for {name}", "Commerce graduate {name} (age {age}) in {place}, {city} requests Rs {amount} for a short bookkeeping software course.", "normal"),
        ("Bicycle puncture and air pump kit", "Migrant worker {name}, aged {age}, in {place}, {city} seeks Rs {amount} to start a roadside cycle repair stand.", "normal"),
    ],
    'Other': [
        ("Crutches for injured construction worker", "{name}, age {age}, in {place}, {city} fractured an ankle and needs Rs {amount} for aluminum underarm crutches.", "normal"),
        ("Lost ration card affidavit and travel", "Displaced elder {name} (age {age}) in {place}, {city} needs Rs {amount} within {days} days for legal notary stamps and local bus fare.", "serious"),
        ("Waterproof schoolbag and raincoat", "Heavy rain in {place}, {city} soaks {name} (age {age}) belongings; Rs {amount} needed for rain gear.", "normal"),
        ("Walking cane with rubber grip", "Senior citizen {name}, aged {age}, in {place}, {city} asks for Rs {amount} to replace a worn wooden walking stick.", "normal"),
        ("Emergency ambulance transfer charges", "Bedbound patient {name} (age {age}) in {place}, {city} must be shifted to a referral center within {days} days; Rs {amount} needed for van hire.", "serious"),
        ("Rechargeable torchlights for night watch", "Unlit alley in {place} settlement of {city} lacks streetlights; {name} (age {age}) requests Rs {amount} for four LED torches.", "normal"),
        ("Birth certificate court fee support", "Orphaned youth {name}, age {age}, in {place}, {city} needs Rs {amount} for municipality registration paperwork.", "normal"),
        ("Sewing scissors and measuring tapes", "Community volunteers in {place}, {city} seek Rs {amount} for cloth-cutting supplies to mend donated garments.", "normal"),
        ("Urgent rescue transport from flood zone", "Stranded elderly couple including {name} (age {age}) in {place}, {city} need Rs {amount} immediately for boat evacuation before river rises tonight.", "emergency"),
        ("Mosquito repellent coils and soap", "Families in {place}, {city} request Rs {amount} for hygiene kits and basic cleaning supplies.", "normal"),
    ],
}

NAMES = [
    "Kavitha", "Mohan", "Lakshmi", "Senthil", "Nandini", "Prakash",
    "Revathi", "Bala", "Geetha", "Harish", "Saranya", "Vignesh",
    "Uma", "Dinesh", "Padma", "Rajesh"
]
AGES = [4, 9, 14, 19, 27, 35, 42, 54, 66, 73]
AMOUNTS = ["1,200", "2,800", "4,500", "6,200", "8,900", "12,500", "18,000"]
DAY_COUNTS = [2, 3, 4, 5, 6]
PLACES = [
    "Gandhi Nagar", "Bazaar Road", "Lake View", "Station Colony",
    "Temple Street", "Market Ward", "River Bank", "East Extension"
]


def pick_urgency_for_tier(tier):
    """Choose low, medium, or high urgency realistically for the given need tier."""
    if tier == 'emergency':
        return random.choices(['high', 'medium', 'low'], weights=[70, 20, 10])[0]
    if tier == 'serious':
        return random.choices(['medium', 'high', 'low'], weights=[60, 25, 15])[0]
    return random.choices(['low', 'medium', 'high'], weights=[60, 25, 15])[0]


def make_near_duplicate_text(src, group_index):
    """Create a near-duplicate title and description in one of 3 difficulty groups."""
    if group_index < 4:
        # Group 1: a few words changed
        new_title = src['title'] + " - please help"
        new_desc = src['description'].replace("needs", "requires").replace("seeks", "requests")
    elif group_index < 8:
        # Group 2: reworded with synonyms
        new_title = "Request: " + src['title'].replace("help", "aid").replace("support", "help")
        new_desc = (
            src['description']
            .replace("needs", "requires")
            .replace("asks for", "requests")
            .replace("lacks", "does not have")
            .replace("elderly", "senior")
            .replace("Elderly", "Senior")
            .replace("within", "inside")
        )
    else:
        # Group 3: many words changed while keeping the same meaning
        new_title = f"Repeated {src['category'].lower()} appeal for {src['name']} at {src['place']}"
        new_desc = (
            f"Following up for {src['name']} (age {src['age']}) near {src['place']}, {src['city']}: "
            f"the exact same {src['category'].lower()} expense of Rs {src['amount']} is still uncovered."
        )
    return new_title, new_desc


def fill_template(title_tmpl, desc_tmpl, city, exclude_name=None):
    """Fill template placeholders with fresh details and return (title, description, details_dict)."""
    name = random.choice(NAMES)
    if exclude_name and name == exclude_name:
        name = random.choice([n for n in NAMES if n != exclude_name])
    details = {
        'name': name,
        'age': random.choice(AGES),
        'amount': random.choice(AMOUNTS),
        'days': random.choice(DAY_COUNTS),
        'place': random.choice(PLACES),
        'city': city,
    }
    return title_tmpl.format(**details), desc_tmpl.format(**details), details


def pick_templates_by_tier(templates_by_cat):
    """Group all (category, title, desc, tier) templates by tier."""
    by_tier = {'emergency': [], 'serious': [], 'normal': []}
    for cat, t_list in templates_by_cat.items():
        for title_tmpl, desc_tmpl, tier in t_list:
            by_tier[tier].append((cat, title_tmpl, desc_tmpl, tier))
    return by_tier


class Command(BaseCommand):
    help = 'Seed an independent holdout test set (25 holdout users and ~125 requests) without touching demo or labeled data.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete only holdout users, their requests, their Match rows, and the two holdout CSV files, then recreate them.',
        )

    def handle(self, *args, **options):
        random.seed(2026)

        dataset_dir = os.path.join(settings.BASE_DIR, 'dataset')
        os.makedirs(dataset_dir, exist_ok=True)
        to_label_path = os.path.join(dataset_dir, 'holdout_to_label.csv')
        sys_out_path = os.path.join(dataset_dir, 'holdout_system_output.csv')

        existing_holdout_users = User.objects.filter(username__startswith='holdout_user_')
        if existing_holdout_users.exists():
            if not options['reset']:
                self.stdout.write(self.style.WARNING(
                    "Holdout users already exist. Stopping without changes. Run with --reset to recreate only holdout data."
                ))
                return

            # Delete ONLY holdout users, their requests, their Match rows, and the two holdout CSV files
            holdout_reqs = HelpRequest.objects.filter(beneficiary__in=existing_holdout_users)
            Match.objects.filter(request__in=holdout_reqs).delete()
            holdout_reqs.delete()
            existing_holdout_users.delete()
            for csv_path in [to_label_path, sys_out_path]:
                if os.path.exists(csv_path):
                    os.remove(csv_path)
            self.stdout.write("Deleted old holdout users, requests, matches, and holdout CSV files.")

        verified_ngos = list(NGOProfile.objects.filter(is_verified=True))
        if not verified_ngos:
            self.stdout.write(self.style.ERROR("No verified NGOs found. Cannot seed holdout requests."))
            return

        # Create 25 new beneficiary users (holdout_user_1 ... holdout_user_25)
        holdout_users = []
        for i in range(1, 26):
            username = f"holdout_user_{i}"
            user = User.objects.create_user(
                username=username,
                email=f"{username}@example.com",
                password="password123",
                role="beneficiary",
            )
            holdout_users.append(user)

        city_names = list(CITIES.keys())
        category_names = [c[0] for c in CATEGORIES]
        by_tier = pick_templates_by_tier(HOLDOUT_TEMPLATES)
        now = timezone.now()

        # Reserve 6 users for suspicious bursts and keep their burst windows isolated
        burst_users = holdout_users[:6]
        regular_users = holdout_users[6:]

        raw_requests = []
        used_texts = set()

        # 1) Create 81 base requests (9 emergency, 20 serious, 52 normal)
        base_tier_plan = (['emergency'] * 9) + (['serious'] * 20) + (['normal'] * 52)
        random.shuffle(base_tier_plan)

        # Track request timestamps per regular user so we don't create accidental bursts
        user_timestamps = {u.id: [] for u in holdout_users}

        for tier in base_tier_plan:
            pool = by_tier[tier]
            cat, title_tmpl, desc_tmpl, _ = random.choice(pool)
            city = random.choice(city_names)
            title, desc, details = fill_template(title_tmpl, desc_tmpl, city)

            # Ensure unique title and description
            while (title + " | " + desc) in used_texts:
                cat, title_tmpl, desc_tmpl, _ = random.choice(pool)
                city = random.choice(city_names)
                title, desc, details = fill_template(title_tmpl, desc_tmpl, city)
            used_texts.add(title + " | " + desc)

            user = random.choice(regular_users)
            # Pick a timestamp in the last 60 days at least 3 days away from this user's other requests
            req_date = now - timedelta(days=random.uniform(9, 59))
            for _ in range(30):
                candidate_date = now - timedelta(days=random.uniform(9, 59))
                too_close = any(abs((candidate_date - t).total_seconds()) < 3 * 86400 for t in user_timestamps[user.id])
                if not too_close:
                    req_date = candidate_date
                    break
            user_timestamps[user.id].append(req_date)

            raw_requests.append({
                'beneficiary': user,
                'title': title,
                'description': desc,
                'category': cat,
                'city': city,
                'urgency': pick_urgency_for_tier(tier),
                'tier': tier,
                'template_title': title_tmpl,
                'name': details['name'],
                'age': details['age'],
                'amount': details['amount'],
                'place': details['place'],
                'created_at': req_date,
                'is_duplicate_truth': 0,
                'is_suspicious_truth': 0,
                'is_hard_negative': 0,
            })

        # 2) Plant 12 near-duplicates (4 few words changed, 4 synonyms, 4 many words changed)
        # Pick 12 distinct base requests as sources
        dup_sources = random.sample(raw_requests, 12)
        for idx, src in enumerate(dup_sources):
            later_date = src['created_at'] + timedelta(days=random.randint(1, 8))
            if later_date > now:
                later_date = now - timedelta(hours=random.randint(1, 12))

            new_title, new_desc = make_near_duplicate_text(src, idx)
            used_texts.add(new_title + " | " + new_desc)

            raw_requests.append({
                'beneficiary': src['beneficiary'],
                'title': new_title,
                'description': new_desc,
                'category': src['category'],
                'city': src['city'],
                'urgency': src['urgency'],
                'tier': src['tier'],
                'template_title': src['template_title'],
                'name': src['name'],
                'age': src['age'],
                'amount': src['amount'],
                'place': src['place'],
                'created_at': later_date,
                'is_duplicate_truth': 1,
                'is_suspicious_truth': 0,
                'is_hard_negative': 0,
            })

        # 3) Plant 8 hard negatives (same user and category, really different need)
        used_source_ids = set(id(s) for s in dup_sources)
        remaining_base = [r for r in raw_requests if r['is_duplicate_truth'] == 0 and id(r) not in used_source_ids]
        hard_neg_sources = random.sample(remaining_base, 8)
        for src in hard_neg_sources:
            later_date = src['created_at'] + timedelta(days=random.randint(1, 8))
            if later_date > now:
                later_date = now - timedelta(hours=random.randint(1, 12))

            # Pick a truly different template from the same category
            alt_options = [t for t in HOLDOUT_TEMPLATES[src['category']] if t[0] != src['template_title']]
            alt_title_tmpl, alt_desc_tmpl, alt_tier = random.choice(alt_options)
            new_title, new_desc, details = fill_template(
                alt_title_tmpl, alt_desc_tmpl, src['city'], exclude_name=src['name']
            )
            while (new_title + " | " + new_desc) in used_texts:
                alt_title_tmpl, alt_desc_tmpl, alt_tier = random.choice(alt_options)
                new_title, new_desc, details = fill_template(
                    alt_title_tmpl, alt_desc_tmpl, src['city'], exclude_name=src['name']
                )
            used_texts.add(new_title + " | " + new_desc)

            raw_requests.append({
                'beneficiary': src['beneficiary'],
                'title': new_title,
                'description': new_desc,
                'category': src['category'],
                'city': src['city'],
                'urgency': pick_urgency_for_tier(alt_tier),
                'tier': alt_tier,
                'template_title': alt_title_tmpl,
                'name': details['name'],
                'age': details['age'],
                'amount': details['amount'],
                'place': details['place'],
                'created_at': later_date,
                'is_duplicate_truth': 0,
                'is_suspicious_truth': 0,
                'is_hard_negative': 1,
            })

        # 4) Plant 6 suspicious bursts (each burst user sends 4 requests within 24 hours, different needs)
        # Mix tiers across the 24 burst requests: 2 emergency, 6 serious, 16 normal
        burst_tiers = (['emergency'] * 2) + (['serious'] * 6) + (['normal'] * 16)
        random.shuffle(burst_tiers)
        burst_tier_idx = 0

        for b_user in burst_users:
            burst_start = now - timedelta(days=random.randint(5, 50))
            burst_cats = random.sample(category_names, 4)
            for s_i in range(4):
                req_time = burst_start + timedelta(minutes=s_i * 25)
                cat = burst_cats[s_i]
                target_tier = burst_tiers[burst_tier_idx]
                burst_tier_idx += 1

                cat_matches = [t for t in HOLDOUT_TEMPLATES[cat] if t[2] == target_tier]
                if not cat_matches:
                    cat_matches = HOLDOUT_TEMPLATES[cat]
                st_title_tmpl, st_desc_tmpl, st_tier = random.choice(cat_matches)
                city = random.choice(city_names)
                new_title, new_desc, details = fill_template(st_title_tmpl, st_desc_tmpl, city)
                while (new_title + " | " + new_desc) in used_texts:
                    st_title_tmpl, st_desc_tmpl, st_tier = random.choice(HOLDOUT_TEMPLATES[cat])
                    city = random.choice(city_names)
                    new_title, new_desc, details = fill_template(st_title_tmpl, st_desc_tmpl, city)
                used_texts.add(new_title + " | " + new_desc)

                # check_suspicious triggers when >= 3 prior requests exist in the last 24h (4th request)
                is_susp_truth = 1 if s_i >= 3 else 0

                raw_requests.append({
                    'beneficiary': b_user,
                    'title': new_title,
                    'description': new_desc,
                    'category': cat,
                    'city': city,
                    'urgency': pick_urgency_for_tier(st_tier),
                    'tier': st_tier,
                    'template_title': st_title_tmpl,
                    'name': details['name'],
                    'age': details['age'],
                    'amount': details['amount'],
                    'place': details['place'],
                    'created_at': req_time,
                    'is_duplicate_truth': 0,
                    'is_suspicious_truth': is_susp_truth,
                    'is_hard_negative': 0,
                })

        # Create requests oldest first so duplicate and suspicious checks work chronologically
        raw_requests.sort(key=lambda x: x['created_at'])

        to_label_rows = []
        sys_out_rows = []
        priority_counts = {'Critical': 0, 'High': 0, 'Normal': 0}
        tier_counts = {'emergency': 0, 'serious': 0, 'normal': 0}
        distinct_descriptions = set()

        for meta in raw_requests:
            help_req = HelpRequest.objects.create(
                beneficiary=meta['beneficiary'],
                title=meta['title'],
                category=meta['category'],
                description=meta['description'],
                city=meta['city'],
                urgency=meta['urgency'],
            )
            # Set created_at via .update() because auto_now_add blocks setting it on create
            HelpRequest.objects.filter(id=help_req.id).update(created_at=meta['created_at'])
            help_req.refresh_from_db()

            # Run AI engine exactly like the request view
            score, label = calculate_priority(
                help_req.title, help_req.description, help_req.category, help_req.urgency
            )
            help_req.priority = score
            help_req.priority_label = label
            help_req.save()

            help_req.is_duplicate = check_duplicate(help_req)
            help_req.is_suspicious = check_suspicious(help_req)
            help_req.save()

            top_ngos = get_top_matches(help_req, how_many=3)
            for rank, (ngo, m_score) in enumerate(top_ngos, start=1):
                Match.objects.create(
                    request=help_req,
                    ngo=ngo,
                    score=m_score,
                    rank=rank,
                )

            top_ngo_name = top_ngos[0][0].ngo_name if top_ngos else 'None'
            priority_counts[label] += 1
            tier_counts[meta['tier']] += 1
            distinct_descriptions.add(help_req.description)

            to_label_rows.append({
                'id': help_req.id,
                'title': help_req.title,
                'description': help_req.description,
                'category': help_req.category,
                'city': help_req.city,
                'urgency': help_req.urgency,
                'true_priority': '',
                'true_best_ngo': '',
            })

            sys_out_rows.append({
                'id': help_req.id,
                'system_priority': help_req.priority_label,
                'system_top_ngo': top_ngo_name,
                'system_is_duplicate': 1 if help_req.is_duplicate else 0,
                'system_is_suspicious': 1 if help_req.is_suspicious else 0,
                'is_duplicate_truth': meta['is_duplicate_truth'],
                'is_suspicious_truth': meta['is_suspicious_truth'],
            })

        # Write dataset/holdout_to_label.csv (no system output)
        with open(to_label_path, 'w', encoding='utf-8', newline='') as f1:
            fields1 = ['id', 'title', 'description', 'category', 'city', 'urgency', 'true_priority', 'true_best_ngo']
            w1 = csv.DictWriter(f1, fieldnames=fields1)
            w1.writeheader()
            w1.writerows(to_label_rows)

        # Write dataset/holdout_system_output.csv
        with open(sys_out_path, 'w', encoding='utf-8', newline='') as f2:
            fields2 = [
                'id', 'system_priority', 'system_top_ngo',
                'system_is_duplicate', 'system_is_suspicious',
                'is_duplicate_truth', 'is_suspicious_truth',
            ]
            w2 = csv.DictWriter(f2, fieldnames=fields2)
            w2.writeheader()
            w2.writerows(sys_out_rows)

        dup_planted = sum(1 for r in raw_requests if r['is_duplicate_truth'] == 1)
        hard_neg_planted = sum(1 for r in raw_requests if r['is_hard_negative'] == 1)
        susp_truth_planted = sum(1 for r in raw_requests if r['is_suspicious_truth'] == 1)

        self.stdout.write(self.style.SUCCESS("\n--- HOLDOUT SEEDING COMPLETED ---"))
        self.stdout.write(f"Holdout users created: {len(holdout_users)}")
        self.stdout.write(f"Verified NGOs reused: {len(verified_ngos)}")
        self.stdout.write(f"Total requests: {len(raw_requests)}")
        self.stdout.write(f"Distinct descriptions: {len(distinct_descriptions)}")
        self.stdout.write(
            f"Realistic mix (tiers): emergency={tier_counts['emergency']}, "
            f"serious={tier_counts['serious']}, normal={tier_counts['normal']}"
        )
        self.stdout.write(
            f"System priority counts: Critical={priority_counts['Critical']}, "
            f"High={priority_counts['High']}, Normal={priority_counts['Normal']}"
        )
        self.stdout.write(
            f"Planted counts: near-duplicates={dup_planted} (4 few-word, 4 synonym, 4 many-word), "
            f"hard-negatives={hard_neg_planted}, suspicious-bursts=6 ({susp_truth_planted} flagged rows)"
        )
        self.stdout.write(f"Saved: {to_label_path}")
        self.stdout.write(f"Saved: {sys_out_path}\n")
