import json
import csv
import random
from pathlib import Path
import salabim as sim

from Data.data_loader import DataLoader
from Data.layout_generator import generate_layout
from FAB_Model.equipment import Equipment
from FAB_Model.dispatcher import Dispatcher
from Transport.v1 import DistributionTransport
from Analysis.db_manager import DBManager
from Analysis.kpi_analyzer import KPIAnalyzer
from Simulation_Engine.event_logger import SimEventLogger
from Simulation_Engine.processes import LotRelease, EquipmentRun, PM, PMRun, LogFlush, Dispatch, FixedCalendarPM


class FabSimulation:
    def __init__(self, config, data=None):
        config.validate()
        self.config = config
        self.data = data if data is not None else DataLoader(config.excel_path, config.release_mode).load()
        self.env = sim.Environment(yieldless=False, time_unit="seconds", random_seed=config.seed,
                                   blind_animation=config.animation_blind)
        # Policy-independent streams. Release and PM offsets are drawn in a fixed
        # order; failures, sampling and V1 transport use keyed substreams.
        self.rng_release = random.Random(config.seed + 1)
        self.rng_pm = random.Random(config.seed + 4)
        self.transport = DistributionTransport(config, self.data, self.substream("transport", "default"))
        self.output = Path(config.output_dir)
        if config.warmup_diagnostics:
            from Simulation_Engine.warmup_diagnostics import DiagnosticDB, WarmupLogger
            self.db = DiagnosticDB()
            self.logger = WarmupLogger(self)
        else:
            self.db = DBManager(self.output / "simulation.sqlite", config)
            self.logger = SimEventLogger(self.db, config.log_buffer_size)
        self.dispatcher = Dispatcher(self.data)
        self.live_trace = None
        self.lots, self.equipment = {}, {}
        self.released = self.completed = 0
        self.draining = False
        self._remaining_cache = {}
        self.layout, self.bays, self.inter_bays = generate_layout(self.data.groups, config)
        for group in self.data.groups.values():
            group.equipment.clear()
            group.queue.clear()
            group.dispatch_scheduled = False
            group.dispatch_worker = Dispatch(model=self, group=group, env=self.env)
        for row in self.layout.to_dict("records"):
            group = self.data.groups[row["TOOLGROUP"]]
            eq = Equipment(row["EQP_ID"], group, row["ORDINAL"], row["POS_X"], row["POS_Y"],
                row["BAY"], row["WIDTH"], row["HEIGHT"], row["PORTS"],
                {s: row[f"ZONE_{s}"] for s in config.zone_sizes})
            eq.up = sim.State(value=True, env=self.env)
            group.equipment.append(eq)
            self.equipment[eq.eqp_id] = eq
        if self.transport is not None:
            self.transport.bind(self)
        if not config.warmup_diagnostics:
            self.db.connection.executemany("INSERT INTO equipment VALUES (?,?,?,?,?,?)",
                [(self.db.run_id, e.eqp_id, e.group.name, e.x, e.y, e.bay) for e in self.equipment.values()])
            self.db.connection.commit()
        from FAB_Model.scheduling import FixedPMCalendar, DispatchSelector
        from Simulation_Engine.live_gantt import GanttTrace
        if not config.warmup_diagnostics and not config.interruptible_maintenance:
            self.live_trace = GanttTrace(self)
            self.logger.observer = self.live_trace
        self.dispatch_selector = DispatchSelector(self)
        self.lookahead = None
        if config.lookahead_groups:
            from FAB_Model.lookahead import LookaheadController
            self.lookahead = LookaheadController(self)
        end = config.duration + (config.drain_limit if config.drain else 0)
        for eq in self.equipment.values():
            eq.pm_calendar = FixedPMCalendar(eq, self.data.pm, end)
            eq.projected_finish_at = 0.0
            if config.interruptible_maintenance:
                from Simulation_Engine.maintenance import MaintenanceController, InterruptibleCalendarPM
                eq.pm_start_times = set(eq.pm_calendar.starts)
                eq.maintenance_manager = MaintenanceController(model=self, eq=eq, env=self.env)
                if eq.pm_calendar.windows:
                    InterruptibleCalendarPM(model=self, eq=eq, env=self.env)
            elif eq.pm_calendar.windows:
                FixedCalendarPM(model=self, eq=eq, env=self.env)
        for eq in self.equipment.values():
            if config.enable_pm:
                for spec in self.data.pm:
                    if spec.applies(eq.group) and spec.counter:
                        eq.pm_schedules.append(PM(model=self, eq=eq, spec=spec, env=self.env))
            if config.enable_breakdown:
                for spec in self.data.breakdown:
                    if spec.applies(eq.group):
                        from Simulation_Engine.maintenance import FailureClock
                        FailureClock(model=self, eq=eq, spec=spec, env=self.env)
        one_off = []
        for spec in self.data.releases:
            if spec.interval is None:
                one_off.append(spec)
            else:
                LotRelease(model=self, specs=[spec], env=self.env)
        if one_off:
            LotRelease(model=self, specs=sorted(one_off, key=lambda s: s.start), env=self.env)
        LogFlush(model=self, env=self.env)
        if config.warmup_diagnostics:
            from Simulation_Engine.warmup_diagnostics import WarmupSampler
            WarmupSampler(model=self, env=self.env)
        if config.animate:
            from Simulation_Engine.animator_2d import Animator2D
            self.animator = Animator2D(self)
        if config.live_gantt:
            from Simulation_Engine.live_gantt import LiveGanttServer, LivePublisher
            self.live_server = LiveGanttServer(self.live_trace, config.live_port)
            LivePublisher(model=self, env=self.env)

    @property
    def now(self):
        return self.env.now()

    def remaining_time(self, lot):
        key = (lot.route.name, lot.wafers)
        if key not in self._remaining_cache:
            times, total = {}, 0
            for index in reversed(range(len(lot.route.steps))):
                s = lot.route.steps[index]
                total += s.duration_from_raw(s.mean, lot.wafers, self.data.groups[s.toolgroup].kind) * s.sampling_probability / 100
                times[index] = total
            self._remaining_cache[key] = times
        return self._remaining_cache[key][lot.index]

    def set_state(self, eq, state):
        if state != eq.state:
            self.logger.state_interval(eq, self.now)
            eq.state = state
            self.logger.emit(self.now, "EQUIPMENT_STATE", eq=eq, state=state)

    def refresh_state(self, eq):
        if eq.down:
            return
        phases = set(eq.phases.values())
        state = next((s for s in ("PROCESSING", "SETUP", "LOADING", "UNLOADING", "BLOCKED_OUTPUT", "TRANSFER") if s in phases), "IDLE")
        self.set_state(eq, state)

    def dispatch(self, group):
        # Coalesce arrivals at the same timestamp before selecting a batch/tool.
        ready = group.queue or self.transport.has_ready(group)
        if ready and not group.dispatch_scheduled:
            group.dispatch_scheduled = True
            if not group.dispatch_worker.iscurrent():
                group.dispatch_worker.activate(priority=10)

    def dispatch_now(self, group):
        return self.transport.dispatch(group)

    def dispatch_v1(self, group):
        """Execute only feasible immediate assignments from the current plan."""
        if self.lookahead is not None and group.name in self.lookahead.sources:
            self.lookahead.dispatch(group)
            return
        while group.queue:
            entry = self.dispatch_selector.choose_immediate(group)
            if entry is None:
                return
            plan = [entry]
            ready = [p for p in plan if p["start"] <= self.now + 1e-9
                     and self.equipment[p["equipment"]].available
                     and (group.kind == "cascading" or not self.equipment[p["equipment"]].active)]
            if not ready:
                return
            entry = ready[0]
            eq = self.equipment[entry["equipment"]]
            by_id = {lot.lot_id: lot for lot in group.queue}
            lots = [by_id[lot_id] for lot_id in entry["lot_ids"]]
            self.start_assignment(group, eq, lots, entry["end"])

    def start_assignment(self, group, eq, lots, end):
        eq.reserved, eq.gate_open = True, False
        eq.projected_finish_at = max(eq.projected_finish_at, end)
        eq.projected_setup = lots[0].step.setup or eq.current_setup
        for lot in lots:
            group.queue.remove(lot)
            self.logger.emit(self.now, "ASSIGNED", lot, eq, value=self.now - lot.queue_time,
                             plan_version=self.dispatch_selector.version)
        if eq.idle_workers:
            job = eq.idle_workers.pop()
            job.assign(lots)
            job.activate()
        else:
            job = EquipmentRun(model=self, eq=eq, lots=lots, env=self.env)
        eq.active.append(job)
        eq.phases[job] = "TRANSFER"
        self.refresh_state(eq)

    @staticmethod
    def batch_key(lot):
        return lot.product, lot.route.name, lot.step.number

    def check_cqt(self, lot, eq):
        active = lot.active_cqts.pop(lot.step.number, None)
        if active is not None:
            start, limit, source = active
            elapsed = self.now - start
            self.logger.emit(self.now, "CQT_CHECK", lot, eq, value=elapsed, source=source, limit=limit)
            if elapsed > limit:
                self.logger.emit(self.now, "CQT_VIOLATION", lot, eq, value=elapsed - limit, source=source)

    def processing_end(self, lot, eq):
        step = lot.step
        self.logger.emit(self.now, "PROCESS_END", lot, eq)
        if step.cqt_target is not None:
            if step.cqt_target in lot.active_cqts:
                self.logger.emit(self.now, "CQT_RESTART", lot, eq, target=step.cqt_target)
            lot.active_cqts[step.cqt_target] = (self.now, step.cqt_limit, step.number)
            self.logger.emit(self.now, "CQT_START", lot, eq, target=step.cqt_target, limit=step.cqt_limit)

    def check_counter_pm(self, eq):
        for schedule in eq.pm_schedules:
            if schedule.spec.counter and eq.cum_wafers >= schedule.next_due:
                schedule.request()

    def try_pm(self, eq):
        if eq.down or eq.active or eq.reserved or eq.maintenance or not eq.pending_pm:
            return
        # Major PM first allows minor due schedules to merge into it.
        schedule = max(eq.pending_pm, key=lambda p: p.spec.interval)
        if not eq.pm_calendar.fits(self.now, schedule.spec.mean):
            return  # wait for the next fixed calendar PM to complete
        if self.config.interruptible_maintenance:
            eq.maintenance_manager.request("counter_pm", schedule.spec.mean, schedule.spec.name, source=schedule)
            return
        eq.maintenance = PMRun(model=self, eq=eq, schedule=schedule, env=self.env)
        # Block dispatch in the same simulation instant, before PMRun executes.
        eq.down = True
        eq.up.set(False)

    def substream(self, *key):
        """Independent random stream keyed by seed and entity, for common random numbers."""
        return random.Random(":".join(map(str, (self.config.seed, *key))))

    def run(self):
        folder = Path(self.config.run_output_dir) if self.config.run_output_dir is not None else self.output / self.db.run_id
        video_open = False
        try:
            if self.config.video_format:
                folder.mkdir(parents=True, exist_ok=True)
                self.env.fps(self.config.video_fps)
                self.env.video(str(folder / "simulation.gif"))
                video_open = True
            self.env.run(till=self.config.duration)
            if self.config.warmup_diagnostics:
                self.logger.snapshot(self.now)
                return self.logger.export(folder, "complete" if self.now >= self.config.duration else "stopped")
            if self.config.drain and self.lots and self.now >= self.config.duration:
                self.draining = True
                self.env.run(till=self.config.duration + self.config.drain_limit)
            drain_finished = bool(self.config.drain and not self.lots and self.now >= self.config.duration)
            status = ("complete" if self.now >= self.config.duration else "stopped")
            if self.config.drain and self.lots and self.now >= self.config.duration:
                status = "drain_limit_reached"
            for eq in self.equipment.values():
                self.logger.state_interval(eq, self.now)
            for lot in self.lots.values():
                group = lot.step.toolgroup if lot.index < len(lot.route.steps) else "__SINK__"
                self.logger.emit(self.now, "WIP_SNAPSHOT", lot, toolgroup=group)
            self.logger.flush()
            self.db.finish(status, duration=self.now)
            analyzer = KPIAnalyzer(self.db, self.config)
            result, states, products = analyzer.analyze()
            cohort, cohort_lots, cohort_cqt, cohort_pending = analyzer.full_cohort(self.now)
            result["full_cohort"] = cohort
            cqt_pending = analyzer.pending_cqt(result["observation_end_seconds"])
            result["cqt_pending_at_observation_end"] = len(cqt_pending)
            result["cqt_pending_overdue_at_observation_end"] = sum(item["overdue"] for item in cqt_pending)
            result["cqt_pending_overdue_seconds_at_observation_end"] = sum(item["overdue_seconds"] for item in cqt_pending)
            result.update({"run_status": status, "drain_enabled": self.config.drain,
                           "drain_completed": drain_finished if self.config.drain else None,
                           "simulation_end_seconds": self.now,
                           "drain_seconds": max(0., self.now - self.config.duration),
                           "total_released_lots": self.released,
                           "total_completed_lots": self.completed,
                           "remaining_lots_at_end": len(self.lots)})
            if self.config.model_version:
                result["model_version"] = self.config.model_version
            if self.config.interruptible_maintenance:
                result["maintenance_assumptions"] = {
                    "failure_clock": "dataset FOA/MTTF distributions; next interval sampled after repair; calendar time",
                    "repair": "dataset MTTR distribution; paused work resumes after due maintenance",
                    "overlap": "serialized; fixed PM wins exact ties; no PM/failure merging",
                    "calendar_pm": "late PM runs for full planned duration; later due times remain on original calendar",
                    "planned_pm_windows": "overlapping planned fixed-PM windows are merged"}
            result["physical_equipment"] = len(self.equipment)
            result["routes"] = len(self.data.routes)
            result["queued_lots"] = sum(len(g.queue) for g in self.data.groups.values())
            # Run-specific outputs retain repeat experiments in the same database.
            folder.mkdir(parents=True, exist_ok=True)
            cohort_lots.to_csv(folder / "cohort_lots.csv", index=False, encoding="utf-8-sig")
            cohort_products = cohort_lots.groupby("product").agg(
                released_lots=("lot_id", "size"), completed_lots=("completed", "count"),
                mean_tat_seconds_completed=("tat_seconds", "mean"),
                p95_tat_seconds_completed=("tat_seconds", lambda values: values.quantile(.95)))
            cohort_products["unfinished_lots"] = cohort_products.released_lots - cohort_products.completed_lots
            cohort_products.to_csv(folder / "cohort_products.csv", encoding="utf-8-sig")
            cohort_cqt.to_csv(folder / "cohort_cqt_checks.csv", index=False, encoding="utf-8-sig")
            with (folder / "cohort_cqt_pending_at_end.csv").open("w", encoding="utf-8-sig", newline="") as f:
                fields = ["lot_id", "product", "source_step", "target_step", "start_seconds", "limit_seconds", "elapsed_seconds", "overdue", "overdue_seconds"]
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(cohort_pending)
            if not self.config.interruptible_maintenance:
                self.live_trace.export(folder)
                result["dispatch_summary"] = json.loads((folder / "dispatch_summary.json").read_text(encoding="utf-8"))
                result["gantt_file"] = str((folder / "gantt.html").resolve())
            with (folder / "cqt_pending_at_observation_end.csv").open("w", encoding="utf-8", newline="") as f:
                fields = ["lot_id", "product", "source_step", "target_step", "start_seconds", "limit_seconds", "elapsed_seconds", "overdue", "overdue_seconds"]
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(cqt_pending)
            if hasattr(self.transport, "export"):
                result.update(self.transport.export(folder))
            result["output_directory"] = str(folder.resolve())
            (folder / "kpi.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            states.to_csv(folder / "equipment_utilization.csv", index=False)
            products.to_csv(folder / "products.csv")
            self.layout.to_csv(folder / "layout.csv", index=False)
            self.bays.to_csv(folder / "bays.csv", index=False)
            self.inter_bays.to_csv(folder / "inter_bays.csv", index=False)
            from Simulation_Engine.animator_2d import export_layout_svg
            export_layout_svg(self, folder / "layout.svg")
            if video_open:
                self.env.video_close()
                video_open = False
                result["video_file"] = str((folder / "simulation.gif").resolve())
                # Include the video location in the persisted result too.
                (folder / "kpi.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            result["output_directory"] = str(folder.resolve())
            return result
        except Exception:
            self.logger.flush()
            self.db.finish("failed")
            raise
        finally:
            if video_open:
                self.env.video_close()
            if self.config.live_gantt:
                self.live_server.close()
            self.db.close()
