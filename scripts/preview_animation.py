"""Render a short salabim animation without opening a desktop window."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Data.config import SimConfig
from Simulation_Engine.sim_env import FabSimulation

output = Path("outputs/animation_preview")
output.mkdir(parents=True, exist_ok=True)
model = FabSimulation(SimConfig(duration=86400, output_dir=output, animate=True, enable_breakdown=False,
                               animation_blind=True, animation_speed=86400))
model.env.video(str(output / "preview.gif"))
model.run()
model.env.video_close()
print(output / "preview.gif")
