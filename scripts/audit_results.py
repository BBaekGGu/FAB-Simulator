"""Read-only conservation and time-accounting checks for a completed run."""
import argparse
import json
import sqlite3
from pathlib import Path


def audit(path, run_id=None):
    with sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True) as db:
        if run_id is None:
            row = db.execute("SELECT run_id FROM runs WHERE status='complete' ORDER BY rowid DESC LIMIT 1").fetchone()
            if row is None:
                raise ValueError("No completed run")
            run_id = row[0]
        duration, status = db.execute("SELECT duration,status FROM runs WHERE run_id=?", (run_id,)).fetchone()
        assert status == "complete"
        released, done, wip = db.execute("SELECT COUNT(*),COUNT(completed),SUM(completed IS NULL) FROM lots WHERE run_id=?", (run_id,)).fetchone()
        wip = wip or 0
        assert released == done + wip
        event_counts = dict(db.execute("SELECT event,COUNT(*) FROM events WHERE run_id=? GROUP BY event", (run_id,)))
        assert event_counts.get("LOT_RELEASE", 0) == released
        assert event_counts.get("LOT_COMPLETE", 0) == done
        intervals = db.execute("SELECT eqp_id,SUM(end-start) FROM equipment_states WHERE run_id=? GROUP BY eqp_id", (run_id,)).fetchall()
        physical = db.execute("SELECT COUNT(*) FROM equipment WHERE run_id=?", (run_id,)).fetchone()[0]
        assert len(intervals) == physical
        assert all(abs(total - duration) < 1e-4 for _, total in intervals)
        overlaps = db.execute("""SELECT COUNT(*) FROM (
            SELECT start,LAG(end) OVER(PARTITION BY eqp_id ORDER BY start,end) previous
            FROM equipment_states WHERE run_id=?) WHERE start < previous - 0.000001""", (run_id,)).fetchone()[0]
        assert overlaps == 0
        rework_duplicates = db.execute("""SELECT COUNT(*) FROM (
            SELECT lot_id,step,COUNT(*) n FROM events WHERE run_id=? AND event='REWORK'
            GROUP BY lot_id,step HAVING n>1)""", (run_id,)).fetchone()[0]
        assert rework_duplicates == 0
        invalid_cqt = db.execute("SELECT COUNT(*) FROM events WHERE run_id=? AND event='CQT_VIOLATION' AND value<=0", (run_id,)).fetchone()[0]
        assert invalid_cqt == 0
        return {"run_id": run_id, "released": released, "completed": done, "wip": wip,
                "equipment_accounted": physical, "duration_seconds": duration,
                "overlapping_state_intervals": overlaps, "duplicate_rework": rework_duplicates,
                "cqt_checks": event_counts.get("CQT_CHECK", 0),
                "cqt_violations": event_counts.get("CQT_VIOLATION", 0), "passed": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    print(json.dumps(audit(args.database, args.run_id), indent=2))
