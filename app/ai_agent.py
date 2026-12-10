import base64
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.config import GEMINI_API_KEY, GEMINI_MODEL
from app.matcher import STOPWORDS, normalize_tokens

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def resolve_api_key(override_key: Optional[str] = None) -> str:
    if override_key and override_key.strip():
        return override_key.strip()
    return GEMINI_API_KEY


async def _call_gemini_json(
    prompt: str,
    api_key: str,
    image_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Call Gemini REST API expecting structured JSON response; return None on error."""
    if not api_key:
        return None
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    if image_path and image_path.exists():
        raw = image_path.read_bytes()
        mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(raw).decode("ascii"),
                }
            }
        )

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    url = GEMINI_ENDPOINT.format(model=GEMINI_MODEL)
    try:
        async with httpx.AsyncClient(timeout=18.0) as client:
            resp = await client.post(url, params={"key": api_key}, json=payload)
            if resp.status_code != 200:
                return None
            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            if not text:
                return None
            return json.loads(text)
    except Exception:
        return None


def _extract_fact_snippets(found_item: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract private forensic verification facts from a found item without leaking them."""
    facts: List[Dict[str, str]] = []
    hidden = (found_item.get("hidden_forensic_notes") or "").strip()
    marks = (found_item.get("distinguishing_marks") or "").strip()
    brand = (found_item.get("brand") or "").strip()
    sec_color = (found_item.get("secondary_color") or "").strip()
    desc = (found_item.get("description") or "").strip()

    combined = " ; ".join(x for x in [hidden, marks] if x)
    clauses = [c.strip() for c in re.split(r"[;\n\.]+", combined) if len(c.strip()) >= 4]

    for idx, clause in enumerate(clauses[:4]):
        lower = clause.lower()
        if any(k in lower for k in ["sticker", "decal", "patch", "badge", "logo"]):
            q = "Are there any stickers, patches, or decals on the item? Describe what it looks like and its placement."
        elif any(k in lower for k in ["engrav", "initial", "monogram", "name", "written", "tag"]):
            q = "Is there any engraving, monogram, or name/initials written on or inside the item? What does it say?"
        elif any(k in lower for k in ["pouch", "case", "cover", "sleeve", "strap", "keychain", "charm"]):
            q = "What case, pouch, strap, or attached accessory came with the item (include color or style)?"
        elif any(k in lower for k in ["inside", "pocket", "content", "card", "pass", "receipt", "laptop", "cash"]):
            q = "What specific item, card, or contents were kept inside its pocket or compartment?"
        elif any(k in lower for k in ["wallpaper", "lockscreen", "screen", "pin", "crack", "scratch", "dent"]):
            q = "Describe any screen detail, wallpaper, crack, scratch, or wear mark and its exact position."
        elif any(k in lower for k in ["serial", "number", "code", "digits"]):
            q = "Can you provide the last few characters of a serial number, ID, or identifying code on the item?"
        else:
            q = f"Describe a specific non-obvious physical detail or hidden trait #{idx + 1} that proves this item is yours."

        facts.append({"question": q, "truth": clause, "source": "forensic_clause"})

    if brand and len(facts) < 3:
        facts.append(
            {
                "question": "What is the exact brand or manufacturer model of this item?",
                "truth": brand,
                "source": "brand",
            }
        )
    if sec_color and len(facts) < 3:
        facts.append(
            {
                "question": "Besides the main color, what secondary accent, lining, or trim color does it have?",
                "truth": sec_color,
                "source": "secondary_color",
            }
        )
    if len(facts) < 3:
        # Fallback question anchored on description keywords
        facts.append(
            {
                "question": "Describe where inside or around the location you likely dropped it and any unique wear or accessory.",
                "truth": f"{marks} {desc} {found_item.get('location_name', '')}".strip(),
                "source": "context",
            }
        )

    # Deduplicate questions while preserving order, keep 3
    seen_q = set()
    unique_facts: List[Dict[str, str]] = []
    for f in facts:
        if f["question"] not in seen_q:
            seen_q.add(f["question"])
            unique_facts.append(f)
        if len(unique_facts) == 3:
            break
    return unique_facts


async def analyze_item_forensics(
    item: Dict[str, Any],
    image_path: Optional[Path],
    dominant_colors: List[str],
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Run Gemini Vision (when key configured) + deterministic attribute extraction."""
    key = resolve_api_key(api_key)
    gemini_result = None
    if key:
        prompt = (
            "You are a forensic Lost & Found intake AI. Analyze the item photo and metadata.\n"
            f"Kind: {item.get('kind')}\nTitle: {item.get('title')}\n"
            f"Category: {item.get('category')}\nDescription: {item.get('description')}\n"
            f"Marks: {item.get('distinguishing_marks')}\n"
            "Return strict JSON with keys: detected_category (string), brand_guess (string), "
            "colors (array of strings), semantic_keywords (array of 6-10 lowercase keywords), "
            "private_verification_cues (array of 2-4 hidden details useful to verify ownership without spoiling), "
            "summary (1 sentence)."
        )
        gemini_result = await _call_gemini_json(prompt, key, image_path=image_path)

    if gemini_result and isinstance(gemini_result, dict):
        gemini_result["engine"] = f"gemini:{GEMINI_MODEL}"
        return gemini_result

    # Deterministic Forensic Engine
    text_blob = " ".join([
        item.get("title", ""),
        item.get("category", ""),
        item.get("brand", ""),
        item.get("description", ""),
        item.get("distinguishing_marks", ""),
        item.get("hidden_forensic_notes", ""),
    ])
    tokens = sorted(normalize_tokens(text_blob))
    cues = [f["truth"] for f in _extract_fact_snippets(item)]
    return {
        "engine": "hybrid-forensic-local",
        "detected_category": item.get("category", "other"),
        "brand_guess": item.get("brand", ""),
        "colors": dominant_colors or [item.get("primary_color", "")],
        "semantic_keywords": tokens[:12],
        "private_verification_cues": cues,
        "summary": (
            f"Extracted {len(tokens)} semantic markers and {len(cues)} blind-vault verification cues "
            f"for {item.get('title', 'item')}."
        ),
    }


async def generate_verification_questions(
    lost_item: Dict[str, Any],
    found_item: Dict[str, Any],
    api_key: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Generate 3 non-leading ownership verification questions."""
    key = resolve_api_key(api_key)
    fact_snippets = _extract_fact_snippets(found_item)

    if key:
        prompt = (
            "You are an Adversarial Ownership Verification Agent for a Blind-Vault Lost & Found platform.\n"
            "Generate EXACTLY 3 short verification questions to prove a claimant truly owns the FOUND item.\n"
            "CRITICAL RULE: NEVER reveal or hint at the answer inside the question!\n"
            f"Found item title: {found_item.get('title')}\n"
            f"Found item description: {found_item.get('description')}\n"
            f"Found item distinguishing marks: {found_item.get('distinguishing_marks')}\n"
            f"Found item PRIVATE forensic notes: {found_item.get('hidden_forensic_notes')}\n"
            f"Found item brand: {found_item.get('brand')}, secondary color: {found_item.get('secondary_color')}\n"
            "Return strict JSON: {\"questions\": [{\"id\": \"q1\", \"question\": \"...\", \"expected_focus\": \"...\"}]}"
        )
        res = await _call_gemini_json(prompt, key)
        if res and isinstance(res.get("questions"), list) and len(res["questions"]) >= 3:
            cleaned = []
            for idx, q in enumerate(res["questions"][:3]):
                cleaned.append(
                    {
                        "id": f"q{idx + 1}",
                        "question": str(q.get("question", "")).strip(),
                        "truth": str(
                            q.get("expected_focus")
                            or (fact_snippets[idx]["truth"] if idx < len(fact_snippets) else "")
                        ),
                    }
                )
            if all(c["question"] for c in cleaned):
                return cleaned

    return [
        {
            "id": f"q{idx + 1}",
            "question": f["question"],
            "truth": f["truth"],
        }
        for idx, f in enumerate(fact_snippets)
    ]


def _normalize_dotted_initials(text: str) -> str:
    """Collapse dotted initials like 'A.C.' -> 'ac' so short monograms match reliably."""
    return re.sub(r"\b([a-z])\.([a-z])\.?", r"\1\2", (text or "").lower())


def _score_single_answer(answer: str, truth: str, full_truth_blob: str) -> Tuple[float, str]:
    """Deterministic semantic + contradiction scorer for a claimant's verification answer."""
    ans_clean = _normalize_dotted_initials(answer).strip()
    truth_norm = _normalize_dotted_initials(truth)
    blob_norm = _normalize_dotted_initials(full_truth_blob)
    if len(ans_clean) < 2 or ans_clean in {"idk", "dont know", "don't know", "none", "n/a", "no idea", "?"}:
        return 10.0, "No verifiable detail provided."

    # Guard against negated denials (e.g., "no stickers", "no initials at all")
    negation_match = re.match(r"^(no|none|nothing|not|without|never)\b", ans_clean)
    if negation_match and len(ans_clean.split()) <= 7:
        return 12.0, "Claimant denied presence of a verified Blind-Vault forensic feature."

    ans_tokens = normalize_tokens(ans_clean)
    # Remove tokens immediately preceded by "no " or "without "
    negated_words = set(re.findall(r"\b(?:no|without|not)\s+([a-z0-9]+)", ans_clean))
    if negated_words:
        ans_tokens -= normalize_tokens(" ".join(negated_words))
    truth_tokens = normalize_tokens(truth_norm)
    blob_tokens = normalize_tokens(blob_norm)

    # Remove overly generic words from truth tokens
    generic = {"left", "right", "inside", "outside", "small", "color", "side", "front", "back"}
    specific_truth = {t for t in truth_tokens if t not in generic and t not in STOPWORDS}
    if not specific_truth:
        specific_truth = truth_tokens

    direct_hits = ans_tokens & specific_truth
    blob_hits = ans_tokens & blob_tokens

    # Also check quoted initials / alphanumeric codes (e.g. "A.K.", "4921")
    ans_codes = set(re.findall(r"[a-z0-9]{2,}", ans_clean))
    truth_codes = set(re.findall(r"[a-z0-9]{2,}", truth_norm))
    code_hits = {c for c in (ans_codes & truth_codes) if len(c) >= 2}

    if specific_truth:
        recall = len(direct_hits) / len(specific_truth)
    else:
        recall = 0.0

    blob_bonus = min(0.25, 0.08 * len(blob_hits))
    score = (recall * 0.85 + blob_bonus) * 100.0
    if code_hits and len(direct_hits) >= 1:
        score = max(score, 85.0)
    if len(direct_hits) >= 2:
        score = max(score, 88.0)
    elif len(direct_hits) == 1 and len(specific_truth) <= 3:
        score = max(score, 76.0)

    # Check explicit color contradiction when truth mentions a color
    color_words = {"red", "blue", "navy", "black", "white", "yellow", "green", "pink", "purple", "orange", "gray", "silver", "gold", "brown"}
    truth_colors = truth_tokens & color_words
    ans_colors = ans_tokens & color_words
    if truth_colors and ans_colors and not (truth_colors & ans_colors):
        score = min(score, 22.0)
        return round(score, 1), f"Color mismatch detected (claimant said {', '.join(ans_colors)})."

    score = round(min(100.0, max(0.0, score)), 1)
    if score >= 70.0:
        verdict = f"Verified match ({', '.join(sorted(direct_hits or blob_hits)[:4])})."
    elif score >= 45.0:
        verdict = "Partial match; detail partially aligns."
    else:
        verdict = "Mismatch against Blind-Vault forensic cues."
    return score, verdict


async def evaluate_verification_answers(
    found_item: Dict[str, Any],
    lost_item: Dict[str, Any],
    questions: List[Dict[str, str]],
    answers: List[str],
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate claimant's answers using Gemini (if configured) or deterministic forensic scoring."""
    key = resolve_api_key(api_key)
    full_truth = " ; ".join([
        found_item.get("brand", ""),
        found_item.get("secondary_color", ""),
        found_item.get("distinguishing_marks", ""),
        found_item.get("hidden_forensic_notes", ""),
        found_item.get("description", ""),
    ])

    if key:
        qa_pairs = [
            {
                "question": q.get("question", ""),
                "expected_truth": q.get("truth", ""),
                "claimant_answer": answers[idx] if idx < len(answers) else "",
            }
            for idx, q in enumerate(questions)
        ]
        prompt = (
            "You are an Adversarial Ownership Verification Judge.\n"
            f"Found item ground truth notes: {full_truth}\n"
            f"QA Pairs: {json.dumps(qa_pairs)}\n"
            "Score how accurately the claimant's answers prove true ownership. Reject vague guesses or contradictions.\n"
            "Return strict JSON: {\"confidence\": 0-100 number, \"passed\": boolean, "
            "\"per_question\": [{\"score\": 0-100, \"verdict\": \"match|partial|mismatch\", \"note\": \"...\"}], "
            "\"rationale\": \"1-2 sentence explanation\"}"
        )
        res = await _call_gemini_json(prompt, key)
        if res and isinstance(res.get("confidence"), (int, float)):
            conf = round(float(res["confidence"]), 1)
            passed = bool(res.get("passed")) and conf >= 65.0
            return {
                "engine": f"gemini:{GEMINI_MODEL}",
                "confidence": conf,
                "passed": passed,
                "per_question": res.get("per_question", []),
                "rationale": res.get("rationale", "Evaluated by Gemini Ownership Judge."),
            }

    # Deterministic Evaluation
    per_q: List[Dict[str, Any]] = []
    scores: List[float] = []
    for idx, q in enumerate(questions):
        ans = answers[idx] if idx < len(answers) else ""
        s, note = _score_single_answer(ans, q.get("truth", ""), full_truth)
        scores.append(s)
        per_q.append(
            {
                "score": s,
                "verdict": "match" if s >= 70 else "partial" if s >= 45 else "mismatch",
                "note": note,
            }
        )

    confidence = round(sum(scores) / max(1, len(scores)), 1)
    # Require strong overall confidence AND at least 2 non-failing answers to block lucky guesses
    strong_count = sum(1 for s in scores if s >= 65.0)
    passed = confidence >= 64.0 and strong_count >= 2

    if passed:
        rationale = (
            f"Ownership verified ({confidence}% confidence): {strong_count}/{len(scores)} "
            "Blind-Vault forensic markers matched accurately."
        )
    else:
        rationale = (
            f"Ownership not confirmed ({confidence}% confidence): Claimant failed to verify "
            "sufficient hidden forensic cues. Blind-Vault photo remains locked."
        )

    return {
        "engine": "hybrid-forensic-verifier",
        "confidence": confidence,
        "passed": passed,
        "per_question": per_q,
        "rationale": rationale,
    }
