"""V1 live Gantt and portable replay, using only the Python standard library."""
import json
import csv
from collections import Counter
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import salabim as sim

class GanttTrace:
    def __init__(self, model):
        self.model = model
        self.bars = []
        self.active = {}
        self.plan_history = []
        self.plans = {}
        self.state_history = {eq.eqp_id: [] for eq in model.equipment.values()}
        self.state_current = {eq.eqp_id: (0.0, eq.state) for eq in model.equipment.values()}
        self.lot_times = {}
        self.payload = b"{}"
        self.lock = threading.Lock()

    def on_event(self, now, event, lot, eq, value, detail):
        if lot is not None and event == "LOT_RELEASE":
            self.lot_times[lot.lot_id] = [now, None]
        elif lot is not None and event == "LOT_COMPLETE":
            self.lot_times.setdefault(lot.lot_id, [lot.release_time, None])[1] = now
        if eq is None:
            return
        if event == "EQUIPMENT_STATE":
            start, previous = self.state_current[eq.eqp_id]
            if now > start:
                self.state_history[eq.eqp_id].append([start, now, previous])
            self.state_current[eq.eqp_id] = (now, detail["state"])
            return
        mapping = {
            "STEP_IN": ("PROCESSING", True), "PROCESS_END": ("PROCESSING", False),
            "SETUP_START": ("SETUP", True), "SETUP_END": ("SETUP", False),
            "PM_START": ("PM", True), "PM_END": ("PM", False),
            "PHASE_START": (detail.get("phase"), True), "PHASE_END": (detail.get("phase"), False),
        }
        if event not in mapping:
            return
        phase, opening = mapping[event]
        lot_id = lot.lot_id if lot else None
        key = (eq.eqp_id, lot_id, phase)
        if opening:
            self.active[key] = {"equipment": eq.eqp_id, "toolgroup": eq.group.name,
                                "lot": lot_id, "step": lot.step.number if lot else None,
                                "phase": phase, "start": now,
                                "schedule": detail.get("schedule")}
        else:
            bar = self.active.pop(key, None)
            if bar is not None:
                self.bars.append({**bar, "end": now})

    def record_plan(self, plan):
        self.plans[plan["toolgroup"]] = plan
        self.plan_history.append(plan)

    def snapshot(self, now, full=False):
        model = self.model
        active = [{**bar, "end": now, "open": True} for bar in self.active.values()]
        bars = self.bars if full else self.bars[-10000:]
        calendar_end = max(now + 86400, model.config.duration if full else 0)
        equipment = []
        states = {}
        for eq in model.equipment.values():
            windows = [[a, b, list(names)] for a, b, names in eq.pm_calendar.windows
                       if a <= calendar_end and (full or b >= now - 86400)]
            equipment.append({"id": eq.eqp_id, "group": eq.group.name, "x": eq.x, "y": eq.y,
                              "width": eq.width, "height": eq.height, "bay": eq.bay,
                              "state": eq.state, "pm": windows})
            start, state = self.state_current[eq.eqp_id]
            history = self.state_history[eq.eqp_id]
            states[eq.eqp_id] = ([s for s in history if s[1] >= now - 86400]
                                 if not full else list(history))
            states[eq.eqp_id].append([start, now, state])
        return {"time": now, "run_id": model.db.run_id,
                "released": model.released, "completed": model.completed,
                "wip": model.released - model.completed, "policy": model.config.policy,
                "equipment": equipment, "geometry": {"width": model.config.fab_width,
                  "height": model.config.fab_height}, "bars": list(bars) + active,
                "states": states, "lots": list(self.lot_times.values()),
                "plans": list(self.plans.values()),
                "plan_history": self.plan_history if full else self.plan_history[-2000:],
                "partial_display": not full and (now > 86400 or len(self.bars) > len(bars))}

    def publish(self, now):
        payload = json.dumps(self.snapshot(now), ensure_ascii=False, allow_nan=False).encode("utf-8")
        with self.lock:
            self.payload = payload

    def read_payload(self):
        with self.lock:
            return self.payload

    def html(self, data=None):
        from Analysis.v1_replay import render_replay
        live = data is None
        return render_replay(self.snapshot(self.model.now) if live else data, live=live)

    def export(self, folder):
        data = self.snapshot(self.model.now, full=True)
        (folder / "gantt_trace.json").write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        (folder / "gantt.html").write_text(self.html(data), encoding="utf-8")
        with (folder / "dispatch_assignments.csv").open("w", encoding="utf-8-sig", newline="") as f:
            fields = ["version", "created", "policy", "method", "solver_status", "solve_seconds",
                      "unplanned_waiting", "toolgroup", "equipment", "lot_ids", "step",
                      "start", "process_start", "process_end", "end"]
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for plan in self.plan_history:
                for entry in plan["assignments"]:
                    row = {name: plan[name] for name in fields if name in plan}
                    row.update(entry)
                    row["lot_ids"] = ",".join(entry["lot_ids"])
                    writer.writerow(row)
        with (folder / "fixed_pm.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["equipment", "toolgroup", "start_seconds", "end_seconds", "pm_events"])
            for eq in self.model.equipment.values():
                for start, end, names in eq.pm_calendar.windows:
                    if start <= self.model.now:
                        writer.writerow([eq.eqp_id, eq.group.name, start, end, ",".join(names)])
        summary = {"plan_versions": len(self.plan_history),
                   "methods": dict(Counter(p["method"] for p in self.plan_history)),
                   "solver_statuses": dict(Counter(p["solver_status"] for p in self.plan_history)),
                   "solve_wall_seconds": sum(p["solve_seconds"] for p in self.plan_history),
                   "assumptions": {"transport_seconds": None if self.model.config.model_version == "v1" else 0,
                                   "transport_model": ("dataset distribution to tool-group queue" if self.model.config.model_version == "v1" else "zero"),
                                   "breakdown": False,
                                   "release_mode": self.model.config.release_mode,
                                   "batch_rule": "start when minimum is satisfied and equipment is available; use as many currently waiting compatible lots as fit the maximum",
                                   "calendar_pm_duration": "dataset mean; overlapping windows unioned",
                                   "counter_pm": "existing processed-wafer trigger; mean duration",
                                   "processing_setup_duration": "dataset mean",
                                   "sampling": "dataset probability", "cascading": "overlapping lots with entry gate",
                                   "planning_scope": "immediate assignment from tool group queue; no future schedule",
                                   "spt_key": "mean current-step processing duration for the lot; excludes setup, loading and unloading",
                                   "solver_wall_time": "not advanced in simulation time"}}
        (folder / "dispatch_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")


class LiveGanttServer:
    def __init__(self, trace, port):
        self.trace = trace
        trace.publish(trace.model.now)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.split("?", 1)[0] == "/snapshot":
                    payload, kind = trace.read_payload(), "application/json; charset=utf-8"
                elif self.path in ("/", "/index.html"):
                    payload, kind = trace.html().encode("utf-8"), "text/html; charset=utf-8"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        print(f"Live Gantt: {self.url}", flush=True)
        webbrowser.open(self.url)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class LivePublisher(sim.Component):
    def setup(self, model):
        self.model = model

    def process(self):
        model = self.model
        start_wall = time.monotonic()
        step = max(1.0, min(3600.0, model.config.live_speed / 4))
        while True:
            target = model.now / model.config.live_speed
            delay = target - (time.monotonic() - start_wall)
            if delay > 0:
                time.sleep(delay)
            model.live_trace.publish(model.now)
            yield self.hold(step, priority=100)
