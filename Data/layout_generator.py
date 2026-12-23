"""Deterministic synthetic 40-bay layout, scaled to actual equipment counts."""
import math
import pandas as pd


def generate_bays(config):
    bw = config.fab_width / config.bay_columns
    bh = config.fab_height / config.bay_rows
    bays = []
    for bay in range(40):
        x = (bay % config.bay_columns) * bw
        y = (bay // config.bay_columns) * bh
        bays.append({"BAY": bay + 1, "X": x + 1, "Y": y + 8, "WIDTH": bw - 2, "HEIGHT": bh - 16})
    return bays


def generate_layout(groups, config):
    physical = [(g, i) for g in sorted(groups.values(), key=lambda g: (g.area, g.name))
                if not g.virtual for i in range(1, g.count + 1)]
    bays, rows = generate_bays(config), []
    capacity = max(1, math.ceil(len(physical) / 40))
    columns = 2
    slots = math.ceil(capacity / columns)
    for n, (g, i) in enumerate(physical):
        bay = min(n // capacity, 39)
        slot = n % capacity
        b = bays[bay]
        width = b["WIDTH"] * 0.26
        height = min(4.0, b["HEIGHT"] / slots * 0.65)
        x = b["X"] + b["WIDTH"] * (0.12 + (slot % columns) * 0.52)
        y = b["Y"] + (slot // columns + 0.5) * b["HEIGHT"] / slots
        row = {"EQP_ID": f"{g.name}_{i:03d}", "TOOLGROUP": g.name, "AREA": g.area,
               "ORDINAL": i, "BAY": bay + 1, "POS_X": x, "POS_Y": y,
               "WIDTH": width, "HEIGHT": height,
               "PORTS": tuple((x + width * (j + 0.5) / 4, y) for j in range(4))}
        for size in config.zone_sizes:
            row[f"ZONE_{size}"] = (int(x * size / config.fab_width),
                                   int(y * size / config.fab_height))
        rows.append(row)
    inter = pd.DataFrame([{"INTER_BAY": i + 1, "X1": 0, "Y1": y,
                           "X2": config.fab_width, "Y2": y}
                          for i, y in enumerate((4, config.fab_height / 2, config.fab_height - 4))])
    return pd.DataFrame(rows), pd.DataFrame(bays), inter
