"""
Critical-scenario registry — increment 3.

Every critical scenario the harness observes gets cataloged here, regardless of
how weak its signal is. This is a *documentation* layer: no verdicts, no
gating, no deletion. Deduplicated by scenario_uid = sha1 of the input
signature rounded to 6 decimals (same scenario re-observed in another sweep
updates last-seen metadata instead of duplicating).
"""

import hashlib
import json

from core.store import _connect, _now


def scenario_uid(inputs: dict, decimals: int = 6) -> str:
    canon = {str(k): round(float(v), decimals) for k, v in inputs.items()}
    blob = json.dumps(canon, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(blob.encode()).hexdigest()


def register_critical(db_path: str, inputs: dict, *,
                      resilience: float | None = None,
                      sp: float | None = None,
                      z_score: float | None = None,
                      in_box: bool = False,
                      metric: str | None = None,
                      sweep_id: int | None = None,
                      source: str = "sweep",
                      drivers: list | None = None) -> tuple[int, bool]:
    """Register one critical scenario. Returns (cs_id, created)."""
    uid = scenario_uid(inputs)
    conn = _connect(db_path)
    row = conn.execute("SELECT cs_id FROM critical_scenarios WHERE scenario_uid=?", (uid,)).fetchone()
    if row:
        # refresh metadata; keep original discovery, note we saw it again
        conn.execute(
            "UPDATE critical_scenarios SET sp=COALESCE(?, sp), z_score=COALESCE(?, z_score),"
            " in_box=MAX(in_box, ?), sweep_id=COALESCE(?, sweep_id) WHERE cs_id=?",
            (sp, z_score, 1 if in_box else 0, sweep_id, row["cs_id"]),
        )
        conn.commit()
        conn.close()
        return row["cs_id"], False
    cur = conn.execute(
        "INSERT INTO critical_scenarios (scenario_uid, sweep_id, source, metric, resilience,"
        " sp, z_score, in_box, inputs_json, drivers_json, discovered_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (uid, sweep_id, source, metric, resilience, sp, z_score,
         1 if in_box else 0,
         json.dumps(inputs, sort_keys=True),
         json.dumps(drivers) if drivers else None,
         _now()),
    )
    cs_id = cur.lastrowid
    conn.commit()
    conn.close()
    return cs_id, True


def list_criticals(db_path: str, limit: int = 50, order: str = "sp") -> list[dict]:
    order_col = {"sp": "sp", "resilience": "resilience", "recent": "discovered_at", "id": "cs_id"}.get(order, "sp")
    nulls = "NULLS LAST" if order_col != "resilience" else "NULLS LAST"
    conn = _connect(db_path)
    rows = conn.execute(
        f"SELECT * FROM critical_scenarios ORDER BY {order_col} {'ASC' if order_col=='resilience' else 'DESC'} {nulls} LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def critical_stats(db_path: str) -> dict:
    conn = _connect(db_path)
    total = conn.execute("SELECT COUNT(*) AS n FROM critical_scenarios").fetchone()["n"]
    in_box = conn.execute("SELECT COUNT(*) AS n FROM critical_scenarios WHERE in_box=1").fetchone()["n"]
    by_source = {r["source"]: r["n"] for r in conn.execute(
        "SELECT source, COUNT(*) AS n FROM critical_scenarios GROUP BY source").fetchall()}
    sp = conn.execute(
        "SELECT MIN(sp) AS mn, AVG(sp) AS avg, MAX(sp) AS mx FROM critical_scenarios WHERE sp IS NOT NULL"
    ).fetchone()
    sp_hist = conn.execute(
        "SELECT CASE WHEN sp < 0.25 THEN '<0.25' WHEN sp < 0.5 THEN '0.25-0.5' "
        "WHEN sp < 0.75 THEN '0.5-0.75' ELSE '>=0.75' END AS bucket, COUNT(*) AS n "
        "FROM critical_scenarios WHERE sp IS NOT NULL GROUP BY bucket"
    ).fetchall()
    conn.close()
    return {
        "total": total,
        "in_box": in_box,
        "by_source": by_source,
        "sp_min": sp["mn"], "sp_avg": sp["avg"], "sp_max": sp["mx"],
        "sp_histogram": {r["bucket"]: r["n"] for r in sp_hist},
    }
