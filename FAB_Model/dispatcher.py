"""Lexicographic lot ranking and tool wake-up selection."""


class Dispatcher:
    def __init__(self, data):
        self.data = data

    def eligible(self, lot, eq):
        ref = lot.route.dedication_anchor.get(lot.step.number)
        if ref is None or (ref == lot.step.number and ref not in lot.ltl_history):
            return True
        if ref not in lot.ltl_history:
            raise ValueError(f"{lot.lot_id}: LTL reference {ref} was not processed")
        return lot.ltl_history[ref] == eq.eqp_id

    def setup_mean(self, lot, eq):
        return self.data.setup_parameters(eq, lot.step)[1]

    @staticmethod
    def pipeline_eligible(lot, eq):
        """Do not change a cascading tool's recipe while it contains work."""
        if not eq.active:
            return True
        if eq.group.kind != "cascading" or "BLOCKED_OUTPUT" in eq.phases.values():
            return False
        return lot.step.setup == eq.current_setup and lot.step.setup_when != "always"

    def key(self, lot, eq, now):
        values = [-int(lot.super_hot)]
        # Setupavoidance is a ranking penalty, not an unconditional capacity lock.
        # It preserves progress when no lot of the current setup is waiting.
        avoid = (eq.current_setup is not None and lot.step.setup != eq.current_setup
                 and eq.setup_runs < self.data.setup_min_runs.get(eq.current_setup, 0))
        values.append(int(avoid) if eq.group.dispatching.lower() == "setupavoidancerule" else 0)
        for rule in eq.group.rankings:
            if not rule:
                continue
            normalized = rule.lower().strip()
            if normalized == "highest lotpriority":
                values.append(-lot.priority)
            elif normalized == "least setuptime":
                values.append(self.setup_mean(lot, eq))
            elif normalized == "critical ratio":
                values.append((lot.due_time_sec - now) / max(lot.remaining_time, 1e-9))
            elif normalized in {"fifo", "first in first out"}:
                values.append(lot.queue_time)
            else:
                raise ValueError(f"Unsupported dispatch ranking: {rule}")
        return (*values, lot.queue_time, lot.lot_id)

    @staticmethod
    def form_batch(first, candidates):
        """Bounded subset sum handles engineering lots with heterogeneous sizes.

        Require the selected lead lot. Keep the first ranked combination for
        each wafer count; prefer the fullest feasible batch for this lead lot.
        """
        limit = first.step.batch_max
        if first.wafers > limit:
            return []
        if len({l.wafers for l in candidates}) == 1:
            count = min(len(candidates), limit // first.wafers)
            return candidates[:count] if count * first.wafers >= first.step.batch_min else []
        choices = {first.wafers: [first]}
        for lot in candidates:
            if lot is first:
                continue
            for count, batch in list(choices.items()):
                new = count + lot.wafers
                if new <= limit and new not in choices:
                    choices[new] = batch + [lot]
        feasible = [n for n in choices if n >= first.step.batch_min]
        return choices[max(feasible)] if feasible else []
