import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from app.ai_agent import evaluate_verification_answers, generate_verification_questions
from app.database import get_db, utc_now_iso
from app.forensics import generate_synthetic_item_image
from app.matcher import compute_match_scores
from app.workflow import log_agent_event


def _iso_hours_ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def seed_database_if_empty() -> None:
    """Populate realistic multi-tenant SaaS workspaces, items, images, and initial matches."""
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM organizations").fetchone()[0]
        if count > 0:
            return

    now = utc_now_iso()

    orgs = [
        {
            "id": "org_metro",
            "name": "MetroFlow Transit Network",
            "slug": "metroflow",
            "sector": "Public Transit & Rail",
            "description": "Corridor-aware lost & found across 18 subway & commuter stations.",
            "center_lat": 37.7795,
            "center_lng": -122.4140,
            "corridor_radius_km": 6.5,
            "safe_zones": [
                {
                    "id": "z_central",
                    "name": "Central Station Custody Desk (Gate B)",
                    "lat": 37.7765,
                    "lng": -122.4172,
                    "hours": "06:00 - 23:00",
                    "instructions": "Present 6-digit Custody Token at Window 2.",
                },
                {
                    "id": "z_northgate",
                    "name": "Northgate Concourse Security Kiosk",
                    "lat": 37.7892,
                    "lng": -122.4058,
                    "hours": "24/7 Staffed",
                    "instructions": "Meet beside Station Supervisor Booth.",
                },
                {
                    "id": "z_riverside",
                    "name": "Riverside Hub Smart Locker Bay",
                    "lat": 37.7712,
                    "lng": -122.3985,
                    "hours": "05:30 - 00:00",
                    "instructions": "Enter custody code on Locker Terminal A.",
                },
            ],
        },
        {
            "id": "org_campus",
            "name": "Apex University Campus",
            "slug": "apex-uni",
            "sector": "Higher Education Campus",
            "description": "Student & faculty recovery across libraries, labs, and dorm quads.",
            "center_lat": 37.8719,
            "center_lng": -122.2585,
            "corridor_radius_km": 2.5,
            "safe_zones": [
                {
                    "id": "z_library",
                    "name": "Main Library Circulation Desk",
                    "lat": 37.8722,
                    "lng": -122.2595,
                    "hours": "08:00 - 22:00",
                    "instructions": "Show student/staff email + custody token.",
                },
                {
                    "id": "z_union",
                    "name": "Student Union Safety Office",
                    "lat": 37.8692,
                    "lng": -122.2598,
                    "hours": "24/7 Campus Dispatch",
                    "instructions": "Verify code with front desk officer.",
                },
            ],
        },
        {
            "id": "org_airport",
            "name": "SkyHub International Airport",
            "slug": "skyhub-air",
            "sector": "Aviation & Terminals",
            "description": "High-trust terminal, gate, and TSA checkpoint item recovery.",
            "center_lat": 37.6213,
            "center_lng": -122.3790,
            "corridor_radius_km": 3.5,
            "safe_zones": [
                {
                    "id": "z_t1",
                    "name": "Terminal 1 Baggage & Custody Office",
                    "lat": 37.6195,
                    "lng": -122.3820,
                    "hours": "24/7",
                    "instructions": "Arrivals Level, Door 4 Security Counter.",
                },
                {
                    "id": "z_t2",
                    "name": "Terminal 2 Concierge Lost & Found",
                    "lat": 37.6231,
                    "lng": -122.3755,
                    "hours": "05:00 - 23:30",
                    "instructions": "Gate C1 Mezzanine Custody Desk.",
                },
            ],
        },
    ]

    with get_db() as conn:
        for o in orgs:
            conn.execute(
                """
                INSERT INTO organizations (id, name, slug, sector, description, center_lat, center_lng, corridor_radius_km, safe_zones_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    o["id"],
                    o["name"],
                    o["slug"],
                    o["sector"],
                    o["description"],
                    o["center_lat"],
                    o["center_lng"],
                    o["corridor_radius_km"],
                    json.dumps(o["safe_zones"]),
                    now,
                ),
            )

        # Seed demo users
        users = [
            ("usr_judge", "judge@hackathon.dev", "Hackathon Evaluator", "admin", "org_metro"),
            ("usr_alex", "alex.chen@demo.edu", "Alex Chen", "member", "org_metro"),
            ("usr_maya", "maya.patel@transit.org", "Maya Patel (Finder)", "member", "org_metro"),
        ]
        for uid, email, name, role, oid in users:
            conn.execute(
                "INSERT INTO users (id, email, name, role, org_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (uid, email, name, role, oid, now),
            )

    # Generate crisp synthetic PNGs + Blind-Vault redacted images
    img_specs = [
        ("seed_lost_sony.png", "headphones", (28, 30, 36), (242, 202, 42), "SONY XM5", False),
        ("seed_found_sony.png", "headphones", (26, 28, 34), (244, 204, 46), "FOUND AUDIO", True),
        ("seed_found_bose.png", "headphones", (30, 32, 38), (210, 42, 46), "FOUND BOSE", True),
        ("seed_lost_pack.png", "backpack", (184, 28, 46), (140, 22, 38), "CRIMSON PACK", False),
        ("seed_found_pack.png", "backpack", (196, 32, 48), (150, 26, 40), "FOUND BAG", True),
        ("seed_lost_wallet.png", "wallet", (26, 48, 98), (195, 165, 110), "NAVY WALLET", False),
        ("seed_found_wallet.png", "wallet", (30, 54, 108), (205, 175, 120), "FOUND WALLET", True),
        ("seed_found_laptop.png", "laptop", (188, 194, 204), (56, 189, 248), "FOUND LAPTOP", True),
        ("seed_lost_watch.png", "watch", (36, 42, 52), (235, 118, 34), "ORANGE STRAP", False),
        ("seed_found_watch.png", "watch", (34, 40, 50), (232, 112, 30), "FOUND WATCH", True),
    ]
    imgs: Dict[str, Dict[str, Any]] = {}
    for fname, shape, p_rgb, a_rgb, badge, redact in img_specs:
        imgs[fname] = generate_synthetic_item_image(
            fname, shape, p_rgb, a_rgb, badge_text=badge, make_redacted=redact
        )

    seed_items = [
        {
            "id": "it_lost_sony",
            "org_id": "org_metro",
            "reporter_email": "alex.chen@demo.edu",
            "reporter_name": "Alex Chen",
            "kind": "lost",
            "title": "Sony WH-1000XM5 Matte Black Headphones",
            "category": "headphones",
            "description": "Wireless ANC headphones left on train seat after morning commute. Has a small yellow sticker and my initials inside.",
            "brand": "Sony",
            "primary_color": "black",
            "secondary_color": "yellow",
            "distinguishing_marks": "Yellow lightning sticker on left cup; initials A.C. inside band",
            "hidden_forensic_notes": "",
            "location_name": "Central Station Platform 2",
            "zone_id": "z_central",
            "lat": 37.7765,
            "lng": -122.4172,
            "event_time": _iso_hours_ago(5.5),
            "time_uncertainty_hours": 1.5,
            "img": imgs["seed_lost_sony.png"],
        },
        {
            "id": "it_found_sony",
            "org_id": "org_metro",
            "reporter_email": "maya.patel@transit.org",
            "reporter_name": "Maya Patel",
            "kind": "found",
            "title": "Black Wireless Over-Ear Headphones",
            "category": "headphones",
            "description": "Found under seat on northbound train car #4 arriving at Northgate.",
            "brand": "Sony",
            "primary_color": "black",
            "secondary_color": "yellow",
            "distinguishing_marks": "Yellow lightning bolt sticker on left earcup; soft gray fabric pouch",
            "hidden_forensic_notes": "Yellow lightning sticker on left earcup; engraved initials A.C. inside headband; charcoal gray fabric pouch",
            "location_name": "Northgate Train Car #4",
            "zone_id": "z_northgate",
            "lat": 37.7885,
            "lng": -122.4064,
            "event_time": _iso_hours_ago(3.2),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_sony.png"],
        },
        {
            "id": "it_found_bose_decoy",
            "org_id": "org_metro",
            "reporter_email": "maya.patel@transit.org",
            "reporter_name": "Maya Patel",
            "kind": "found",
            "title": "Black Bose QuietComfort Headphones",
            "category": "headphones",
            "description": "Found on cafe table near Central Station concourse.",
            "brand": "Bose",
            "primary_color": "black",
            "secondary_color": "red",
            "distinguishing_marks": "Red maple leaf decal on right earcup",
            "hidden_forensic_notes": "Red maple leaf sticker on right cup; hard navy zipper case; USB-C green cable inside",
            "location_name": "Central Station Concourse Cafe",
            "zone_id": "z_central",
            "lat": 37.7768,
            "lng": -122.4168,
            "event_time": _iso_hours_ago(3.0),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_bose.png"],
        },
        {
            "id": "it_lost_pack",
            "org_id": "org_metro",
            "reporter_email": "judge@hackathon.dev",
            "reporter_name": "Hackathon Evaluator",
            "kind": "lost",
            "title": "Crimson JanSport Daypack",
            "category": "backpack",
            "description": "Lost my crimson red backpack near Riverside Hub with silver zipper and a space patch.",
            "brand": "JanSport",
            "primary_color": "crimson",
            "secondary_color": "silver",
            "distinguishing_marks": "NASA space patch on front pocket; green notebook inside",
            "hidden_forensic_notes": "",
            "location_name": "Riverside Hub Turnstile",
            "zone_id": "z_riverside",
            "lat": 37.7712,
            "lng": -122.3985,
            "event_time": _iso_hours_ago(7.0),
            "time_uncertainty_hours": 2.0,
            "img": imgs["seed_lost_pack.png"],
        },
        {
            "id": "it_found_pack",
            "org_id": "org_metro",
            "reporter_email": "maya.patel@transit.org",
            "reporter_name": "Maya Patel",
            "kind": "found",
            "title": "Red Rucksack / Bookbag",
            "category": "backpack",
            "description": "Turned in at Central Station locker bay with embroidered patch and silver zipper.",
            "brand": "JanSport",
            "primary_color": "red",
            "secondary_color": "silver",
            "distinguishing_marks": "NASA embroidered badge on front pocket",
            "hidden_forensic_notes": "NASA space patch on front pocket; green spiral notebook and ThinkPad charger inside",
            "location_name": "Central Station Locker Bay",
            "zone_id": "z_central",
            "lat": 37.7762,
            "lng": -122.4170,
            "event_time": _iso_hours_ago(4.5),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_pack.png"],
        },
        {
            "id": "it_lost_wallet",
            "org_id": "org_campus",
            "reporter_email": "alex.chen@demo.edu",
            "reporter_name": "Alex Chen",
            "kind": "lost",
            "title": "Navy Leather Cardholder Wallet",
            "category": "wallet",
            "description": "Slim indigo leather wallet dropped outside Main Library steps.",
            "brand": "Bellroy",
            "primary_color": "navy",
            "secondary_color": "tan",
            "distinguishing_marks": "Tan suede inner lining; student ID card",
            "hidden_forensic_notes": "",
            "location_name": "Main Library Steps",
            "zone_id": "z_library",
            "lat": 37.8722,
            "lng": -122.2595,
            "event_time": _iso_hours_ago(8.0),
            "time_uncertainty_hours": 2.0,
            "img": imgs["seed_lost_wallet.png"],
        },
        {
            "id": "it_found_wallet",
            "org_id": "org_campus",
            "reporter_email": "campus.desk@demo.edu",
            "reporter_name": "Campus Security",
            "kind": "found",
            "title": "Blue Leather Billfold Wallet",
            "category": "wallet",
            "description": "Picked up near Library walkway bench.",
            "brand": "Bellroy",
            "primary_color": "blue",
            "secondary_color": "tan",
            "distinguishing_marks": "Tan inner pocket lining",
            "hidden_forensic_notes": "Tan suede lining; library coffee punch card and brass lucky coin inside zip slot",
            "location_name": "Library Walkway Bench",
            "zone_id": "z_library",
            "lat": 37.8718,
            "lng": -122.2591,
            "event_time": _iso_hours_ago(5.0),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_wallet.png"],
        },
        {
            "id": "it_found_laptop",
            "org_id": "org_campus",
            "reporter_email": "campus.desk@demo.edu",
            "reporter_name": "Campus Security",
            "kind": "found",
            "title": "Silver MacBook Pro 14-inch",
            "category": "laptop",
            "description": "Left plugged in at Student Union Room 204.",
            "brand": "Apple",
            "primary_color": "silver",
            "secondary_color": "blue",
            "distinguishing_marks": "Geometric cyan triangle sticker on top right lid",
            "hidden_forensic_notes": "Cyan triangle sticker on top right corner; lockscreen shows golden retriever dog; serial ends in 8K4P",
            "location_name": "Student Union Room 204",
            "zone_id": "z_union",
            "lat": 37.8692,
            "lng": -122.2598,
            "event_time": _iso_hours_ago(2.0),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_laptop.png"],
        },
        {
            "id": "it_lost_watch",
            "org_id": "org_airport",
            "reporter_email": "judge@hackathon.dev",
            "reporter_name": "Hackathon Evaluator",
            "kind": "lost",
            "title": "Titanium Smartwatch with Orange Band",
            "category": "watch",
            "description": "Removed during security screening at Terminal 1.",
            "brand": "Garmin",
            "primary_color": "gray",
            "secondary_color": "orange",
            "distinguishing_marks": "Scuff on top bezel; burnt orange sport loop",
            "hidden_forensic_notes": "",
            "location_name": "Terminal 1 Security Lane 3",
            "zone_id": "z_t1",
            "lat": 37.6195,
            "lng": -122.3820,
            "event_time": _iso_hours_ago(6.0),
            "time_uncertainty_hours": 1.5,
            "img": imgs["seed_lost_watch.png"],
        },
        {
            "id": "it_found_watch",
            "org_id": "org_airport",
            "reporter_email": "skyhub.ops@airport.org",
            "reporter_name": "SkyHub TSA Desk",
            "kind": "found",
            "title": "Charcoal Smartwatch with Orange Strap",
            "category": "watch",
            "description": "Recovered from TSA bin #14 at Terminal 1.",
            "brand": "Garmin",
            "primary_color": "black",
            "secondary_color": "orange",
            "distinguishing_marks": "Minor bezel scuff at 12 o'clock; orange sport strap",
            "hidden_forensic_notes": "Scuff at 12 o'clock bezel; marathon pace watchface; serial suffix 992T on backplate",
            "location_name": "Terminal 1 TSA Checkpoint",
            "zone_id": "z_t1",
            "lat": 37.6197,
            "lng": -122.3818,
            "event_time": _iso_hours_ago(4.8),
            "time_uncertainty_hours": 1.0,
            "img": imgs["seed_found_watch.png"],
        },
    ]

    with get_db() as conn:
        for it in seed_items:
            img_info = it["img"]
            ai_json = {
                "engine": "hybrid-forensic-local",
                "detected_category": it["category"],
                "brand_guess": it["brand"],
                "colors": img_info["dominant_colors"],
                "semantic_keywords": [
                    it["category"],
                    it["brand"].lower(),
                    it["primary_color"],
                    it["secondary_color"],
                ],
                "summary": f"Indexed {it['title']} into Blind-Vault forensic graph.",
            }
            conn.execute(
                """
                INSERT INTO items (
                    id, org_id, reporter_email, reporter_name, kind, title, category,
                    description, brand, primary_color, secondary_color, distinguishing_marks,
                    hidden_forensic_notes, location_name, zone_id, lat, lng, event_time,
                    time_uncertainty_hours, image_filename, redacted_image_filename, dhash,
                    color_hist_json, ai_forensics_json, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    it["id"],
                    it["org_id"],
                    it["reporter_email"],
                    it["reporter_name"],
                    it["kind"],
                    it["title"],
                    it["category"],
                    it["description"],
                    it["brand"],
                    it["primary_color"],
                    it["secondary_color"],
                    it["distinguishing_marks"],
                    it["hidden_forensic_notes"],
                    it["location_name"],
                    it["zone_id"],
                    it["lat"],
                    it["lng"],
                    it["event_time"],
                    it["time_uncertainty_hours"],
                    img_info["image_filename"],
                    img_info["redacted_image_filename"],
                    img_info["dhash"],
                    json.dumps(img_info["color_hist"]),
                    json.dumps(ai_json),
                    now,
                ),
            )

    # Pre-compute deterministic matches on seeded pairs so dashboard opens rich and live
    seed_pairs = [
        ("org_metro", 6.5, "it_lost_sony", "it_found_sony"),
        ("org_metro", 6.5, "it_lost_pack", "it_found_pack"),
        ("org_campus", 2.5, "it_lost_wallet", "it_found_wallet"),
        ("org_airport", 3.5, "it_lost_watch", "it_found_watch"),
    ]
    item_lookup = {it["id"]: it for it in seed_items}
    for org_id, radius, lid, fid in seed_pairs:
        l_dict = {
            **item_lookup[lid],
            "dhash": item_lookup[lid]["img"]["dhash"],
            "color_hist_json": json.dumps(item_lookup[lid]["img"]["color_hist"]),
        }
        f_dict = {
            **item_lookup[fid],
            "dhash": item_lookup[fid]["img"]["dhash"],
            "color_hist_json": json.dumps(item_lookup[fid]["img"]["color_hist"]),
        }
        sc = compute_match_scores(l_dict, f_dict, corridor_radius_km=radius)
        mid = f"mt_{lid}_{fid}"
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO matches (
                    id, org_id, lost_item_id, found_item_id, total_score,
                    visual_score, semantic_score, spatial_score, temporal_score,
                    reasoning_json, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'suggested', ?, ?)
                """,
                (
                    mid,
                    org_id,
                    lid,
                    fid,
                    sc["total_score"],
                    sc["visual_score"],
                    sc["semantic_score"],
                    sc["spatial_score"],
                    sc["temporal_score"],
                    json.dumps(sc["reasoning"]),
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE items SET status = 'matched' WHERE id IN (?, ?)", (lid, fid)
            )
            conn.execute(
                """
                INSERT INTO notifications (id, org_id, user_email, channel, title, body, match_id, item_id, is_read, created_at)
                VALUES (?, ?, ?, 'in_app', ?, ?, ?, ?, 0, ?)
                """,
                (
                    f"nt_{lid}",
                    org_id,
                    item_lookup[lid]["reporter_email"],
                    f"Autonomous Match ({sc['total_score']}%): {item_lookup[fid]['title']}",
                    f"4D Matcher linked your lost '{item_lookup[lid]['title']}' to a Blind-Vault found item at {item_lookup[fid]['location_name']}.",
                    mid,
                    lid,
                    now,
                ),
            )

        log_agent_event(
            org_id=org_id,
            agent_name="4D Multimodal Matcher",
            step_type="match_discovered",
            summary=f"Matched '{item_lookup[lid]['title']}' ↔ '{item_lookup[fid]['title']}' ({sc['total_score']}%).",
            item_id=lid,
            match_id=mid,
            details=sc["reasoning"],
        )


async def run_accuracy_benchmark() -> Dict[str, Any]:
    """
    Execute 8 ground-truth multi-modal & adversarial verification benchmark tests
    against the live matching and verification engines.
    """
    base_time = datetime.now(timezone.utc)

    def mk_item(
        kind: str,
        title: str,
        cat: str,
        desc: str,
        brand: str,
        c1: str,
        c2: str,
        marks: str,
        hidden: str,
        lat: float,
        lng: float,
        offset_h: float,
        dhash: str = "aabbccddeeff0011",
    ) -> Dict[str, Any]:
        return {
            "kind": kind,
            "title": title,
            "category": cat,
            "description": desc,
            "brand": brand,
            "primary_color": c1,
            "secondary_color": c2,
            "distinguishing_marks": marks,
            "hidden_forensic_notes": hidden,
            "lat": lat,
            "lng": lng,
            "zone_id": "z1",
            "event_time": (base_time + timedelta(hours=offset_h)).isoformat(),
            "time_uncertainty_hours": 1.0,
            "dhash": dhash,
            "color_hist_json": json.dumps([0.5, 0.2, 0.1] + [0.0] * 21),
            "ai_forensics_json": "{}",
        }

    cases: List[Dict[str, Any]] = []

    # 1. True Positive: Multimodal Exact Match
    l1 = mk_item("lost", "Sony XM5 Headphones", "headphones", "Black wireless ANC headphones", "Sony", "black", "yellow", "Yellow sticker", "", 37.77, -122.41, -4.0)
    f1 = mk_item("found", "Black Wireless Headphones", "headphones", "Sony ANC headset left on train", "Sony", "black", "yellow", "Yellow decal", "Yellow lightning sticker on left earcup; engraved initials A.C. inside headband; charcoal gray fabric pouch", 37.78, -122.40, -2.0)
    r1 = compute_match_scores(l1, f1, corridor_radius_km=6.0)
    cases.append({
        "name": "1. Multimodal Exact Match (Visual + Brand + Corridor)",
        "expected": "MATCH (>= 65%)",
        "actual": f"{r1['total_score']}% ({r1['reasoning']['verdict']})",
        "passed": r1["total_score"] >= 65.0,
        "breakdown": r1,
    })

    # 2. True Positive: Cross-Wording Synonym Match
    l2 = mk_item("lost", "Crimson Rucksack", "backpack", "Lost my crimson knapsack with silver zip", "JanSport", "crimson", "silver", "NASA patch", "", 37.77, -122.40, -5.0)
    f2 = mk_item("found", "Red Bookbag", "backpack", "Red daypack with silver zipper found near gate", "JanSport", "red", "silver", "Space badge", "NASA patch on front pocket", 37.775, -122.405, -2.0)
    r2 = compute_match_scores(l2, f2, corridor_radius_km=6.0)
    cases.append({
        "name": "2. Cross-Wording Synonym Match ('Crimson Rucksack' vs 'Red Bookbag')",
        "expected": "MATCH (>= 60%)",
        "actual": f"{r2['total_score']}% ({r2['reasoning']['verdict']})",
        "passed": r2["total_score"] >= 60.0,
        "breakdown": r2,
    })

    # 3. True Negative: Category Mismatch Guardrail
    l3 = mk_item("lost", "Black iPhone 15", "phone", "Black smartphone lost at cafe", "Apple", "black", "silver", "Cracked screen", "", 37.77, -122.41, -3.0)
    f3 = mk_item("found", "Black Leather Wallet", "wallet", "Black leather cardholder found at cafe", "Bellroy", "black", "tan", "Student card", "Transit card inside", 37.77, -122.41, -1.0)
    r3 = compute_match_scores(l3, f3, corridor_radius_km=6.0)
    cases.append({
        "name": "3. Category Mismatch Guardrail (Black Phone vs Black Wallet)",
        "expected": "REJECTED (< 40%)",
        "actual": f"{r3['total_score']}% ({r3['reasoning']['verdict']})",
        "passed": r3["total_score"] < 40.0,
        "breakdown": r3,
    })

    # 4. True Negative: Brand Conflict Suppression
    l4 = mk_item("lost", "Sony XM5 Headphones", "headphones", "Black headphones", "Sony", "black", "yellow", "Yellow sticker", "", 37.77, -122.41, -3.0)
    f4 = mk_item("found", "Bose QuietComfort Headphones", "headphones", "Black headphones", "Bose", "black", "red", "Red maple decal", "Red maple decal", 37.77, -122.41, -1.0, dhash="00ff00ff00ff00ff")
    r4 = compute_match_scores(l4, f4, corridor_radius_km=6.0)
    cases.append({
        "name": "4. Decoy Brand Conflict Suppression (Sony vs Bose)",
        "expected": "SUPPRESSED (< 52%)",
        "actual": f"{r4['total_score']}% ({r4['reasoning']['verdict']})",
        "passed": r4["total_score"] < 52.0,
        "breakdown": r4,
    })

    # 5. True Negative: Temporal Causality Inversion
    l5 = mk_item("lost", "Silver MacBook Pro", "laptop", "Silver laptop lost at 4 PM", "Apple", "silver", "blue", "Triangle sticker", "", 37.87, -122.26, -1.0)
    f5 = mk_item("found", "Silver MacBook Pro", "laptop", "Silver laptop found 6 hours earlier", "Apple", "silver", "blue", "Triangle sticker", "Triangle sticker", 37.87, -122.26, -7.0)
    r5 = compute_match_scores(l5, f5, corridor_radius_km=2.5)
    cases.append({
        "name": "5. Temporal Causality Gate (Found 6h BEFORE Lost)",
        "expected": "CAUSALITY BLOCKED (temporal_inversion=True, < 52%)",
        "actual": f"{r5['total_score']}% (inversion={r5['reasoning']['temporal_inversion']})",
        "passed": r5["reasoning"]["temporal_inversion"] is True and r5["total_score"] < 52.0,
        "breakdown": r5,
    })

    # 6. True Negative: Geospatial Out-of-Corridor
    l6 = mk_item("lost", "Garmin Watch", "watch", "Sports watch with orange strap", "Garmin", "black", "orange", "Scuff", "", 37.62, -122.38, -4.0)
    f6 = mk_item("found", "Garmin Watch", "watch", "Sports watch with orange strap", "Garmin", "black", "orange", "Scuff", "Scuff", 37.95, -122.05, -2.0, dhash="0f0f0f0f0f0f0f0f")
    r6 = compute_match_scores(l6, f6, corridor_radius_km=2.0)
    cases.append({
        "name": "6. Spatial Out-of-Bounds Penalty (47 km away in 2 km campus)",
        "expected": "LOW SPATIAL (< 10%)",
        "actual": f"Spatial={r6['spatial_score']}%, Total={r6['total_score']}%",
        "passed": r6["spatial_score"] < 10.0,
        "breakdown": r6,
    })

    # 7. Ownership Verification: True Owner Passes Blind-Vault Challenge
    q_list = await generate_verification_questions(l1, f1)
    true_answers = [
        "There is a yellow lightning bolt sticker on the left earcup",
        "My initials A.C. are engraved inside the headband",
        "It was in a charcoal gray fabric pouch",
    ]
    v_pass = await evaluate_verification_answers(f1, l1, q_list, true_answers)
    cases.append({
        "name": "7. Blind-Vault Ownership Pass (True Owner Answers)",
        "expected": "PASSED (>= 64% confidence)",
        "actual": f"passed={v_pass['passed']}, confidence={v_pass['confidence']}%",
        "passed": v_pass["passed"] is True and v_pass["confidence"] >= 64.0,
        "breakdown": v_pass,
    })

    # 8. Ownership Verification: Adversarial Impostor Blocked
    fake_answers = [
        "No stickers, just plain black plastic",
        "No initials or engraving at all",
        "Hard blue plastic carrying case",
    ]
    v_fail = await evaluate_verification_answers(f1, l1, q_list, fake_answers)
    cases.append({
        "name": "8. Adversarial Impostor Rejection (Wrong Guesses Blocked)",
        "expected": "BLOCKED (passed=False)",
        "actual": f"passed={v_fail['passed']}, confidence={v_fail['confidence']}%",
        "passed": v_fail["passed"] is False,
        "breakdown": v_fail,
    })

    passed_count = sum(1 for c in cases if c["passed"])
    return {
        "total_cases": len(cases),
        "passed_cases": passed_count,
        "accuracy_percent": round((passed_count / len(cases)) * 100.0, 1),
        "cases": cases,
    }
