"""Exclusive typesetting occupations for historical photo negatives.

An occupation reserves a negative for one journal over a half-open print-day
window ``[print_day, until)``.  Plans of the *same* journal never conflict, even
when they land on different pages; only two distinct journals may not hold
overlapping windows on the same negative.  Edition ("版次") and page ("版页")
are recorded on the plan but deliberately take no part in overlap detection.

A late exclusivity license never displaces an already signed receipt: the first
commitment keeps its slot and the arriving license is deferred over every
overlapping window, with the resulting cost reported back to its journal.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, releases


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS negative_occupations (
        shelf TEXT NOT NULL REFERENCES live_shelf(id), plan TEXT NOT NULL,
        negative TEXT NOT NULL, journal TEXT NOT NULL, edition TEXT NOT NULL,
        page INTEGER NOT NULL, print_day INTEGER NOT NULL, until_day INTEGER NOT NULL,
        actor TEXT NOT NULL, clock INTEGER NOT NULL, receipt TEXT NOT NULL,
        PRIMARY KEY(shelf,plan),
        UNIQUE(shelf,negative,journal,edition,page,print_day,until_day)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS occupation_lookup
        ON negative_occupations(shelf,negative,print_day,until_day)""")
    db.execute("""CREATE TABLE IF NOT EXISTS negative_exclusivity (
        shelf TEXT NOT NULL REFERENCES live_shelf(id), license TEXT NOT NULL,
        negative TEXT NOT NULL, journal TEXT NOT NULL,
        requested_from INTEGER NOT NULL, requested_until INTEGER NOT NULL,
        effective_from INTEGER NOT NULL, effective_until INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('active','deferred')),
        actor TEXT NOT NULL, clock INTEGER NOT NULL,
        blockers TEXT NOT NULL, receipt TEXT NOT NULL,
        PRIMARY KEY(shelf,license),
        UNIQUE(shelf,negative,journal,requested_from,requested_until)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS exclusivity_lookup
        ON negative_exclusivity(shelf,negative,effective_from,effective_until)""")


def _window(raw, low=0, high=366):
    if "print_day" not in raw or "until" not in raw:
        raise ValueError("Expected print_day and until window endpoints")
    start = releases.integer(raw["print_day"], low, high - 1)
    return start, releases.integer(raw["until"], start + 1, high)


def _holder(row):
    return {"kind": "occupation", "journal": row["journal"], "edition": row["edition"],
            "page": row["page"], "negative": row["negative"],
            "print_day": row["print_day"], "until": row["until_day"],
            "occupied_until": row["until_day"] - 1, "actor": row["actor"], "clock": row["clock"],
            "receipt": row["receipt"]}


def _license_holder(row):
    return {"kind": "exclusivity", "license": row["license"], "journal": row["journal"],
            "negative": row["negative"], "state": row["state"],
            "print_day": row["effective_from"], "until": row["effective_until"],
            "occupied_until": row["effective_until"] - 1,
            "requested": {"from": row["requested_from"], "until": row["requested_until"]},
            "actor": row["actor"], "clock": row["clock"], "receipt": row["receipt"]}


def _occupation_blockers(db, shelf, negative, journal, start, until):
    rows = db.execute("""SELECT * FROM negative_occupations
                         WHERE shelf=? AND negative=? AND journal<>?
                           AND print_day<? AND until_day>?
                         ORDER BY print_day, until_day, journal, edition, page""",
                      (shelf, negative, journal, until, start)).fetchall()
    return [_holder(row) for row in rows]


def _license_blockers(db, shelf, negative, journal, start, until):
    # A license only exerts exclusivity inside its surviving effective window;
    # a fully covered license stores an empty window (from == until) and blocks nothing.
    rows = db.execute("""SELECT * FROM negative_exclusivity
                         WHERE shelf=? AND negative=? AND journal<>?
                           AND effective_until>effective_from
                           AND effective_from<? AND effective_until>?
                         ORDER BY effective_from, effective_until, journal, license""",
                      (shelf, negative, journal, until, start)).fetchall()
    return [_license_holder(row) for row in rows]


