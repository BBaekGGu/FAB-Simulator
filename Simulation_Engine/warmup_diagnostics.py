"""Small, exact daily aggregates for investigating an initially empty fab.

No event history is retained. Periods are half-open: [start, end).
One lightweight row per lot is written to lots.csv (completed lots as they
finish, lots still in WIP when the run ends).
"""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from uuid import uuid4

import salabim as sim


class DiagnosticDB:
    """Supply a run identity without creating an event database."""
    def __init__(self):
        self.run_id = uuid4().hex

    def finish(self, *args, **kwargs):
        pass

    def close(self):
        pass


class WarmupLogger:
    def __init__(self, model):
        self.model = model
        self.observer = None
        self.period_start = 0.0
        self.wip_time = 0.0
        self.wip_last = 0.0
        self.wip_count = 0
        self.counts = Counter()
        self.product_counts = defaultdict(Counter)
        self.product_tat = defaultdict(float)
        self.group_processing = defaultdict(float)
        self.group_maintenance = defaultdict(Counter)
        self.group_events = defaultdict(Counter)
        self.group_other_states = defaultdict(Counter)
        self.cqt_pairs = defaultdict(Counter)
        self._step_groups = {}
        self.lot_stats = {}
        self.lot_rows = []
        self.folder = (Path(model.config.run_output_dir) if model.config.run_output_dir is not None
                       else model.output / model.db.run_id)
        self.folder.mkdir(parents=True, exist_ok=True)

    def write_rows(self, filename, rows):
        if not rows:
            return
        path = self.folder / filename
        exists = path.exists()
        with path.open("a", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            if not exists:
                writer.writeheader()
            writer.writerows(rows)

    def advance_wip(self, now):
        self.wip_time += self.wip_count * (now - self.wip_last)
        self.wip_last = now




    def emit(self, time, event, lot=None, eq=None, value=None, **detail):
        if lot is not None:
            self.track_lot(time, event, lot, value, detail)
        if event in {"LOT_RELEASE", "LOT_COMPLETE"}:
            self.advance_wip(time)
            self.wip_count += 1 if event == "LOT_RELEASE" else -1
            key = "released" if event == "LOT_RELEASE" else "completed"
            self.counts[key] += 1
            self.product_counts[lot.product][key] += 1
            if event == "LOT_COMPLETE":
                tat = time - lot.release_time
                self.counts["tat_seconds"] += tat
                self.product_tat[lot.product] += tat
        elif event in {"CQT_CHECK", "CQT_VIOLATION", "CQT_TARGET_SKIPPED"}:
            self.counts[event.lower()] += 1
            if event != "CQT_TARGET_SKIPPED":
                self.track_cqt_pair(event, lot, value, detail)
        elif event in {"BREAKDOWN_DUE", "BREAKDOWN_START", "BREAKDOWN_END", "PM_START", "PM_END"}:
            self.counts[event.lower()] += 1
            if eq is not None:
                self.group_events[eq.group.name][event.lower()] += 1
        if self.model.config.model_version == "v1":
            if event in {"STEP_IN", "PROCESS_END", "TRANSFER_START", "TRANSFER_END"}:
                self.counts[event.lower()] += 1
                if eq is not None:
                    self.group_events[eq.group.name][event.lower()] += 1
            if event == "TRANSFER_END" and value is not None:
                self.counts["transfer_completed_seconds"] += value


    def step_group(self, route, number):
        if route.name not in self._step_groups:
            self._step_groups[route.name] = {step.number: step.toolgroup for step in route.steps}
        return self._step_groups[route.name][number]

    def track_cqt_pair(self, event, lot, value, detail):
        """Judged CQTs per (source group, target group), in the judging period."""
        pair = self.cqt_pairs[(self.step_group(lot.route, detail["source"]), lot.step.toolgroup)]
        if event == "CQT_CHECK":
            pair["checks"] += 1
            pair["elapsed_seconds"] += value
            pair["limit_seconds"] += detail["limit"]
        else:
            pair["violations"] += 1
            pair["excess_seconds"] += value

    def cqt_pair_rows(self, base, end):
        # Unjudged timers are a snapshot at period end, separate from judged counts.
        open_timers = defaultdict(Counter)
        for lot in self.model.lots.values():
            for target, (start, limit, source) in lot.active_cqts.items():
                pair = open_timers[(self.step_group(lot.route, source), self.step_group(lot.route, target))]
                pair["active"] += 1
                pair["overdue"] += end - start > limit
        rows = []
        for key in sorted(set(self.cqt_pairs) | set(open_timers)):
            judged, pending = self.cqt_pairs.get(key, Counter()), open_timers.get(key, Counter())
            checks, violations = judged["checks"], judged["violations"]
            rows.append({**base, "source_toolgroup": key[0], "target_toolgroup": key[1],
                "cqt_checks": checks, "cqt_violations": violations,
                "elapsed_seconds_total": judged["elapsed_seconds"],
                "limit_seconds_total": judged["limit_seconds"],
                "excess_seconds_total": judged["excess_seconds"],
                "active_timers_end": pending["active"], "overdue_timers_end": pending["overdue"]})
        return rows

    def lot(self, lot):
        pass

    LOT_TIME_FIELDS = ("transfer_seconds", "queue_seconds", "assigned_to_process_start_seconds",
                       "processing_seconds", "process_end_to_step_out_seconds", "delay_seconds")

    def track_lot(self, time, event, lot, value, detail):
        """Accumulate per-lot time buckets from existing events (no event history)."""
        if event == "LOT_RELEASE":
            self.lot_stats[lot.lot_id] = {
                "lot_id": lot.lot_id, "product": lot.product, "route": lot.route.name,
                "lot_type": detail.get("lot_type"), "wafers": lot.wafers, "priority": lot.priority,
                "super_hot": lot.super_hot, "release_seconds": lot.release_time,
                "due_seconds": lot.due_time_sec, **dict.fromkeys(self.LOT_TIME_FIELDS, 0.0),
                "steps_processed": 0, "steps_delay": 0, "steps_skipped": 0,
                "cqt_checks": 0, "cqt_violations": 0, "cqt_excess_seconds": 0.0,
                "cqt_targets_skipped": 0, "_mark": time, "_phase": None}
            return
        s = self.lot_stats.get(lot.lot_id)
        if s is None:
            return
        if event == "TRANSFER_END" and value is not None:
            s["transfer_seconds"] += value
        elif event == "ASSIGNED":
            s["queue_seconds"] += value
            s["_mark"], s["_phase"] = time, "assigned"
        elif event == "STEP_IN":
            if detail.get("virtual"):
                s["steps_delay"] += 1
                s["_phase"] = "delay"
            else:
                s["assigned_to_process_start_seconds"] += time - s["_mark"]
                s["steps_processed"] += 1
                s["_phase"] = "processing"
            s["_mark"] = time
        elif event == "PROCESS_END":
            key = "delay_seconds" if s["_phase"] == "delay" else "processing_seconds"
            s[key] += time - s["_mark"]
            s["_mark"], s["_phase"] = time, "post"
        elif event == "STEP_OUT":
            if not detail.get("virtual"):
                s["process_end_to_step_out_seconds"] += time - s["_mark"]
            s["_mark"], s["_phase"] = time, None
        elif event == "STEP_SKIP":
            s["steps_skipped"] += 1
        elif event == "CQT_CHECK":
            s["cqt_checks"] += 1
        elif event == "CQT_VIOLATION":
            s["cqt_violations"] += 1
            s["cqt_excess_seconds"] += value
        elif event == "CQT_TARGET_SKIPPED":
            s["cqt_targets_skipped"] += 1
        elif event == "LOT_COMPLETE":
            self.lot_rows.append(self.lot_row(self.lot_stats.pop(lot.lot_id), lot, time, "complete"))

    @staticmethod
    def lot_row(s, lot, now, status):
        row = {k: v for k, v in s.items() if not k.startswith("_")}
        done = status == "complete"
        overdue = sum(now - start > limit for start, limit, _ in lot.active_cqts.values())
        row.update({"status": status, "completion_seconds": now if done else None,
                    "tat_seconds": now - lot.release_time if done else None,
                    "age_end_seconds": None if done else now - lot.release_time,
                    "tardiness_seconds": max(0.0, now - lot.due_time_sec) if done else None,
                    "route_index_end": lot.index, "route_length": len(lot.route.steps),
                    "active_cqt_timers_end": len(lot.active_cqts), "overdue_cqt_timers_end": overdue})
        return row

    def flush_lot_rows(self):
        self.write_rows("lots.csv", self.lot_rows)
        self.lot_rows = []

    def state_interval(self, eq, end):
        if end > eq.state_since and eq.state == "PROCESSING":
            self.group_processing[eq.group.name] += end - eq.state_since
        elif end > eq.state_since and eq.state in {"BREAKDOWN", "PM_DOWN"}:
            self.group_maintenance[eq.group.name][eq.state] += end - eq.state_since
        elif end > eq.state_since:
            self.group_other_states[eq.group.name][eq.state] += end - eq.state_since
        eq.state_since = end

    def flush(self):
        pass

    def snapshot(self, end):
        if end <= self.period_start:
            return
        m = self.model
        self.advance_wip(end)
        for eq in m.equipment.values():
            self.state_interval(eq, end)
        duration = end - self.period_start
        base = {"start_seconds": self.period_start, "end_seconds": end,
                "day_start": self.period_start / 86400, "day_end": end / 86400}
        processed = sum(self.group_processing.values())
        completed = self.counts["completed"]
        daily_rows = [{**base, "released_lots": self.counts["released"],
            "completed_lots": completed, "wip_end_lots": self.wip_count,
            "average_wip_lots": self.wip_time / duration,
            "processing_utilization": processed / (len(m.equipment) * duration) if m.equipment else None,
            "completed_mean_tat_seconds": self.counts["tat_seconds"] / completed if completed else None,
            "cqt_checks": self.counts["cqt_check"], "cqt_violations": self.counts["cqt_violation"],
            "breakdown_due_count": self.counts["breakdown_due"],
            "breakdown_started_count": self.counts["breakdown_start"],
            "breakdown_completed_count": self.counts["breakdown_end"],
            "breakdown_equipment_seconds": sum(s["BREAKDOWN"] for s in self.group_maintenance.values()),
            "pm_started_count": self.counts["pm_start"],
            "pm_equipment_seconds": sum(s["PM_DOWN"] for s in self.group_maintenance.values())}]
        if m.config.model_version == "v1":
            daily_rows[0].update({"step_in_events": self.counts["step_in"],
                                  "process_end_events": self.counts["process_end"],
                                  "transfers_started": self.counts["transfer_start"],
                                  "transfers_completed": self.counts["transfer_end"],
                                  "completed_transfer_mean_seconds": (
                                      self.counts["transfer_completed_seconds"] / self.counts["transfer_end"]
                                      if self.counts["transfer_end"] else None),
                                  **{f"{state.lower()}_equipment_seconds": sum(s[state] for s in self.group_other_states.values())
                                     for state in ("SETUP", "LOADING", "UNLOADING")}})
        progress = Counter()
        active_cqt = overdue_cqt = 0
        for lot in m.lots.values():
            bucket = min(9, int(lot.index * 10 / len(lot.route.steps)))
            progress[bucket] += 1
            for start, limit, _ in lot.active_cqts.values():
                active_cqt += 1
                overdue_cqt += end - start > limit
        daily_rows[0].update({
            "cqt_target_skipped": self.counts["cqt_target_skipped"],
            "active_cqt_timers_end": active_cqt, "overdue_cqt_timers_end": overdue_cqt,
            "route_index_mean_fraction_end": (sum(l.index / len(l.route.steps) for l in m.lots.values()) /
                len(m.lots) if m.lots else None),
            **{f"route_index_{i*10}_{(i+1)*10}_pct_lots_end": progress[i] for i in range(10)}})
        group_wip, product_wip = Counter(), Counter()
        for lot in m.lots.values():
            if lot.index < len(lot.route.steps):
                group_wip[lot.step.toolgroup] += 1
            product_wip[lot.product] += 1
        group_rows = []
        for name, group in m.data.groups.items():
            eqs = len(group.equipment)
            row = {**base, "toolgroup": name, "equipment_count": eqs,
                "wip_end_lots": group_wip[name], "queue_end_lots": len(group.queue),
                "processing_utilization": self.group_processing[name] / (eqs * duration) if eqs else None,
                "breakdown_started_count": self.group_events[name]["breakdown_start"],
                "breakdown_equipment_seconds": self.group_maintenance[name]["BREAKDOWN"],
                "pm_started_count": self.group_events[name]["pm_start"],
                "pm_equipment_seconds": self.group_maintenance[name]["PM_DOWN"]}
            if m.config.model_version == "v1":
                row.update({"step_in_events": self.group_events[name]["step_in"],
                            "process_end_events": self.group_events[name]["process_end"],
                            **{f"{state.lower()}_equipment_seconds": self.group_other_states[name][state]
                               for state in ("SETUP", "LOADING", "UNLOADING")}})
            group_rows.append(row)
        product_rows = []
        for product in sorted(set(product_wip) | set(self.product_counts)):
            counts = self.product_counts[product]
            product_rows.append({**base, "product": product, "released_lots": counts["released"],
                "completed_lots": counts["completed"], "wip_end_lots": product_wip[product],
                "completed_mean_tat_seconds": self.product_tat[product] / counts["completed"] if counts["completed"] else None})
        self.write_rows("daily.csv", daily_rows)
        self.write_rows("toolgroups_daily.csv", group_rows)
        self.write_rows("products_daily.csv", product_rows)
        self.write_rows("cqt_pairs_daily.csv", self.cqt_pair_rows(base, end))
        if m.lookahead is not None:
            self.write_rows("lookahead_daily.csv", m.lookahead.period_rows(base))
        self.flush_lot_rows()
        self.period_start = end
        self.wip_time = 0.0
        self.counts.clear()
        self.product_counts.clear()
        self.cqt_pairs.clear()
        self.product_tat.clear()
        self.group_processing.clear()
        self.group_maintenance.clear()
        self.group_events.clear()
        self.group_other_states.clear()

    def export(self, folder, status):
        folder.mkdir(parents=True, exist_ok=True)
        now = self.model.now
        for lot in self.model.lots.values():
            s = self.lot_stats.get(lot.lot_id)
            if s is not None:
                self.lot_rows.append(self.lot_row(s, lot, now, "wip"))
        self.flush_lot_rows()
        info = {"run_id": self.model.db.run_id, "run_status": status,
                "simulation_end_seconds": self.model.now, "released_lots": self.model.released,
                "completed_lots": self.model.completed, "wip_end_lots": self.wip_count,
                "policy": self.model.config.policy, "seed": self.model.config.seed,
                "model_version": self.model.config.model_version,
                "breakdowns_enabled": self.model.config.enable_breakdown,
                "scope": "daily warm-up diagnostics; no event database or replay",
                "periods": "half-open [start,end); final period may be shorter than one day",
                "warning": "aggregates alone cannot reconstruct event-level history or replay; stability is not automatically established",
                "lots_csv": ("one row per lot: completed lots and lots in WIP at the end; time buckets are "
                             "transfer, queue (queue entry to assignment), assigned_to_process_start "
                             "(setup, loading and maintenance waits), processing (includes interruptions), "
                             "process_end_to_step_out (unloading) and delay (virtual Delay steps)"),
                "random_streams": ("common random numbers: failures/repairs per (equipment, failure schedule); "
                                   "sampling and V1 transport per lot; release and PM offsets in fixed order")}
        cfg = self.model.config
        if cfg.lookahead_groups:
            info["lookahead"] = {
                "groups": list(cfg.lookahead_groups), "waiting_allowed": cfg.lookahead_wait,
                "horizon_seconds": cfg.lookahead_horizon, "grace_seconds": cfg.lookahead_grace,
                "max_wait_seconds": cfg.lookahead_max_wait,
                "weights": {"cqt_violation": cfg.lookahead_cqt_weight, "tardiness_lot_hour": cfg.lookahead_tardiness_weight,
                            "waiting_lot_hour": cfg.lookahead_waiting_weight},
                "scope": "listed groups use method B; all other groups use the named policy; holds are counted when they end"}
        if self.model.config.model_version == "v1":
            info["transport_assumptions"] = {
                "model": "dataset distribution between physical tool groups before tool selection",
                "first_and_last": "release to first tool and final tool to completion are instantaneous",
                "same_tool": "distribution also applies when the subsequently chosen tool is the previous tool",
                "oht_and_ports": "no individual OHTs, vehicle contention or finite equipment ports"}
        if self.model.config.interruptible_maintenance:
            info["maintenance_assumptions"] = {
                "failure_clocks": "dataset FOA/MTTF distributions; next interval sampled after repair; calendar time",
                "repair": "dataset MTTR distribution; resume interrupted work after all due maintenance",
                "overlap": "due requests serialized; fixed PM wins exact ties; no PM/failure merging",
                "calendar_pm": "late PM runs for full planned duration; later due times remain anchored to the original calendar",
                "pm_windows": "overlapping planned fixed-PM windows are merged into their union"}
        (folder / "run_info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
        return {**info, "output_directory": str(folder.resolve())}


class WarmupSampler(sim.Component):
    def setup(self, model):
        self.model = model

    def process(self):
        end = 86400.0
        while end <= self.model.config.duration:
            # Sample before events at the boundary so rows describe [start,end).
            yield self.hold(till=end, priority=-100)
            self.model.logger.snapshot(end)
            end += 86400.0
