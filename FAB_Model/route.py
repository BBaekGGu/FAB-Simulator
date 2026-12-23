from dataclasses import dataclass, field


def sample(rng, distribution, mean, offset=0.0):
    distribution = (distribution or "constant").strip().lower()
    if mean < 0 or offset < 0 or (distribution == "uniform" and offset > mean):
        raise ValueError(f"Invalid time distribution: {mean=}, {offset=}")
    if distribution == "constant":
        return mean
    if distribution == "uniform":
        return rng.uniform(mean - offset, mean + offset)
    if distribution == "exponential":
        return rng.expovariate(1 / mean) if mean else 0.0
    raise ValueError(f"Unsupported distribution: {distribution}")


@dataclass
class RouteStep:
    number: int
    toolgroup: str
    unit: str = "Lot"
    distribution: str = "constant"
    mean: float = 0
    offset: float = 0
    cascade_interval: float = 0
    batch_min: int = 1
    batch_max: int = 1
    setup: str | None = None
    setup_when: str | None = None
    setup_distribution: str = "constant"
    setup_time: float | None = None
    setup_offset: float = 0
    ltl_step: int | None = None
    rework_probability: float = 0
    rework_step: int | None = None
    sampling_probability: float = 100
    cqt_target: int | None = None
    cqt_limit: float = 0
    description: str = ""

    def processing_time(self, rng, wafers, kind):
        raw = sample(rng, self.distribution, self.mean, self.offset)
        return self.duration_from_raw(raw, wafers, kind)

    def duration_from_raw(self, raw, wafers, kind):
        if self.unit.lower() != "wafer":
            return raw
        if kind == "cascading":
            return raw + self.cascade_interval * (wafers - 1)
        return raw * wafers


@dataclass
class Route:
    name: str
    steps: list[RouteStep]
    indices: dict = field(init=False)
    ltl_references: set = field(init=False)
    dedication_anchor: dict = field(init=False)

    def __post_init__(self):
        self.indices = {s.number: i for i, s in enumerate(self.steps)}
        if len(self.indices) != len(self.steps):
            raise ValueError(f"Duplicate steps in {self.name}")
        self.ltl_references = {s.ltl_step for s in self.steps if s.ltl_step is not None}
        for s in self.steps:
            for ref in (s.ltl_step, s.rework_step, s.cqt_target):
                if ref is not None and ref not in self.indices:
                    raise ValueError(f"{self.name}/{s.number}: missing referenced step {ref}")
        # SMT LVHM stores forward links (e.g. 13 -> 113 -> 351); the
        # requested backward-reference schema is also supported. Treat a
        # connected chain as one dedication family, anchored at its first visit.
        parent = {s.number: s.number for s in self.steps}

        def root(n):
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        linked = set()
        for s in self.steps:
            if s.ltl_step is not None:
                target = self.steps[self.indices[s.ltl_step]]
                if target.toolgroup != s.toolgroup:
                    raise ValueError(f"LTL links different toolgroups: {self.name}/{s.number}")
                a, b = root(s.number), root(s.ltl_step)
                parent[max(a, b, key=self.indices.get)] = min(a, b, key=self.indices.get)
                linked.update((s.number, s.ltl_step))
        self.dedication_anchor = {n: root(n) for n in linked}

    def remaining_time(self, index, wafers, groups):
        return sum(s.duration_from_raw(s.mean, wafers, groups[s.toolgroup].kind)
                   * s.sampling_probability / 100 for s in self.steps[index:])
