"""
Findings ledger — Tier 0 lifecycle for harness findings.

A finding is a falsifiable claim emitted by an analyzer (or added manually).
It moves proposed -> testing -> confirmed | refuted | contested based on
automated refutation checks recorded in finding_checks.

Verdict rule (increment 1, pre-registered, simple on purpose):
  - any decisive check FAILS            -> refuted
  - >=2 decisive checks PASS, none fail -> confirmed
  - otherwise                            -> contested (only state that may reach a human)

Additive only: new tables, no changes to existing harness behavior.
"""

import json
from datetime import datetime, timezone

from core.store import _connect, _now

VALID_KINDS = {"prim_box", "counterfactual", "attribution", "threshold_ladder_rung", "manual"}
VALID_STATUSES = {"proposed", "testing", "confirmed", "refuted", "contested"}
VALID_CHECK_TYPES = {"replicate", "ablate", "counterfactual", "model_swap", "manual"}
VALID_CHECK_STATUSES = {"pending", "pass", "fail", "inconclusive"}


def add_finding(db_path: str, kind: str, title: str, claim: str,
                evidence: dict | None = None, provenance: dict | None = None) -> int:
    if kind not in VALID_KINDS:
        raise ValueError(f"kind must be one of {sorted(VALID_KINDS)}")
    conn = _connect(db_path)
    now = _now()
    cur = conn.execute(
        "INSERT INTO findings_ledger (kind, title, claim, status, evidence_json, provenance_json, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (kind, title, claim, "proposed",
         json.dumps(evidence) if evidence else None,
         json.dumps(provenance) if provenance else None,
         now, now),
    )
    fid = cur.lastrowid
    conn.commit()
    conn.close()
    return fid


def add_check(db_path: str, finding_id: int, check_type: str,
              status: str = "pending", decisive: bool = True,
              detail: dict | None = None) -> int:
    if check_type not in VALID_CHECK_TYPES:
        raise ValueError(f"check_type must be one of {sorted(VALID_CHECK_TYPES)}")
    if status not in VALID_CHECK_STATUSES:
        raise ValueError(f"status must be one of {sorted(VALID_CHECK_STATUSES)}")
    conn = _connect(db_path)
    now = _now()
    cur = conn.execute(
        "INSERT INTO finding_checks (finding_id, check_type, decisive, status, detail_json, created_at, completed_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (finding_id, check_type, 1 if decisive else 0, status,
         json.dumps(detail) if detail else None,
         now, now if status != "pending" else None),
    )
    # bump finding to testing once it has any check
    conn.execute(
        "UPDATE findings_ledger SET status='testing', updated_at=? WHERE finding_id=? AND status='proposed'",
        (now, finding_id),
    )
    cid = cur.lastrowid
    conn.commit()
    conn.close()
    resolve_finding(db_path, finding_id)
    return cid


def resolve_finding(db_path: str, finding_id: int) -> str | None:
    """Apply the pre-registered verdict rule. Returns the new status (or None if unchanged/unresolvable)."""
    conn = _connect(db_path)
    row = conn.execute("SELECT status FROM findings_ledger WHERE finding_id=?", (finding_id,)).fetchone()
    if row is None:
        conn.close()
        return None
    checks = conn.execute(
        "SELECT status, decisive FROM finding_checks WHERE finding_id=?", (finding_id,)
    ).fetchall()
    decisive = [c for c in checks if c["decisive"]]
    passes = sum(1 for c in decisive if c["status"] == "pass")
    fails = sum(1 for c in decisive if c["status"] == "fail")
    recorded = sum(1 for c in decisive if c["status"] in ("pass", "fail", "inconclusive"))

    if fails >= 1:
        new_status = "refuted"
    elif passes >= 2:
        new_status = "confirmed"
    elif recorded >= 2:
        # enough decisive evidence on record but it neither refutes nor confirms
        new_status = "contested"
    else:
        new_status = None  # still awaiting checks -> stays in current status

    if new_status and new_status != row["status"]:
        now = _now()
        conn.execute(
            "UPDATE findings_ledger SET status=?, updated_at=?, resolved_at=? WHERE finding_id=?",
            (new_status, now, now, finding_id),
        )
        conn.commit()
    conn.close()
    return new_status


def list_findings(db_path: str, status: str | None = None) -> list[dict]:
    conn = _connect(db_path)
    if status:
        rows = conn.execute(
            "SELECT * FROM findings_ledger WHERE status=? ORDER BY finding_id", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM findings_ledger ORDER BY finding_id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_finding(db_path: str, finding_id: int) -> dict | None:
    conn = _connect(db_path)
    row = conn.execute("SELECT * FROM findings_ledger WHERE finding_id=?", (finding_id,)).fetchone()
    if row is None:
        conn.close()
        return None
    finding = dict(row)
    checks = conn.execute(
        "SELECT * FROM finding_checks WHERE finding_id=? ORDER BY check_id", (finding_id,)
    ).fetchall()
    finding["checks"] = [dict(c) for c in checks]
    conn.close()
    return finding


def digest(db_path: str, days: int = 7) -> dict:
    """Counts by status for findings touched in the last N days, plus contested items."""
    conn = _connect(db_path)
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    rows = conn.execute("SELECT * FROM findings_ledger").fetchall()
    counts, recent, contested = {}, [], []
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        try:
            ts = datetime.fromisoformat(r["updated_at"]).timestamp()
        except ValueError:
            ts = 0
        if ts >= cutoff:
            recent.append(dict(r))
        if r["status"] == "contested":
            contested.append(dict(r))
    conn.close()
    return {"counts": counts, "recent": recent, "contested": contested, "days": days}
