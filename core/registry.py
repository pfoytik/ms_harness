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



DEFAULT_GROUPS = None  # None -> quartiles over sorted input ids; config may override via explore_groups


def _groups_for(input_ids, groups=None):
    """Map input id -> group label. groups: dict label -> list of ids (from config)."""
    if groups:
        gmap = {}
        for label, ids in groups.items():
            for i in ids:
                gmap[str(i)] = label
        return gmap
    ids = sorted(input_ids, key=lambda s: (len(s), s))
    n = len(ids)
    gmap = {}
    for i, pid in enumerate(ids):
        gmap[pid] = f"g{min(3, (4 * i) // max(n, 1)) + 1}"
    return gmap


def describe(inputs: dict, resilience: float | None, sp: float | None,
             nominal: float = 0.0, groups: dict | None = None) -> dict:
    """Descriptor of a critical scenario for archive/coverage purposes.

    Axes: SP decile (surprise), resilience band, dominant input group
    (the group whose members are most elevated above nominal, mean elevation).
    """
    sp_d = min(9, int((sp or 0.0) * 10)) if sp is not None else None
    if resilience is None:
        band = None
    elif resilience <= 10:
        band = "le10"
    elif resilience <= 25:
        band = "10-25"
    elif resilience <= 50:
        band = "25-50"
    else:
        band = "gt50"
    gmap = _groups_for(list(inputs), groups)
    elev = {}
    for pid, v in inputs.items():
        g = gmap.get(str(pid))
        if g is None:
            continue
        elev[g] = elev.get(g, 0.0) + (float(v) - nominal)
    top_group = max(elev, key=elev.get) if elev else None
    key = f"sp{sp_d}|{band}|{top_group}"
    return {"key": key, "sp_decile": sp_d, "res_band": band, "top_group": top_group}


def _ensure_descriptor_col(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(critical_scenarios)").fetchall()]
    if "descriptor" not in cols:
        conn.execute("ALTER TABLE critical_scenarios ADD COLUMN descriptor TEXT")


def archive_stats(db_path: str) -> dict:
    """Coverage summary of the critical-scenario archive for the explore loop."""
    conn = _connect(db_path)
    _ensure_descriptor_col(conn)
    rows = conn.execute("SELECT descriptor FROM critical_scenarios").fetchall()
    conn.close()
    cells = {}
    for r in rows:
        if not r["descriptor"]:
            continue
        try:
            key = json.loads(r["descriptor"])["key"]
        except Exception:
            continue
        cells[key] = cells.get(key, 0) + 1
    return {
        "total_with_descriptor": sum(cells.values()),
        "cells_filled": len(cells),
        "cells": cells,
    }


def register_critical(db_path: str, inputs: dict, *,
                      resilience: float | None = None,
                      sp: float | None = None,
                      z_score: float | None = None,
                      in_box: bool = False,
                      metric: str | None = None,
                      sweep_id: int | None = None,
                      source: str = "sweep",
                      drivers: list | None = None,
                      groups: dict | None = None,
                      nominal: float = 0.0) -> tuple[int, bool]:
    """Register one critical scenario. Returns (cs_id, created)."""
    uid = scenario_uid(inputs)
    desc = describe(inputs, resilience, sp, nominal=nominal, groups=groups)
    conn = _connect(db_path)
    _ensure_descriptor_col(conn)
    row = conn.execute("SELECT cs_id FROM critical_scenarios WHERE scenario_uid=?", (uid,)).fetchone()
    if row:
        # refresh metadata; keep original discovery, note we saw it again
        conn.execute(
            "UPDATE critical_scenarios SET sp=COALESCE(?, sp), z_score=COALESCE(?, z_score),"
            " in_box=MAX(in_box, ?), sweep_id=COALESCE(?, sweep_id), descriptor=? WHERE cs_id=?",
            (sp, z_score, 1 if in_box else 0, sweep_id, json.dumps(desc), row["cs_id"]),
        )
        conn.commit()
        conn.close()
        return row["cs_id"], False
    cur = conn.execute(
        "INSERT INTO critical_scenarios (scenario_uid, sweep_id, source, metric, resilience,"
        " sp, z_score, in_box, inputs_json, drivers_json, discovered_at, descriptor)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, sweep_id, source, metric, resilience, sp, z_score,
         1 if in_box else 0,
         json.dumps(inputs, sort_keys=True),
         json.dumps(drivers) if drivers else None,
         _now(), json.dumps(desc)),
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
