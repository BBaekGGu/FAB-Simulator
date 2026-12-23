"""salabim live animation and dependency-free, inspectable SVG snapshot."""
from html import escape

COLORS = {"IDLE": "#64748b", "TRANSFER": "#60a5fa", "LOADING": "#38bdf8",
          "PROCESSING": "#22c55e", "UNLOADING": "#a78bfa", "SETUP": "#f59e0b",
          "PM_DOWN": "#f97316", "BREAKDOWN": "#ef4444", "BLOCKED_OUTPUT": "#ec4899"}
class Animator2D:
    def __init__(self, model):
        self.model = model
        env, c = model.env, model.config
        env.width(1500)
        env.height(850)
        env.x0(-8)
        env.x1(c.fab_width + 8)
        env.y0(-38)
        env.background_color("#0f172a")
        env.speed(c.animation_speed)
        env.AnimateRectangle(spec=(0, 0, c.fab_width, c.fab_height), fillcolor="", linecolor="#94a3b8")
        for row in model.bays.to_dict("records"):
            x, y, w, h = row["X"], row["Y"], row["WIDTH"], row["HEIGHT"]
            env.AnimateRectangle(spec=(x, y, x + w, y + h), fillcolor="", linecolor="#334155")
            label_y = c.fab_height + 6 if row["BAY"] > c.bay_columns else y + h + 2
            env.AnimateText(text=f"B{row['BAY']:02d}", x=x + w / 2, y=label_y, fontsize=3.5, textcolor="#cbd5e1")
        for row in model.inter_bays.to_dict("records"):
            env.AnimateLine(spec=(row["X1"], row["Y1"], row["X2"], row["Y2"]), linecolor="#38bdf8", linewidth=2)
        for eq in model.equipment.values():
            env.AnimateRectangle(spec=(eq.x, eq.y, eq.x + eq.width, eq.y + eq.height),
                fillcolor=lambda arg, t: COLORS[arg.state], arg=eq, linecolor="")
        env.AnimateText(text=lambda t: f"LVHM FAB {c.model_version.upper()} | Day {t / 86400:.2f} | Released {model.released} | Completed {model.completed} | WIP {model.released - model.completed}",
                        x=0, y=-10, text_anchor="w", fontsize=6, textcolor="white")
        for i, (state, color) in enumerate(COLORS.items()):
            env.AnimateText(text=state, x=i * c.fab_width / len(COLORS), y=-20, text_anchor="w", fontsize=3.1, textcolor=color)
        env.animate(True)


def export_layout_svg(model, path):
    c = model.config
    width, height = 1500, 850
    sx, sy = 1440 / c.fab_width, 700 / c.fab_height
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="1500" height="850" fill="#0f172a"/>',
        f'<text x="30" y="34" fill="white" font-family="sans-serif" font-size="23">FAB {c.model_version.upper()} | {len(model.equipment)} tools | {len(model.data.routes)} routes</text>',
        f'<text x="30" y="60" fill="#cbd5e1" font-family="sans-serif" font-size="14">Day {model.now / 86400:.2f} | WIP {model.released - model.completed} | Completed {model.completed} | Synthetic layout (metres)</text>']
    for row in model.bays.to_dict("records"):
        x, y = 30 + row["X"] * sx, 90 + row["Y"] * sy
        parts.append(f'<rect x="{x}" y="{y}" width="{row["WIDTH"] * sx}" height="{row["HEIGHT"] * sy}" fill="none" stroke="#334155"/>')
        parts.append(f'<text x="{x + 4}" y="{y - 4}" fill="#94a3b8" font-size="11" font-family="sans-serif">B{row["BAY"]:02d}</text>')
    for row in model.inter_bays.to_dict("records"):
        y = 90 + row["Y1"] * sy
        parts.append(f'<line x1="30" x2="1470" y1="{y}" y2="{y}" stroke="#38bdf8" stroke-width="2"/>')
    for eq in model.equipment.values():
        parts.append(f'<rect x="{30 + eq.x * sx}" y="{90 + eq.y * sy}" width="{eq.width * sx}" height="{eq.height * sy}" fill="{COLORS[eq.state]}"><title>{escape(eq.eqp_id)}: {eq.state}</title></rect>')
    for i, (state, color) in enumerate(COLORS.items()):
        x = 30 + i * 160
        parts.append(f'<rect x="{x}" y="815" width="10" height="10" fill="{color}"/><text x="{x+16}" y="825" fill="#cbd5e1" font-family="sans-serif" font-size="11">{state}</text>')
    parts.append('</svg>')
    path.write_text('\n'.join(parts), encoding="utf-8")
