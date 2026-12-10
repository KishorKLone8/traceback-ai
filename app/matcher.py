import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Set, Tuple

from app.database import parse_json_field
from app.forensics import dhash_similarity, histogram_similarity

# Synonym normalization table for accurate cross-wording semantic matching
SYNONYMS: Dict[str, str] = {
    # Categories & items
    "rucksack": "backpack",
    "knapsack": "backpack",
    "bookbag": "backpack",
    "daypack": "backpack",
    "bagpack": "backpack",
    "earphones": "headphones",
    "earbuds": "headphones",
    "headset": "headphones",
    "cans": "headphones",
    "airpods": "headphones",
    "billfold": "wallet",
    "cardholder": "wallet",
    "purse": "wallet",
    "clutch": "wallet",
    "macbook": "laptop",
    "notebook": "laptop",
    "ultrabook": "laptop",
    "chromebook": "laptop",
    "thinkpad": "laptop",
    "smartphone": "phone",
    "iphone": "phone",
    "mobile": "phone",
    "cellphone": "phone",
    "smartwatch": "watch",
    "timepiece": "watch",
    "wristband": "watch",
    "keychain": "keys",
    "keyring": "keys",
    "fob": "keys",
    "keyfob": "keys",
    "spectacles": "glasses",
    "eyeglasses": "glasses",
    "sunglasses": "glasses",
    "specs": "glasses",
    "umbrella": "umbrella",
    "parasol": "umbrella",
    "bottle": "bottle",
    "flask": "bottle",
    "thermos": "bottle",
    "tumbler": "bottle",
    # Colors
    "crimson": "red",
    "scarlet": "red",
    "burgundy": "red",
    "maroon": "red",
    "cherry": "red",
    "ruby": "red",
    "cobalt": "blue",
    "sapphire": "blue",
    "azure": "blue",
    "indigo": "navy",
    "midnight": "navy",
    "obsidian": "black",
    "charcoal": "black",
    "ebony": "black",
    "jet": "black",
    "onyx": "black",
    "graphite": "gray",
    "slate": "gray",
    "grey": "gray",
    "ash": "gray",
    "ivory": "white",
    "cream": "white",
    "pearl": "white",
    "snow": "white",
    "emerald": "green",
    "olive": "green",
    "forest": "green",
    "mint": "green",
    "amber": "yellow",
    "mustard": "yellow",
    "golden": "gold",
    "metallic": "silver",
    "chrome": "silver",
    "aluminum": "silver",
    "tan": "brown",
    "camel": "brown",
    "chocolate": "brown",
    "chestnut": "brown",
    "cognac": "brown",
    "leather": "leather",
    "suede": "leather",
    # Descriptors
    "decal": "sticker",
    "stickers": "sticker",
    "scuffed": "scratch",
    "scratched": "scratch",
    "scratches": "scratch",
    "ding": "dent",
    "dented": "dent",
    "cracked": "crack",
    "shattered": "crack",
    "monogram": "engraving",
    "initials": "engraving",
    "engraved": "engraving",
    "etched": "engraving",
    "zipper": "zip",
    "zippered": "zip",
    "wireless": "bluetooth",
    "anc": "noise-canceling",
    "noisecanceling": "noise-canceling",
}

STOPWORDS: Set[str] = {
    "a", "an", "the", "and", "or", "in", "on", "at", "with", "of", "for",
    "to", "from", "by", "is", "was", "it", "my", "lost", "found", "item",
    "near", "around", "inside", "outside", "very", "small", "medium", "large",
    "some", "has", "have", "had", "that", "this", "there", "looks", "like",
}

CATEGORY_GROUPS: Dict[str, str] = {
    "headphones": "electronics_audio",
    "laptop": "electronics_compute",
    "phone": "electronics_mobile",
    "watch": "wearable_accessory",
    "backpack": "bag_carry",
    "wallet": "pocket_carry",
    "keys": "keys_access",
    "glasses": "wearable_accessory",
    "bottle": "everyday_gear",
    "other": "other",
}


