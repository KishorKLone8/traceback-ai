import json
import secrets
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from app.ai_agent import (
    analyze_item_forensics,
    evaluate_verification_answers,
    generate_verification_questions,
)
from app.config import UPLOAD_DIR
from app.database import get_db, parse_json_field, row_to_dict, rows_to_dicts, utc_now_iso
from app.matcher import compute_match_scores, haversine_km


def log_agent_event(
    org_id: str,
    agent_name: str,
    step_type: str,
    summary: str,
    item_id: str = "",
    match_id: str = "",
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist an inspectable autonomous agent workflow event."""
    ev_id = f"ev_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO agent_events (id, org_id, item_id, match_id, agent_name, step_type, summary, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ev_id,
                org_id,
                item_id,
                match_id,
                agent_name,
                step_type,
                summary,
                json.dumps(details or {}),
                now,
            ),
        )
    return {
        "id": ev_id,
        "org_id": org_id,
        "item_id": item_id,
        "match_id": match_id,
        "agent_name": agent_name,
        "step_type": step_type,
        "summary": summary,
        "details": details or {},
        "created_at": now,
    }


async def dispatch_notification(
    org_id: str,
    user_email: str,
    title: str,
    body: str,
    match_id: str = "",
    item_id: str = "",
    channel: str = "in_app",
) -> None:
    """Create in-app notification and optionally fire user webhook if configured."""
    notif_id = f"nt_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    webhook_url = ""
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO notifications (id, org_id, user_email, channel, title, body, match_id, item_id, is_read, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (notif_id, org_id, user_email, channel, title, body, match_id, item_id, now),
        )
        u_row = conn.execute(
            "SELECT webhook_url FROM users WHERE email = ?", (user_email,)
        ).fetchone()
        if u_row and u_row["webhook_url"]:
            webhook_url = u_row["webhook_url"]

    if webhook_url.startswith("http"):
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                await client.post(
                    webhook_url,
                    json={
                        "event": "traceback.notification",
                        "title": title,
                        "body": body,
                        "user_email": user_email,
                        "match_id": match_id,
                        "item_id": item_id,
                        "timestamp": now,
                    },
                )
        except Exception:
            pass


def recommend_safe_zone(
    org: Dict[str, Any], lost_item: Dict[str, Any], found_item: Dict[str, Any]
) -> Dict[str, Any]:
    """Select the optimal Safe Public Exchange Zone / Lost & Found Desk between lost & found coordinates."""
    zones = parse_json_field(org.get("safe_zones_json"), [])
    if not zones:
        return {
            "id": "central-desk",
            "name": f"{org.get('name', 'Workspace')} Central Lost & Found Desk",
            "instructions": "Verify 6-digit custody code with on-duty officer.",
            "lat": found_item["lat"],
            "lng": found_item["lng"],
        }

    mid_lat = (float(lost_item["lat"]) + float(found_item["lat"])) / 2.0
    mid_lng = (float(lost_item["lng"]) + float(found_item["lng"])) / 2.0

    best_zone = zones[0]
    best_dist = float("inf")
    for z in zones:
        d = haversine_km(mid_lat, mid_lng, float(z["lat"]), float(z["lng"]))
        if d < best_dist:
            best_dist = d
            best_zone = z

    return {
        **best_zone,
        "distance_from_midpoint_km": round(best_dist, 2),
    }


async def run_autonomous_intake_and_match(
    item_id: str,
    api_key: Optional[str] = None,
    match_threshold: float = 52.0,
) -> Dict[str, Any]:
    """
    Stages 1-4 of Autonomous Agentic Workflow:
    1. Intake & Forensic Extraction Agent
    2. Autonomous 4D Matcher Agent
    3. Adversarial Challenge Pre-Preparation
    4. Multi-Channel Notification Dispatch
    """
    with get_db() as conn:
        item = row_to_dict(conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone())
        if not item:
            return {"matches": [], "events": []}
        org = row_to_dict(
            conn.execute("SELECT * FROM organizations WHERE id = ?", (item["org_id"],)).fetchone()
        )

    events: List[Dict[str, Any]] = []
    img_path: Optional[Path] = (
        UPLOAD_DIR / item["image_filename"] if item.get("image_filename") else None
    )

    # Stage 1: Forensic Extraction
    forensics = await analyze_item_forensics(
        item,
        img_path,
        dominant_colors=[item.get("primary_color", "")],
        api_key=api_key,
    )
    with get_db() as conn:
        conn.execute(
            "UPDATE items SET ai_forensics_json = ? WHERE id = ?",
            (json.dumps(forensics), item_id),
        )
    item["ai_forensics_json"] = json.dumps(forensics)

    events.append(
        log_agent_event(
            org_id=item["org_id"],
            agent_name="Forensic Intake Agent",
            step_type="forensic_extraction",
            summary=(
                f"Analyzed {item['kind'].upper()} report '{item['title']}' "
                f"via {forensics.get('engine', 'hybrid')}. "
                + ("Blind-Vault redaction applied." if item["kind"] == "found" else "Watchdog armed.")
            ),
            item_id=item_id,
            details={"keywords": forensics.get("semantic_keywords", [])[:6]},
        )
    )

    # Stage 2: Autonomous Matching against opposite kind in same org
    opposite_kind = "found" if item["kind"] == "lost" else "lost"
    with get_db() as conn:
        candidates = rows_to_dicts(
            conn.execute(
                "SELECT * FROM items WHERE org_id = ? AND kind = ? AND status != 'recovered'",
                (item["org_id"], opposite_kind),
            ).fetchall()
        )

    corridor_radius = float(org.get("corridor_radius_km", 5.0)) if org else 5.0
    discovered_matches: List[Dict[str, Any]] = []

    for cand in candidates:
        lost_it = item if item["kind"] == "lost" else cand
        found_it = cand if item["kind"] == "lost" else item
        scored = compute_match_scores(lost_it, found_it, corridor_radius_km=corridor_radius)

        if scored["total_score"] < match_threshold:
            continue

        # Upsert match
        now = utc_now_iso()
        with get_db() as conn:
            existing = row_to_dict(
                conn.execute(
                    "SELECT * FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
                    (lost_it["id"], found_it["id"]),
                ).fetchone()
            )
            if existing:
                match_id = existing["id"]
                conn.execute(
                    """
                    UPDATE matches
                    SET total_score = ?, visual_score = ?, semantic_score = ?,
                        spatial_score = ?, temporal_score = ?, reasoning_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        scored["total_score"],
                        scored["visual_score"],
                        scored["semantic_score"],
                        scored["spatial_score"],
                        scored["temporal_score"],
                        json.dumps(scored["reasoning"]),
                        now,
                        match_id,
                    ),
                )
            else:
                match_id = f"mt_{uuid.uuid4().hex[:10]}"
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
                        match_id,
                        item["org_id"],
                        lost_it["id"],
                        found_it["id"],
                        scored["total_score"],
                        scored["visual_score"],
                        scored["semantic_score"],
                        scored["spatial_score"],
                        scored["temporal_score"],
                        json.dumps(scored["reasoning"]),
                        now,
                        now,
                    ),
                )
                # Update item status if open
                conn.execute(
                    "UPDATE items SET status = 'matched' WHERE id IN (?, ?) AND status = 'open'",
                    (lost_it["id"], found_it["id"]),
                )

        events.append(
            log_agent_event(
                org_id=item["org_id"],
                agent_name="4D Multimodal Matcher",
                step_type="match_discovered",
                summary=(
                    f"Matched '{lost_it['title']}' ↔ '{found_it['title']}' "
                    f"with {scored['total_score']}% confidence "
                    f"(V:{scored['visual_score']}% S:{scored['semantic_score']}% "
                    f"Geo:{scored['spatial_score']}% T:{scored['temporal_score']}%)."
                ),
                item_id=item_id,
                match_id=match_id,
                details=scored["reasoning"],
            )
        )

        # Stage 3 & 4: Notify Lost owner and Finder
        await dispatch_notification(
            org_id=item["org_id"],
            user_email=lost_it["reporter_email"],
            title=f"Potential Match ({scored['total_score']}%): {found_it['title']}",
            body=(
                f"Our AI Agent found a candidate matching your lost '{lost_it['title']}' "
                f"near {found_it['location_name']}. Complete the Blind-Vault ownership challenge to unlock recovery."
            ),
            match_id=match_id,
            item_id=lost_it["id"],
        )
        await dispatch_notification(
            org_id=item["org_id"],
            user_email=found_it["reporter_email"],
            title=f"Possible Owner Identified ({scored['total_score']}%)",
            body=(
                f"A lost report for '{lost_it['title']}' matched your found '{found_it['title']}'. "
                "Your item photo stays Blind-Vault protected until ownership is verified."
            ),
            match_id=match_id,
            item_id=found_it["id"],
        )

        discovered_matches.append({"match_id": match_id, **scored})

    return {"matches": discovered_matches, "events": events}


