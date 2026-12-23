"""KPIs for the half-open observation window [warmup, end)."""
import pandas as pd
import json


class KPIAnalyzer:
    def __init__(self, db, config):
        self.db, self.config = db, config

    def table(self, sql, params=None):
        return pd.read_sql_query(sql, self.db.connection,
                                 params=params if params is not None else (self.db.run_id,))

    def pending_cqt(self, end, inclusive=False):
        """Active timers at a boundary; observation windows are half-open by default."""
        pending = {}
        operator = "<=" if inclusive else "<"
        for t, event, lot_id, step, raw, product in self.db.connection.execute(
                "SELECT e.time,e.event,e.lot_id,e.step,e.detail,l.product FROM events e "
                "LEFT JOIN lots l ON e.run_id=l.run_id AND e.lot_id=l.lot_id "
                f"WHERE e.run_id=? AND e.time{operator}? AND e.event IN "
                "('CQT_START','CQT_CHECK','CQT_TARGET_SKIPPED') ORDER BY e.id", (self.db.run_id, end)):
            info = json.loads(raw)
            target = info.get("target") if event == "CQT_START" else step
            key = (lot_id, target)
            if event == "CQT_START":
                limit = info["limit"]
                pending[key] = {"lot_id": lot_id, "product": product, "source_step": step,
                                "target_step": target, "start_seconds": t, "limit_seconds": limit,
                                "elapsed_seconds": end - t, "overdue": end - t > limit,
                                "overdue_seconds": max(0., end - t - limit)}
            else:
                pending.pop(key, None)
        return list(pending.values())

    def full_cohort(self, actual_end):
        """Summarize every released lot and every observed CQT check through actual end.

        This finite release cohort is distinct from the warmup-truncated window.
        Incomplete runs expose partial observations but do not claim final cohort KPIs.
        """
        lots = self.table("SELECT lot_id,product,wafers,release,due,completed FROM lots WHERE run_id=? ORDER BY release,lot_id")
        lots["tat_seconds"] = lots["completed"] - lots["release"]
        lots["status"] = lots["completed"].notna().map({True: "completed", False: "unfinished"})
        done = lots[lots.completed.notna()]
        total, completed = len(lots), len(done)
        cohort_complete = bool(total and completed == total and actual_end >= self.config.duration)
        checks = []
        skipped = 0
        for t, event, lot_id, target, value, raw in self.db.connection.execute(
                "SELECT time,event,lot_id,step,value,detail FROM events WHERE run_id=? "
                "AND event IN ('CQT_CHECK','CQT_TARGET_SKIPPED') ORDER BY id", (self.db.run_id,)):
            if event == "CQT_TARGET_SKIPPED":
                skipped += 1
                continue
            info = json.loads(raw)
            limit = info["limit"]
            checks.append({"lot_id": lot_id, "source_step": info.get("source"), "target_step": target,
                           "check_time_seconds": t, "elapsed_seconds": value, "limit_seconds": limit,
                           "violation": value > limit, "excess_seconds": max(0., value - limit)})
        cqt = pd.DataFrame(checks, columns=["lot_id", "source_step", "target_step", "check_time_seconds",
                                            "elapsed_seconds", "limit_seconds", "violation", "excess_seconds"])
        cqt.insert(1, "product", cqt["lot_id"].map(lots.set_index("lot_id")["product"]))
        pending = self.pending_cqt(actual_end, inclusive=True)
        violations = sum(c["violation"] for c in checks)
        last_completion = float(done.completed.max()) if completed else None
        metrics = {
            "all_lots_completed": cohort_complete, "released_lots": total, "completed_lots": completed,
            "unfinished_lots": total - completed, "simulation_end_seconds": actual_end,
            "last_completion_seconds": last_completion,
            "makespan_seconds": float(last_completion - lots.release.min()) if cohort_complete else None,
            "mean_tat_seconds": float(done.tat_seconds.mean()) if cohort_complete else None,
            "p95_tat_seconds": float(done.tat_seconds.quantile(.95)) if cohort_complete else None,
            "completed_lots_mean_tat_seconds_partial": float(done.tat_seconds.mean()) if completed and not cohort_complete else None,
            "cqt_checks_observed": len(checks), "cqt_violations_observed": violations,
            "cqt_violation_rate_observed": violations / len(checks) if checks else None,
            "cqt_excess_seconds_observed": sum(c["excess_seconds"] for c in checks),
            "cqt_target_skipped": skipped, "cqt_pending_at_simulation_end": len(pending),
            "cqt_mean_elapsed_seconds_observed": float(cqt.elapsed_seconds.mean()) if checks else None,
            "cqt_max_elapsed_seconds_observed": float(cqt.elapsed_seconds.max()) if checks else None,
            "cqt_pending_overdue_at_simulation_end": sum(item["overdue"] for item in pending),
        }
        return metrics, lots, cqt, pending

    def analyze(self):
        run = self.db.run_id
        actual_end = self.db.connection.execute("SELECT duration FROM runs WHERE run_id=?", (run,)).fetchone()[0]
        # Draining is a separate, transient phase and must not affect steady-operation KPIs.
        end = min(actual_end, self.config.duration)
        start = self.config.warmup
        window = end - start
        if window <= 0:
            raise ValueError("Simulation ended before the warmup period; no KPI observation window")
        lots = self.table("SELECT * FROM lots WHERE run_id=?", (run,))
        # The SQL clamps each interval to [start, end) before aggregation.
        states = self.table(
            "SELECT eqp_id,toolgroup,state,SUM(MIN(end,?)-MAX(start,?)) seconds "
            "FROM equipment_states WHERE run_id=? AND end>? AND start<? "
            "GROUP BY eqp_id,toolgroup,state", (end, start, run, start, end))
        counts = self.table("SELECT event,COUNT(*) count FROM events WHERE run_id=? "
                            "AND time>=? AND time<? GROUP BY event", (run, start, end))
        events = dict(zip(counts.event, counts["count"]))
        released = lots[(lots.release >= start) & (lots.release < end)]
        done = lots[(lots.completed.notna()) & (lots.completed >= start) & (lots.completed < end)]
        initial = lots[(lots.release < start) & (lots.completed.isna() | (lots.completed >= start))]
        remaining = lots[(lots.release < end) & (lots.completed.isna() | (lots.completed >= end))]
        # Include the portion of each lot's residence intersecting the window.
        starts = lots.release.clip(lower=start, upper=end)
        ends = lots.completed.fillna(end).clip(lower=start, upper=end)
        wip_seconds = float((ends - starts).clip(lower=0).sum())
        state_totals = states.groupby("state").seconds.sum().to_dict() if not states.empty else {}
        checks, violations = events.get("CQT_CHECK", 0), events.get("CQT_VIOLATION", 0)
        excess_seconds = self.db.connection.execute(
            "SELECT COALESCE(SUM(value),0) FROM events WHERE run_id=? AND event='CQT_VIOLATION' "
            "AND time>=? AND time<?", (run, start, end)).fetchone()[0]
        tardiness = (done.completed - done.due).clip(lower=0)
        costs = self.config.costs
        breakdown = {
            "processing": state_totals.get("PROCESSING", 0) / 3600 * costs["processing_hour"],
            "setup": state_totals.get("SETUP", 0) / 3600 * costs["setup_hour"],
            "pm": state_totals.get("PM_DOWN", 0) / 3600 * costs["pm_hour"],
            "breakdown": state_totals.get("BREAKDOWN", 0) / 3600 * costs["breakdown_hour"],
            "wip": wip_seconds / 3600 * costs["wip_lot_hour"],
            "transfer": events.get("TRANSFER_END", 0) * costs["transfer"],
            "cqt": violations * costs["cqt_violation"],
            "tardiness": float(tardiness.sum()) / 3600 * costs["tardy_lot_hour"],
        }
        physical = self.db.connection.execute("SELECT COUNT(*) FROM equipment WHERE run_id=?", (run,)).fetchone()[0]
        result = {
            "run_id": run, "duration_seconds": end, "requested_duration_seconds": self.config.duration,
            "warmup_seconds": start, "observation_start_seconds": start,
            "observation_end_seconds": end, "observation_seconds": window,
            "initial_wip_lots": len(initial),
            "released_lots": len(released), "completed_lots": len(done), "wip_lots": len(remaining),
            "throughput_wafers": int(done.wafers.sum()),
            "throughput_lots_per_day": len(done) * 86400 / window,
            "throughput_wafers_per_day": int(done.wafers.sum()) * 86400 / window,
            "mean_tat_seconds": float((done.completed - done.release).mean()) if len(done) else None,
            "p95_tat_seconds": float((done.completed - done.release).quantile(.95)) if len(done) else None,
            "mean_tardiness_seconds": float(tardiness.mean()) if len(done) else None,
            "average_wip_lots": wip_seconds / window,
            "processing_utilization": state_totals.get("PROCESSING", 0) / (physical * window) if physical else 0,
            "breakdown_due_count": events.get("BREAKDOWN_DUE", 0),
            "breakdown_started_count": events.get("BREAKDOWN_START", 0),
            "breakdown_equipment_seconds": state_totals.get("BREAKDOWN", 0),
            "pm_started_count": events.get("PM_START", 0),
            "pm_equipment_seconds": state_totals.get("PM_DOWN", 0),
            "cqt_checks": checks, "cqt_violations": violations,
            "cqt_violation_rate": violations / checks if checks else None,
            "cqt_completed_excess_seconds": float(excess_seconds),
            "output_blocked_lot_seconds": None,
            "transport_pickup_wait_lot_seconds": None,
            "transport_pickups": None,
            "mean_completed_pickup_wait_seconds": None,
            "total_cost_units": sum(breakdown.values()), "cost_components": breakdown,
            "events": {k: int(v) for k, v in events.items()},
        }
        if not states.empty:
            states["fraction"] = states.seconds / window
        # Keep products that have only a completion or only a release in the window.
        released_counts = released.groupby("product").size().rename("released_lots")
        completed = done.copy()
        completed["tat_seconds"] = completed.completed - completed.release
        by_product = completed.groupby("product").agg(
            completed_lots=("completed", "count"), throughput_wafers=("wafers", "sum"),
            mean_tat_seconds=("tat_seconds", "mean"))
        by_product = by_product.join(released_counts, how="outer")
        for col in ("released_lots", "completed_lots", "throughput_wafers"):
            by_product[col] = by_product[col].fillna(0).astype(int)
        by_product = by_product[["released_lots", "completed_lots", "throughput_wafers", "mean_tat_seconds"]]
        return result, states, by_product
