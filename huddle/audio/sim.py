"""`huddle serve --simulate`: fake TVs that drift, so auto sync can be tried with no hardware."""
from __future__ import annotations

import numpy as np

from .clients import SERVER_CLOCK, SimListener, SimProgram


def simulated_listeners(devices: dict, seed: int = 1, start_delays: list[float] | None = None,
                        rebuffer_every_s: float = 150.0) -> dict[str, SimListener]:
    """One SimListener per (fake) device.

    Each TV starts 0-4 s behind the source and stalls for 0.5-3 s about every
    `rebuffer_every_s` (set 0 to disable), like a real box rebuffering.
    """
    rng = np.random.default_rng(seed)
    program = SimProgram()
    now = SERVER_CLOCK()
    t0 = now - 600  # the "game" started 10 minutes ago
    out = {}
    for i, (name, dev) in enumerate(devices.items()):
        delay = start_delays[i] if start_delays else float(rng.uniform(0, 4))
        rebuffers = []
        if rebuffer_every_s > 0:
            t = now + rng.exponential(rebuffer_every_s)
            while t < now + 6 * 3600:
                rebuffers.append((float(t), float(rng.uniform(0.5, 3.0))))
                t += rng.exponential(rebuffer_every_s)
        out[name] = SimListener(dev, program, start_delay=delay, t0=t0, rebuffers=rebuffers)
    return out
