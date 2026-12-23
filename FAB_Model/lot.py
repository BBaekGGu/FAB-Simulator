from dataclasses import dataclass, field
from FAB_Model.route import Route


@dataclass
class Lot:
    lot_id: str
    product: str
    route: Route
    wafers: int
    priority: int
    super_hot: bool
    release_time: float
    due_time_sec: float
    index: int = 0
    ltl_history: dict = field(default_factory=dict)
    reworked_steps: set = field(default_factory=set)
    active_cqts: dict = field(default_factory=dict)
    location: object = None
    queue_time: float = 0
    remaining_time: float = 0
    completed_time: float | None = None
    component: object = None
    rng_route: object = None       # per-lot stream for sampling decisions (CRN)
    rng_transport: object = None   # per-lot stream for V1 transport times (CRN)

    @property
    def step(self):
        return self.route.steps[self.index]


@dataclass
class Batch:
    lots: list[Lot]

    @property
    def wafers(self):
        return sum(l.wafers for l in self.lots)

    def __post_init__(self):
        if not self.lots:
            raise ValueError("Empty batch")
        first = self.lots[0]
        if any((l.product, l.route.name, l.step.number) !=
               (first.product, first.route.name, first.step.number) for l in self.lots):
            raise ValueError("Batch requires same product and same route step")