async def initiate_ownership_challenge(
    match_id: str, claimant_email: str, api_key: Optional[str] = None
) -> Dict[str, Any]:
    """Generate or fetch the 3 adversarial Blind-Vault verification questions for a match."""
    with get_db() as conn:
        match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not match:
            raise ValueError("Match not found")
        existing = row_to_dict(
            conn.execute("SELECT * FROM verifications WHERE match_id = ?", (match_id,)).fetchone()
        )
        if existing:
            return existing
        lost_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
        )
        found_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
        )

    questions = await generate_verification_questions(lost_it, found_it, api_key=api_key)
    ver_id = f"vr_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO verifications (
                id, match_id, claimant_email, questions_json, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
            """,
            (ver_id, match_id, claimant_email, json.dumps(questions), now, now),
        )
        conn.execute(
            "UPDATE matches SET status = 'challenged', updated_at = ? WHERE id = ?",
            (now, match_id),
        )
        ver = row_to_dict(conn.execute("SELECT * FROM verifications WHERE id = ?", (ver_id,)).fetchone())

    log_agent_event(
        org_id=match["org_id"],
        agent_name="Adversarial Verifier Agent",
        step_type="challenge_generated",
        summary=f"Issued 3 zero-leakage ownership challenge questions for match {match_id}.",
        match_id=match_id,
        item_id=found_it["id"],
    )
    return ver


async def submit_verification_attempt(
    match_id: str,
    claimant_email: str,
    answers: List[str],
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate claimant answers; unlock Blind-Vault & issue Custody Code on pass."""
    with get_db() as conn:
        match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not match:
            raise ValueError("Match not found")
        ver = row_to_dict(
            conn.execute("SELECT * FROM verifications WHERE match_id = ?", (match_id,)).fetchone()
        )
        if not ver:
            raise ValueError("Verification challenge not initiated yet")
        if ver["status"] == "locked":
            raise ValueError("Verification locked after max failed attempts")
        if ver["status"] == "passed":
            return ver

        lost_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
        )
        found_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
        )
        org = row_to_dict(
            conn.execute("SELECT * FROM organizations WHERE id = ?", (match["org_id"],)).fetchone()
        )

    questions = parse_json_field(ver["questions_json"], [])
    eval_result = await evaluate_verification_answers(
        found_item=found_it,
        lost_item=lost_it,
        questions=questions,
        answers=answers,
        api_key=api_key,
    )

    new_attempts = int(ver["attempt_count"]) + 1
    passed = bool(eval_result["passed"])
    if passed:
        new_status = "passed"
        custody_code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(6))
        safe_zone = recommend_safe_zone(org, lost_it, found_it)
        match_status = "verified"
    elif new_attempts >= int(ver["max_attempts"]):
        new_status = "locked"
        custody_code = ""
        safe_zone = {}
        match_status = "rejected"
    else:
        new_status = "failed"
        custody_code = ""
        safe_zone = {}
        match_status = "challenged"

    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            """
            UPDATE verifications
            SET answers_json = ?, evaluation_json = ?, confidence_score = ?,
                attempt_count = ?, status = ?, custody_code = ?,
                safe_zone_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(answers),
                json.dumps(eval_result),
                float(eval_result["confidence"]),
                new_attempts,
                new_status,
                custody_code,
                json.dumps(safe_zone),
                now,
                ver["id"],
            ),
        )
        conn.execute(
            "UPDATE matches SET status = ?, updated_at = ? WHERE id = ?",
            (match_status, now, match_id),
        )
        if passed:
            conn.execute(
                "UPDATE items SET status = 'verified' WHERE id IN (?, ?)",
                (lost_it["id"], found_it["id"]),
            )
        updated_ver = row_to_dict(
            conn.execute("SELECT * FROM verifications WHERE id = ?", (ver["id"],)).fetchone()
        )

    log_agent_event(
        org_id=match["org_id"],
        agent_name="Adversarial Verifier Agent" if not passed else "Custody Handoff Agent",
        step_type="verification_passed" if passed else "verification_blocked",
        summary=(
            f"Ownership VERIFIED ({eval_result['confidence']}%)! Unlocked Blind-Vault & issued custody code {custody_code} at {safe_zone.get('name')}."
            if passed
            else f"Verification attempt {new_attempts}/{ver['max_attempts']} scored {eval_result['confidence']}% ({new_status})."
        ),
        match_id=match_id,
        item_id=found_it["id"],
        details=eval_result,
    )

    if passed:
        await dispatch_notification(
            org_id=match["org_id"],
            user_email=lost_it["reporter_email"],
            title=f"Ownership Verified! Custody Code: {custody_code}",
            body=(
                f"Blind-Vault unlocked for '{found_it['title']}'. Meet at {safe_zone.get('name')} "
                f"and share code {custody_code} with the finder/desk."
            ),
            match_id=match_id,
            item_id=lost_it["id"],
        )
        await dispatch_notification(
            org_id=match["org_id"],
            user_email=found_it["reporter_email"],
            title=f"True Owner Verified for '{found_it['title']}'",
            body=(
                f"Claimant {claimant_email} passed AI forensic verification ({eval_result['confidence']}%). "
                f"Confirm custody code {custody_code} at {safe_zone.get('name')} to complete recovery."
            ),
            match_id=match_id,
            item_id=found_it["id"],
        )

    return updated_ver