def _free_segments(start, until, covered):
    """Return the uncovered half-open windows inside [start, until)."""
    merged = []
    for blocker in sorted(covered, key=lambda item: (item["print_day"], item["until"])):
        left, right = max(start, blocker["print_day"]), min(until, blocker["until"])
        if left >= right:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    segments, cursor = [], start
    for left, right in merged:
        if cursor < left:
            segments.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < until:
        segments.append((cursor, until))
    return segments


def _replay(db, shelf, plan):
    row = db.execute("SELECT * FROM negative_occupations WHERE shelf=? AND plan=?",
                     (shelf, plan)).fetchone()
    if row is None:
        return None
    return {"plan": row["plan"], "receipt": row["receipt"], "replayed": True,
            "decision": "held", "negative": row["negative"], "journal": row["journal"],
            "edition": row["edition"], "page": row["page"],
            "print_day": row["print_day"], "until": row["until_day"],
            "occupied_until": row["until_day"] - 1,
            "holder": {"journal": row["journal"], "edition": row["edition"], "page": row["page"],
                       "actor": row["actor"]}}


def submit_plan(db, raw):
    releases.fields(raw, ("shelf", "actor", "plan", "negative", "journal", "edition",
                          "page", "print_day", "until"))
    shelf = releases.head(db, raw["shelf"])
    actor = releases.key(raw["actor"])
    plan, negative = releases.key(raw["plan"]), releases.key(raw["negative"])
    journal, edition = releases.key(raw["journal"]), releases.key(raw["edition"])
    page = releases.integer(raw["page"], 1, 255)
    start, until = _window(raw)
    cached = _replay(db, shelf["id"], plan)
    if cached is not None:
        signature = (cached["negative"], cached["journal"], cached["edition"], cached["page"],
                     cached["print_day"], cached["until"])
        if signature != (negative, journal, edition, page, start, until):
            raise ServiceError(409, "plan_conflict", "Plan identifier already reserves a different slot")
        return cached
    # A new plan represents a live operator: verify the current profile before writing.
    audiences.require(db, shelf, actor)
    blockers = _occupation_blockers(db, shelf["id"], negative, journal, start, until)
    blockers += _license_blockers(db, shelf["id"], negative, journal, start, until)
    if blockers:
        raise ServiceError(409, "negative_occupied",
                           "Another journal already occupies this negative over an overlapping day window",
                           {"negative": negative, "blockers": blockers})
    receipt = payload_hash({"shelf": shelf["id"], "plan": plan, "negative": negative, "journal": journal,
                            "edition": edition, "page": page, "print_day": start, "until": until})
    db.execute("""INSERT INTO negative_occupations
        (shelf,plan,negative,journal,edition,page,print_day,until_day,actor,clock,receipt)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
               (shelf["id"], plan, negative, journal, edition, page, start, until,
                actor, shelf["clock"], receipt))
    return {"plan": plan, "receipt": receipt, "replayed": False, "decision": "held",
            "negative": negative, "journal": journal, "edition": edition, "page": page,
            "print_day": start, "until": until, "occupied_until": until - 1,
            "holder": {"journal": journal, "edition": edition, "page": page, "actor": actor}}


def _covered_windows(start, until, blockers):
    merged = []
    for blocker in blockers:
        left, right = max(start, blocker["print_day"]), min(until, blocker["until"])
        if left >= right:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return [tuple(pair) for pair in merged]


def register_exclusivity(db, raw):
    releases.fields(raw, ("shelf", "actor", "license", "negative", "journal",
                          "print_day", "until"))
    shelf = releases.head(db, raw["shelf"])
    actor = releases.key(raw["actor"])
    license_id, negative = releases.key(raw["license"]), releases.key(raw["negative"])
    journal = releases.key(raw["journal"])
    start, until = _window(raw)
    previous = db.execute("SELECT * FROM negative_exclusivity WHERE shelf=? AND license=?",
                          (shelf["id"], license_id)).fetchone()
    if previous is not None:
        signature = (previous["negative"], previous["journal"], previous["requested_from"],
                     previous["requested_until"])
        if signature != (negative, journal, start, until):
            raise ServiceError(409, "license_conflict",
                               "License identifier already reserves a different exclusivity scope")
        return {"license": license_id, "receipt": previous["receipt"], "replayed": True,
                "decision": previous["state"], "negative": negative, "journal": journal,
                "state": previous["state"],
                "requested": {"from": start, "until": until},
                "effective": {"from": previous["effective_from"], "until": previous["effective_until"]},
                "blocked_by": json.loads(previous["blockers"])}
    audiences.require(db, shelf, actor)
    # Occupations signed before the license arrived always keep their committed slot;
    # an earlier exclusivity from another journal keeps its surviving window too.
    occupations = _occupation_blockers(db, shelf["id"], negative, journal, start, until)
    rivals = _license_blockers(db, shelf["id"], negative, journal, start, until)
    blockers = occupations + rivals
    segments = _free_segments(start, until, blockers)
    if segments:
        effective_from, effective_until = max(segments, key=lambda pair: pair[1] - pair[0])
    else:
        effective_from, effective_until = start, start
    # The license stays active only when its full requested window remains enforceable.
    state = "active" if segments == [(start, until)] else "deferred"
    receipt = payload_hash({"shelf": shelf["id"], "license": license_id, "negative": negative,
                            "journal": journal, "print_day": start, "until": until})
    db.execute("""INSERT INTO negative_exclusivity
        (shelf,license,negative,journal,requested_from,requested_until,effective_from,
         effective_until,state,actor,clock,blockers,receipt)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (shelf["id"], license_id, negative, journal, start, until, effective_from,
                effective_until, state, actor, shelf["clock"], encode(blockers), receipt))
    response = {"license": license_id, "receipt": receipt, "replayed": False, "decision": state,
                "negative": negative, "journal": journal, "state": state,
                "requested": {"from": start, "until": until},
                "effective": {"from": effective_from, "until": effective_until},
                "blocked_by": blockers}
    if state == "deferred":
        covered = _covered_windows(start, until, blockers)
        response["cost"] = {
            "journal": journal,
            "lost_windows": [{"from": left, "until": right} for left, right in covered],
            "kept_by_first_commitment": [
                {"journal": item["journal"], "print_day": item["print_day"], "until": item["until"],
                 "occupied_until": item["occupied_until"]}
                for item in blockers if item["kind"] == "occupation"],
            "message": "晚到独占许可不能覆盖先签回执；先签刊保留其已承诺档期，本许可仅在剩余日窗生效。",
        }
    return response


