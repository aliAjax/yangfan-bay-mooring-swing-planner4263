"""Versioned tidal bay berth editions and reservable supply."""
import json

from ..codec import encode
from ..errors import ServiceError
from .validation import instant, integer, labels, number_map, one_of, span, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS tide_berths_revisions (
            item_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0),
            market TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('available','suspended','retired')),
            capacity INTEGER NOT NULL CHECK(capacity >= 0),
            spec TEXT NOT NULL,
            PRIMARY KEY(item_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS tide_berths_revisions_market_status
        ON tide_berths_revisions(market, status, item_id, revision)
    """)


def validate_spec(spec):
    raw = spec["tide_samples"]
    if not isinstance(raw, list) or not 2 <= len(raw) <= 32:
        raise ValueError("Provide 2–32 tide envelope samples")
    samples = [{"at": instant(row["at"], "at"), "height_cm": integer(row["height_cm"], "height_cm", -600, 1500)}
               for row in raw]
    samples.sort(key=lambda row: row["at"])
    if any(left["at"] == right["at"] for left, right in zip(samples, samples[1:])):
        raise ValueError("Tide timestamps cannot repeat")
    circles = spec.get("obstacles", [])
    if not isinstance(circles, list) or len(circles) > 24:
        raise ValueError("Provide at most 24 obstacle exclusion circles")
    occupied = [{
        "name": token(row["name"], "obstacle"), "x": integer(row["x"], "x", -500000, 500000),
        "y": integer(row["y"], "y", -500000, 500000), "radius": integer(row["radius"], "radius", 1, 20000),
    } for row in circles]
    if len({row["name"] for row in occupied}) != len(occupied):
        raise ValueError("Exclusion circles must have distinct identifiers")
    return {"bay": token(spec["bay"], "bay"), "buoy": token(spec["buoy"], "buoy"),
            "vessels": labels(spec["vessels"], "vessels", 8),
            "x": integer(spec["x"], "x", -500000, 500000), "y": integer(spec["y"], "y", -500000, 500000),
            "chart_depth": integer(spec["chart_depth"], "chart_depth", 1, 9000),
            "swing_limit": integer(spec["swing_limit"], "swing_limit", 1, 20000),
            "tide_samples": samples, "obstacles": sorted(occupied, key=lambda row: row["name"])}


def item_for(row):
    item = dict(row)
    item["spec"] = json.loads(item["spec"])
    return item


def get(db, item_id, revision=None):
    if revision is None:
        row = db.execute(
            "SELECT * FROM tide_berths_revisions WHERE item_id=? ORDER BY revision DESC LIMIT 1",
            (item_id,),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM tide_berths_revisions WHERE item_id=? AND revision=?", (item_id, revision)
        ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_supply", f"No mooring buoy version for {item_id}")
    return item_for(row)


def current_or_empty(db, item_id):
    try:
        return get(db, item_id)
    except ServiceError as exc:
        if exc.code != "unknown_supply":
            raise
        return None


def publish(db, data):
    item_id = token(data["item_id"], "item_id")
    market = token(data["market"], "market")
    revision = integer(data["revision"], "revision", 1, 1000000)
    capacity = integer(data["capacity"], "capacity", 0, 1000)
    status = one_of(data.get("status", "available"), "status", ("available", "suspended", "retired"))
    spec = validate_spec(data["spec"])
    incoming = dict(item_id=item_id, market=market, revision=revision, status=status,
                    capacity=capacity, spec=spec)
    previous = current_or_empty(db, item_id)
    if previous == incoming:
        return {**previous, "changed": False}
    expected = previous["revision"] + 1 if previous else 1
    if revision != expected:
        raise ServiceError(409, "supply_version_conflict", f"Expected revision {expected}")
    if previous and previous["status"] == "retired":
        raise ServiceError(409, "retired_supply", "Retired supply identifiers cannot be reopened")
    if previous and previous["market"] != market:
        raise ServiceError(409, "market_conflict", "Market reassignment requires a new identifier")
    used = db.execute(
        "SELECT coalesce(sum(units),0) FROM buoy_reservations_ledger WHERE item_id=? AND state='committed'",
        (item_id,),
    ).fetchone()[0]
    if used > capacity:
        raise ServiceError(409, "capacity_conflict", "Capacity would undercut committed units")
    db.execute("INSERT INTO tide_berths_revisions VALUES(?,?,?,?,?,?)",
               (item_id, revision, market, status, capacity, encode(spec)))
    return {**incoming, "changed": True}


def latest(db, market):
    rows = db.execute("""
        SELECT r.* FROM tide_berths_revisions r
        WHERE r.market=? AND r.revision=(
            SELECT max(v.revision) FROM tide_berths_revisions v WHERE v.item_id=r.item_id
        )
        ORDER BY r.item_id
    """, (market,))
    return [item_for(row) for row in rows]


def history(db, data):
    item_id = token(data["item_id"], "item_id")
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    get(db, item_id)
    rows = db.execute(
        "SELECT * FROM tide_berths_revisions WHERE item_id=? ORDER BY revision DESC LIMIT ?", (item_id, limit),
    )
    return {"item_id": item_id, "versions": [item_for(row) for row in rows]}


def read(db, data):
    item_id = token(data["item_id"], "item_id")
    version = data.get("revision")
    if version is not None:
        version = integer(version, "revision", 1, 1000000)
    return get(db, item_id, version)


def supersede(db, data):
    item_id = token(data["item_id"], "item_id")
    expected = integer(data["expected_revision"], "expected_revision", 1, 1000000)
    current = get(db, item_id)
    if current["revision"] != expected:
        raise ServiceError(409, "supply_version_conflict", "Reload the current supply revision")
    status = one_of(data["status"], "status", ("available", "suspended", "retired"))
    if current["status"] == status:
        return {**current, "changed": False}
    return publish(db, {**current, "revision": expected + 1, "status": status})


def operating_summary(db, data):
    market = token(data["market"], "market")
    states = {state: 0 for state in ("available", "suspended", "retired")}
    by_label = {}
    total_capacity = 0
    for item in latest(db, market):
        states[item["status"]] += 1
        if item["status"] == "available":
            total_capacity += item["capacity"]
            for label in item["spec"]["vessels"]:
                by_label[label] = by_label.get(label, 0) + item["capacity"]
    return {"market": market, "states": states, "capacity": total_capacity, "coverage": by_label}
