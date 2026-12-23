"""Strict, read-only SMT workbook loader. Route offsets use positional indices."""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from functools import cached_property
import math
import openpyxl

from FAB_Model.equipment import ToolGroup
from FAB_Model.route import Route, RouteStep, sample

UNITS = {"sec": 1.0, "min": 60.0, "hr": 3600.0, "day": 86400.0}


def seconds(value, unit):
    if value is None:
        return 0.0
    key = str(unit).strip().lower()
    if key not in UNITS:
        raise ValueError(f"Unknown time unit {unit!r} for {value!r}")
    result = float(value) * UNITS[key]
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"Invalid duration: {value!r}")
    return result


def number(value, default=0):
    return default if value is None else float(value)


def integer(value):
    return None if value is None else int(value)


def yes(value):
    return str(value).strip().lower() == "yes"


@dataclass
class ReleaseSpec:
    product: str
    route: str
    lot_type: str
    priority: int
    super_hot: bool
    wafers: int
    start: datetime
    due: datetime
    interval: float | None = None
    distribution: str = "constant"
    count: int = 1


@dataclass
class MaintenanceSpec:
    name: str
    valid_for: str
    target: str
    counter: bool
    interval: float
    first: float
    distribution: str
    mean: float
    offset: float = 0
    first_distribution: str = "constant"
    interval_distribution: str = "constant"

    def applies(self, group):
        return self.target == (group.area if self.valid_for.lower() == "area" else group.name)


@dataclass
class ModelData:
    groups: dict
    routes: dict
    releases: list
    setups: dict = field(default_factory=dict)
    setup_min_runs: dict = field(default_factory=dict)
    pm: list = field(default_factory=list)
    breakdown: list = field(default_factory=list)
    transport: dict = field(default_factory=dict)
    source: str = ""

    @cached_property
    def epoch(self):
        return min(r.start for r in self.releases)

    def setup_parameters(self, eq, step):
        if not step.setup or (step.setup_when != "always" and eq.current_setup == step.setup):
            return "constant", 0.0, 0.0
        if step.setup_time is not None:
            return step.setup_distribution, step.setup_time, step.setup_offset
        for key in ((eq.current_setup, step.setup), (None, step.setup)):
            if key in self.setups:
                return "constant", self.setups[key], 0.0
        # Blank initial setup has no transition pair in some SMT etch groups.
        # Use the largest incoming transition as conservative initial setup.
        if eq.current_setup is None:
            incoming = [v for (old, new), v in self.setups.items() if new == step.setup]
            if incoming:
                return "constant", max(incoming), 0.0
        raise ValueError(f"Missing setup transition {eq.eqp_id}: {eq.current_setup} -> {step.setup}")