def inspect(db, raw):
    releases.fields(raw, ("shelf", "negative"), ("journal",))
    shelf = releases.head(db, raw["shelf"])
    negative = releases.key(raw["negative"])
    journal = releases.key(raw["journal"]) if "journal" in raw else None
    if journal is None:
        occupation_rows = db.execute("""SELECT * FROM negative_occupations WHERE shelf=? AND negative=?
                                        ORDER BY print_day, journal, edition, page""",
                                     (shelf["id"], negative)).fetchall()
        license_rows = db.execute("""SELECT * FROM negative_exclusivity WHERE shelf=? AND negative=?
                                     ORDER BY effective_from, journal, license""",
                                  (shelf["id"], negative)).fetchall()
    else:
        occupation_rows = db.execute("""SELECT * FROM negative_occupations
                                        WHERE shelf=? AND negative=? AND journal=?
                                        ORDER BY print_day, edition, page""",
                                     (shelf["id"], negative, journal)).fetchall()
        license_rows = db.execute("""SELECT * FROM negative_exclusivity
                                     WHERE shelf=? AND negative=? AND journal=?
                                     ORDER BY effective_from, license""",
                                  (shelf["id"], negative, journal)).fetchall()
    return {"shelf": shelf["id"], "negative": negative, "clock": shelf["clock"],
            "occupations": [_holder(row) for row in occupation_rows],
            "exclusivity": [_license_holder(row) for row in license_rows]}