def normalize_tokens(text: str) -> Set[str]:
    """Tokenize, lowercase, strip punctuation, and normalize synonyms."""
    raw_words = re.findall(r"[a-z0-9]+", (text or "").lower())
    tokens: Set[str] = set()
    for w in raw_words:
        if len(w) <= 1 or w in STOPWORDS:
            continue
        norm = SYNONYMS.get(w, w)
        tokens.add(norm)
        # Light plural stripping
        if len(norm) > 4 and norm.endswith("s") and not norm.endswith("ss"):
            tokens.add(norm[:-1])
    return tokens


def normalize_color(color: str) -> str:
    c = (color or "").strip().lower()
    return SYNONYMS.get(c, c)


def category_compatibility(cat_a: str, cat_b: str) -> float:
    """Return compatibility multiplier (0.15 to 1.0) between two item categories."""
    a = SYNONYMS.get((cat_a or "other").strip().lower(), (cat_a or "other").strip().lower())
    b = SYNONYMS.get((cat_b or "other").strip().lower(), (cat_b or "other").strip().lower())
    if a == b:
        return 1.0
    ga = CATEGORY_GROUPS.get(a, a)
    gb = CATEGORY_GROUPS.get(b, b)
    if ga == gb:
        return 0.85
    if ("electronics" in ga and "electronics" in gb) or (
        "carry" in ga and "carry" in gb
    ):
        return 0.65
    if a == "other" or b == "other":
        return 0.72
    return 0.22


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def parse_iso_dt(value: str) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    cleaned = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def compute_match_scores(
    lost_item: Dict[str, Any],
    found_item: Dict[str, Any],
    corridor_radius_km: float = 5.0,
) -> Dict[str, Any]:
    """
    Compute 4D Explainable Match Score:
    1. Visual Forensics (dHash + HSV Color Histogram + Color Tags)
    2. Semantic Description (Synonym-normalized overlap + Brand + Forensic markers)
    3. Spatial Corridor (Haversine distance + Same Zone bonus)
    4. Temporal Causality (Found >= Lost causality gate + exponential decay)
    """
    cat_compat = category_compatibility(
        lost_item.get("category", ""), found_item.get("category", "")
    )

    # --- 1. Visual Score (0-100) ---
    lost_dhash = lost_item.get("dhash", "")
    found_dhash = found_item.get("dhash", "")
    lost_hist = parse_json_field(lost_item.get("color_hist_json"), [])
    found_hist = parse_json_field(found_item.get("color_hist_json"), [])

    c_lost_1 = normalize_color(lost_item.get("primary_color", ""))
    c_found_1 = normalize_color(found_item.get("primary_color", ""))
    c_lost_2 = normalize_color(lost_item.get("secondary_color", ""))
    c_found_2 = normalize_color(found_item.get("secondary_color", ""))

    color_tag_sim = 50.0
    if c_lost_1 and c_found_1:
        if c_lost_1 == c_found_1:
            color_tag_sim = 96.0
        elif c_lost_1 == c_found_2 or c_lost_2 == c_found_1:
            color_tag_sim = 74.0
        else:
            color_tag_sim = 18.0
    if c_lost_2 and c_found_2 and c_lost_2 == c_found_2:
        color_tag_sim = min(100.0, color_tag_sim + 8.0)

    dhash_sim = dhash_similarity(lost_dhash, found_dhash) if (lost_dhash and found_dhash) else None
    hist_sim = histogram_similarity(lost_hist, found_hist) if (lost_hist and found_hist) else None

    if dhash_sim is not None and hist_sim is not None:
        visual_score = 0.40 * dhash_sim + 0.35 * hist_sim + 0.25 * color_tag_sim
    elif hist_sim is not None:
        visual_score = 0.60 * hist_sim + 0.40 * color_tag_sim
    else:
        visual_score = color_tag_sim * 0.85 + (15.0 if cat_compat >= 0.85 else 0.0)

    # --- 2. Semantic Score (0-100) ---
    lost_ai = parse_json_field(lost_item.get("ai_forensics_json"), {})
    found_ai = parse_json_field(found_item.get("ai_forensics_json"), {})

    lost_text = " ".join([
        lost_item.get("title", ""),
        lost_item.get("category", ""),
        lost_item.get("brand", ""),
        lost_item.get("description", ""),
        lost_item.get("distinguishing_marks", ""),
        " ".join(lost_ai.get("semantic_keywords", [])),
    ])
    found_text = " ".join([
        found_item.get("title", ""),
        found_item.get("category", ""),
        found_item.get("brand", ""),
        found_item.get("description", ""),
        found_item.get("distinguishing_marks", ""),
        found_item.get("hidden_forensic_notes", ""),
        " ".join(found_ai.get("semantic_keywords", [])),
    ])

    t_lost = normalize_tokens(lost_text)
    t_found = normalize_tokens(found_text)
    shared_tokens = sorted(t_lost & t_found)

    if t_lost and t_found:
        # Dice + containment blend so short concise lost descriptions match detailed found logs
        dice = (2.0 * len(shared_tokens)) / (len(t_lost) + len(t_found))
        containment = len(shared_tokens) / max(1, min(len(t_lost), len(t_found)))
        base_sem = (0.45 * dice + 0.55 * containment) * 100.0
    else:
        base_sem = 20.0

    brand_l = (lost_item.get("brand") or "").strip().lower()
    brand_f = (found_item.get("brand") or "").strip().lower()
    brand_conflict = False
    if brand_l and brand_f:
        if brand_l == brand_f or brand_l in brand_f or brand_f in brand_l:
            base_sem = min(100.0, base_sem + 24.0)
        else:
            base_sem = max(5.0, base_sem - 28.0)
            brand_conflict = True

    semantic_score = round(min(100.0, max(0.0, base_sem)), 2)

    # --- 3. Spatial Score (0-100) ---
    dist_km = haversine_km(
        float(lost_item["lat"]),
        float(lost_item["lng"]),
        float(found_item["lat"]),
        float(found_item["lng"]),
    )
    radius = max(0.5, float(corridor_radius_km or 5.0))
    spatial_score = 100.0 * math.exp(-dist_km / (0.65 * radius))
    same_zone = bool(
        lost_item.get("zone_id")
        and found_item.get("zone_id")
        and lost_item["zone_id"] == found_item["zone_id"]
    )
    if same_zone:
        spatial_score = min(100.0, spatial_score + 10.0)
    spatial_score = round(spatial_score, 2)

    # --- 4. Temporal Causality Score (0-100) ---
    lost_dt = parse_iso_dt(lost_item["event_time"])
    found_dt = parse_iso_dt(found_item["event_time"])
    delta_hours = (found_dt - lost_dt).total_seconds() / 3600.0
    uncertainty = float(lost_item.get("time_uncertainty_hours", 2.0) or 2.0)

    temporal_inversion = False
    if delta_hours < -uncertainty:
        temporal_inversion = True
        temporal_score = max(4.0, 26.0 + delta_hours * 2.5)
    elif delta_hours < 0:
        # Within uncertainty window
        temporal_score = 88.0
    else:
        temporal_score = 100.0 * math.exp(-delta_hours / 72.0)
    temporal_score = round(min(100.0, max(0.0, temporal_score)), 2)

    # --- Weighted Fusion ---
    raw_total = (
        0.30 * visual_score
        + 0.35 * semantic_score
        + 0.20 * spatial_score
        + 0.15 * temporal_score
    )
    total_score = raw_total * cat_compat
    if temporal_inversion:
        total_score *= 0.55
    if brand_conflict:
        total_score *= 0.65

    total_score = round(min(99.5, max(0.0, total_score)), 2)
    visual_score = round(visual_score, 2)

    reasoning: Dict[str, Any] = {
        "category_compatibility": cat_compat,
        "dhash_similarity": dhash_sim,
        "histogram_similarity": hist_sim,
        "color_alignment": f"{c_lost_1 or '?'} vs {c_found_1 or '?'}",
        "shared_semantic_tokens": shared_tokens[:12],
        "brand_conflict": brand_conflict,
        "distance_km": round(dist_km, 2),
        "same_zone": same_zone,
        "delta_hours": round(delta_hours, 2),
        "temporal_inversion": temporal_inversion,
        "verdict": (
            "Blocked: Temporal Causality Violation"
            if temporal_inversion
            else "Blocked: Brand Conflict"
            if brand_conflict
            else "High-Confidence Match"
            if total_score >= 72
            else "Potential Match"
            if total_score >= 52
            else "Low Probability"
        ),
    }

    return {
        "total_score": total_score,
        "visual_score": visual_score,
        "semantic_score": semantic_score,
        "spatial_score": spatial_score,
        "temporal_score": temporal_score,
        "reasoning": reasoning,
    }