class DataLoader:
    def __init__(self, path, release_mode="periodic"):
        self.path = Path(path)
        self.release_mode = release_mode

    @staticmethod
    def rows(sheet):
        # Ignore inflated Excel dimensions, retaining real XML rows (including gaps).
        sheet.reset_dimensions()
        iterator = sheet.iter_rows(values_only=True)
        header = tuple(str(x).strip() if x is not None else "" for x in next(iterator))
        for row in iterator:
            if not any(x is not None for x in row):
                continue
            values = tuple(x.strip() if isinstance(x, str) else x for x in row)
            yield header, values + (None,) * max(0, len(header) - len(values))

    def load(self):
        w = openpyxl.load_workbook(self.path, read_only=True, data_only=True)
        try:
            return self._load(w)
        finally:
            w.close()

    def _load(self, w):
        groups, routes = {}, {}
        for h, r in self.rows(w["Toolgroups"]):
            d = dict(zip(h, r))
            if not d.get("TOOLGROUP"):
                continue
            name = d["TOOLGROUP"]
            kind = ("batch" if yes(d.get("BACTHINGTOOL", d.get("BATCHINGTOOL")))
                    else "cascading" if yes(d.get("CASCADINGTOOL")) else "table")
            if name in groups:
                raise ValueError(f"Duplicate toolgroup: {name}")
            groups[name] = ToolGroup(name, d["AREA"], int(d["NUMBER OF TOOLS"]), kind,
                d["TOOLGROUPLOCATION"], seconds(d["LOADINGTIME"], d["LT UNITS"]),
                seconds(d["UNLOADINGTIME"], d["ULT UNITS"]), d["DISPATCHING"],
                tuple(d.get(f"Ranking {i}") for i in (1, 2, 3)), d.get("TOOL WAKE UP Ranking"))
            if groups[name].count < 1 or groups[name].location.lower() not in {"fab", "delay"}:
                raise ValueError(f"Invalid tool count/location: {name}")

        for sheet in w:
            if not sheet.title.startswith("Route_"):
                continue
            steps = []
            for h, r in self.rows(sheet):
                if not r[0]:
                    continue
                if len(h) != 28 or h[8] != "OFFSET" or h[18] != "OFFSET":
                    raise ValueError(f"Unexpected 28-column route schema: {sheet.title}")
                s = RouteStep(int(r[1]), r[4], r[5], r[6], seconds(r[7], r[9]),
                    seconds(r[8], r[9]), seconds(r[10], r[11]), int(r[12] or 1), int(r[13] or 1),
                    r[14], r[15], r[16] or "constant",
                    None if r[17] is None else seconds(r[17], r[19]), seconds(r[18], r[19]),
                    integer(r[20]), number(r[21]), integer(r[23]), number(r[24], 100),
                    integer(r[25]), seconds(r[26], r[27]), r[2] or "")
                if s.toolgroup not in groups:
                    raise ValueError(f"{sheet.title}/{s.number}: unknown toolgroup {s.toolgroup}")
                if s.unit.lower() not in {"wafer", "lot", "batch"}:
                    raise ValueError(f"Unknown processing unit: {s.unit}")
                if not 0 <= s.sampling_probability <= 100 or not 0 <= s.rework_probability <= 100:
                    raise ValueError(f"Invalid probability: {sheet.title}/{s.number}")
                if s.mean < s.offset or s.batch_min < 1 or s.batch_max < s.batch_min:
                    raise ValueError(f"Invalid PT/batch: {sheet.title}/{s.number}")
                if s.rework_probability and s.rework_step is None:
                    raise ValueError("Rework probability without destination")
                steps.append(s)
            routes[sheet.title] = Route(sheet.title, steps)

        releases = []
        selected = "Lotrelease" if self.release_mode == "periodic" else "Lotrelease - variable due dates"
        if selected not in w.sheetnames:
            raise ValueError(f"Missing release sheet: {selected}")
        sheets = [selected] + (["Lotrelease Engineering"] if "Lotrelease Engineering" in w.sheetnames else [])
        for title in sheets:
            for h, r in self.rows(w[title]):
                d = dict(zip(h, r))
                if not d.get("PRODUCT NAME"):
                    continue
                periodic = title == "Lotrelease"
                spec = ReleaseSpec(d["PRODUCT NAME"], d["ROUTE NAME"], d["LOT NAME/TYPE"],
                    int(d["PRIORITY"]), yes(d.get("SUPERHOTLOT")), int(d["WAFERS PER LOT"]),
                    d["START DATE"], d["DUE DATE"],
                    seconds(d["RELEASE INTERVAL"], d["R UNITS"]) if periodic else None,
                    d.get("RELEASE DISTRIBUTION") or "constant", int(d.get("LOTS PER RELEASE") or 1))
                if spec.route not in routes or spec.wafers <= 0 or spec.count <= 0:
                    raise ValueError(f"Invalid lot release: {spec}")
                if periodic and spec.interval <= 0:
                    raise ValueError("Release interval must be positive")
                if not isinstance(spec.start, datetime) or not isinstance(spec.due, datetime):
                    raise ValueError("Release dates must be Excel dates")
                releases.append(spec)
        data = ModelData(groups, routes, releases, source=str(self.path.resolve()))
        for h, r in self.rows(w["Setups"]):
            d = dict(zip(h, r))
            data.setups[(d["CURRENT SETUP"], d["NEW SETUP"])] = seconds(d["SETUP TIME"], d["ST UNITS"])
            data.setup_min_runs[d["NEW SETUP"]] = int(d.get("MINMAL NUMBER OF RUNS", d.get("MINIMAL NUMBER OF RUNS")) or 0)
        if "Setup_Matrix_Implant_Gas" in w.sheetnames:
            for h, r in self.rows(w["Setup_Matrix_Implant_Gas"]):
                if "NEW SETUP" in h:
                    d = dict(zip(h, r))
                    data.setups[(d["CURRENT SETUP"], d["NEW SETUP"])] = seconds(d["SETUP TIME"], d["ST UNITS"])
                else:
                    raise ValueError("Setup_Matrix_Implant_Gas requires explicit CURRENT SETUP, NEW SETUP, SETUP TIME, ST UNITS columns")
        for h, r in self.rows(w["PM"]):
            d = dict(zip(h, r))
            counter = d["PM TYPE"] == "counter based"
            convert = (lambda v, u: float(v)) if counter else seconds
            data.pm.append(MaintenanceSpec(d["PM EVENT NAME"], d["PM EVENT VALID FOR TYPE"], d["TYPE NAME"],
                counter, convert(d["MTBeforePM"], d["MTBPM UNITS"]), convert(d["FOA"], d["FOA UNITS"]),
                d["TTR DISTRIBUTION"], seconds(d["MEAN"], d["TTR UNITS"]), seconds(d["OFFSET"], d["TTR UNITS"]),
                d["FIRST ONE AT DISTRIBUTION"]))
        for h, r in self.rows(w["Breakdown"]):
            d = dict(zip(h, r))
            data.breakdown.append(MaintenanceSpec(d["DOWN EVENT NAME"], d["DOWN EVENT VALID FOR TYPE"], d["TYPE NAME"],
                False, seconds(d["MTTF"], d["MTTF UNITS"]), seconds(d["FOA"], d["FOA UNITS"]),
                d["TTR DISTRIBUTION"], seconds(d["MTTR"], d["MTTR UNITS"]), 0,
                d["FIRST ONE AT DISTRIBUTION"], d["TTF DISTRIBUTION"]))
        for h, r in self.rows(w["Transport"]):
            d = dict(zip(h, r))
            data.transport[(d["FROM LOCATION"], d["TO LOCATION"])] = (
                d["TRANSPORTTIME DISTRIBUTION"], seconds(d["MEAN"], d["TT UNITS"]), seconds(d["OFFSET"], d["TT UNITS"]))
        for spec in data.pm + data.breakdown:
            if spec.interval <= 0 or spec.mean < spec.offset:
                raise ValueError(f"Invalid maintenance schedule: {spec.name}")
        return data
