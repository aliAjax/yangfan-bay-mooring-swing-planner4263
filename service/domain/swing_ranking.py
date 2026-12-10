"""Build and explain a durable charted mooring summary with live supply and policy versions."""
import json
from ..errors import ServiceError
from collections import Counter

from ..codec import encode, payload_hash
from . import tide_berths as supply, transit_drafts as profiles, arrival_receipts as feedback
from .validation import instant, integer, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS swing_ranking_decisions(
            decision_id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            audience TEXT NOT NULL,
            as_of INTEGER NOT NULL,
            valid_until INTEGER NOT NULL CHECK(valid_until > as_of),
            candidates TEXT NOT NULL,
            exclusions TEXT NOT NULL,
            digest TEXT NOT NULL,
            FOREIGN KEY(request_id, request_revision)
                REFERENCES transit_drafts_revisions(request_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS swing_ranking_decisions_request
        ON swing_ranking_decisions(request_id, audience, as_of)
    """)


from fractions import Fraction
from math import isqrt

MAX_SAMPLE_GAP = 3 * 3600


def minimum_tide(samples, start, stop):
    if not samples[0][0] <= start < stop <= samples[-1][0]:
        return None
    extremes = []
    for (left, height_left), (right, height_right) in zip(samples, samples[1:]):
        first, last = max(start, left), min(stop, right)
        if first >= last:
            continue
        if right - left > MAX_SAMPLE_GAP:
            return None
        rate = Fraction(height_right - height_left, right - left)
        extremes.extend(height_left + (edge - left) * rate for edge in (first, last))
    lowest = min(extremes)
    return lowest.numerator // lowest.denominator


def measure(spec, criteria, now):
    if spec["bay"] != criteria["bay"] or criteria["category"] not in spec["vessels"]:
        return "wrong_bay_or_vessel_class"
    arrival, departure = criteria["arrival"], criteria["departure"]
    if arrival < now:
        return "arrival_passed"
    samples = [(row["at"], row["height_cm"]) for row in spec["tide_samples"]]
    tide = minimum_tide(samples, arrival, departure)
    if tide is None:
        return "uncovered_tide"
    depth = spec["chart_depth"] + tide
    surplus = depth - criteria["draft"]
    if surplus < criteria["margin"]:
        return "shallow_at_low_water"
    footprint = criteria["rode"] + criteria["length"]
    if spec["swing_limit"] < footprint:
        return "swing_limit"
    smallest = spec["swing_limit"] - footprint
    for row in spec["obstacles"]:
        center_distance = isqrt((spec["x"]-row["x"]) ** 2 + (spec["y"]-row["y"]) ** 2)
        gap = center_distance - footprint - row["radius"]
        if gap <= 0:
            return "swing_obstruction"
        smallest = min(smallest, gap)
    walk = isqrt((spec["x"]-criteria["preferred_x"]) ** 2 + (spec["y"]-criteria["preferred_y"]) ** 2)
    return {
        "components": {"depth_margin": min(40, (surplus - criteria["margin"]) // 5),
                       "swing_margin": min(40, smallest // 20), "approach_penalty": -min(25, walk // 100)},
        "details": {"floor_tide_cm": tide, "minimum_depth_cm": depth, "swing_buffer_cm": smallest,
                    "swing_radius_cm": footprint, "arrival": arrival, "departure": departure, "buoy": spec["buoy"]},
    }


def clearance(db, data):
    request = profiles.read(db, data)
    now = instant(data["as_of"], "as_of")
    profiles.require_live(request, now)
    mooring = supply.get(db, token(data["item_id"], "item_id"))
    if mooring["market"] != request["market"] or mooring["status"] != "available":
        return {"eligible": False, "reason": "berth_unavailable"}
    result = measure(mooring["spec"], request["criteria"], now)
    if isinstance(result, str):
        return {"eligible": False, "reason": result}
    return {"eligible": True, **result["details"]}


def require_retained_details(previous, current, now):
    if any(previous.get(key) != current.get(key) for key in ('minimum_depth_cm', 'swing_radius_cm', 'swing_buffer_cm', 'arrival', 'departure', 'buoy')):
        raise ServiceError(409, "decision_details_changed", "The saved recommendation must be regenerated")



def resource_conflict(db, request, details, now):
    rows = db.execute("""
        SELECT b.decision_details
        FROM buoy_reservations_ledger b JOIN tide_berths_revisions s
          ON s.item_id=b.item_id AND s.revision=b.item_revision
        WHERE s.market=? AND b.request_id<>? AND (
            b.state='committed' OR (
                b.state='held' AND b.expires_at>?
                AND b.item_revision=(
                    SELECT max(i.revision) FROM tide_berths_revisions i WHERE i.item_id=b.item_id
                )
                AND b.request_revision=(
                    SELECT max(r.revision) FROM transit_drafts_revisions r WHERE r.request_id=b.request_id
                )
            )
        )
    """, (request["market"], request["request_id"], now))
    for raw in rows:
        other = json.loads(raw["decision_details"])
        if (details['buoy'] == other['buoy']
                and details['arrival'] < other['departure'] and other['arrival'] < details['departure']):
            return True
    return False



def available_units(db, item, now):
    used = db.execute("""
        SELECT coalesce(sum(units),0) FROM buoy_reservations_ledger
        WHERE item_id=? AND (
            state='committed' OR
            (state='held' AND expires_at>? AND item_revision=?)
        )
    """, (item["item_id"], now, item["revision"])).fetchone()[0]
    return max(0, item["capacity"] - used)


def evaluate(db, request, now):
    candidates = []
    exclusions = Counter()
    for item in supply.latest(db, request["market"]):
        if item["status"] != "available":
            exclusions[item["status"]] += 1
            continue
        remaining = available_units(db, item, now)
        if remaining < request["units"]:
            exclusions["capacity"] += 1
            continue
        assessment = measure(item["spec"], request["criteria"], now)
        if isinstance(assessment, str):
            exclusions[assessment] += 1
            continue
        if resource_conflict(db, request, assessment["details"], now):
            exclusions["overlapping_reservation"] += 1
            continue
        components = assessment["components"]
        components["operating_history"] = feedback.adjustment(db, item, now)
        candidates.append({"item_id": item["item_id"], "item_revision": item["revision"],
                           "score": sum(components.values()), "remaining": remaining,
                           "components": components, "details": assessment["details"]})
    candidates.sort(key=lambda candidate: (-candidate["score"], candidate["item_id"]))
    return candidates, dict(exclusions)


def read(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    row = db.execute(
        "SELECT * FROM swing_ranking_decisions WHERE decision_id=? AND audience=?", (identity, audience)
    ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_decision", f"No charted mooring summary for that audience")
    decision = dict(row)
    decision["candidates"] = json.loads(decision["candidates"])
    decision["exclusions"] = json.loads(decision["exclusions"])
    return public_result(decision)


def public_result(decision):
    result = {key: value for key, value in decision.items() if key not in {"audience", "digest"}}
    result["item_ids"] = [candidate["item_id"] for candidate in result["candidates"]]
    return result


def issue(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    request_id = token(data["request_id"], "request_id")
    now = instant(data["as_of"], "as_of")
    limit = integer(data.get("limit", 5), "limit", 1, 25)
    expected = data.get("request_revision")
    if expected is not None:
        expected = integer(expected, "request_revision", 1, 1000000)
    criteria_key = payload_hash([audience, request_id, now, limit, expected])
    stored = db.execute("SELECT audience,digest FROM swing_ranking_decisions WHERE decision_id=?",
                        (identity,)).fetchone()
    if stored:
        if tuple(stored) != (audience, criteria_key):
            raise ServiceError(409, "decision_conflict", "Decision identifiers cannot be reused")
        return read(db, data)
    request = profiles.authorize(profiles.get(db, request_id), audience)
    profiles.require_live(request, now)
    if expected is not None and expected != request["revision"]:
        raise ServiceError(409, "stale_request", "Refresh the transit application first")
    candidates, exclusions = evaluate(db, request, now)
    expiry = min(now + 600, request["valid_until"])
    candidates = candidates[:limit]
    db.execute("INSERT INTO swing_ranking_decisions VALUES(?,?,?,?,?,?,?,?,?)",
               (identity, request_id, request["revision"], audience, now, expiry,
                encode(candidates), encode(exclusions), criteria_key))
    return read(db, data)


def diagnose(db, data):
    request = profiles.read(db, data)
    now = instant(data["as_of"], "as_of")
    profiles.require_live(request, now)
    candidates, exclusions = evaluate(db, request, now)
    return {"request_revision": request["revision"], "eligible": len(candidates),
            "leading_score": candidates[0]["score"] if candidates else None,
            "exclusions": exclusions}


def decision_drift(db, data):
    old = read(db, data)
    request = profiles.authorize(profiles.get(db, old["request_id"]), data["audience"])
    now = instant(data["as_of"], "as_of")
    if now < old["as_of"]:
        raise ValueError("Drift checks cannot precede the original decision")
    profiles.require_live(request, now)
    candidates, _ = evaluate(db, request, now)
    versions = {x["item_id"]: x["item_revision"] for x in candidates}
    stale = [item["item_id"] for item in old["candidates"]
             if versions.get(item["item_id"]) != item["item_revision"]]
    return {"decision_id": old["decision_id"], "request_changed": old["request_revision"] != request["revision"],
            "stale_items": stale, "expired": now >= old["valid_until"]}
