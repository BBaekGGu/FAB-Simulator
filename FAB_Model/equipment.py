from dataclasses import dataclass, field


@dataclass
class ToolGroup:
    name: str
    area: str
    count: int
    kind: str = "table"
    location: str = "Fab"
    loading: float = 0
    unloading: float = 0
    dispatching: str = "SuperHotLotFIRST_and_Reservation"
    rankings: tuple = ("Highest Lotpriority", "Least Setuptime", "Critical Ratio")
    wake_rule: str | None = None
    equipment: list = field(default_factory=list)
    queue: list = field(default_factory=list)

    @property
    def virtual(self):
        return self.location.lower() == "delay"


@dataclass
class Equipment:
    eqp_id: str
    group: ToolGroup
    ordinal: int
    x: float
    y: float
    bay: int
    width: float = 2
    height: float = 2
    ports: tuple = ()
    zones: dict = field(default_factory=dict)
    current_setup: str | None = None
    setup_runs: int = 0
    cum_wafers: int = 0
    state: str = "IDLE"
    state_since: float = 0
    active: list = field(default_factory=list)
    phases: dict = field(default_factory=dict)
    reserved: bool = False
    gate_open: bool = True
    pending_pm: list = field(default_factory=list)
    pm_schedules: list = field(default_factory=list)
    down: bool = False
    maintenance: object = None
    maintenance_manager: object = None
    idle_workers: list = field(default_factory=list)
    gate_idle: object = None

    @property
    def available(self):
        return (not self.down and not self.pending_pm and not self.reserved
                and self.gate_open and
                (self.group.kind == "cascading" or not self.active))
