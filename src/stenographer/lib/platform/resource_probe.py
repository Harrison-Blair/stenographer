# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import os
import time


class ResourceProbe:
    """Sample only registered processes and anonymous host aggregates.

    psutil performs native host calls. CPU utilization needs two observations;
    the first is unknown. Missing process samples never masquerade as zero.
    CPU totals accumulate observations by process identity so retiring a child
    cannot subtract work. Work after its final observation remains unmeasured.
    """

    def __init__(self):
        self._host_cpu = None
        self._process_cpu: dict[tuple[int, float], float] = {}
        self._cpu_total = 0.0

    def __call__(self, pids=()) -> dict:
        import psutil

        reasons = {}
        result = {
            "monotonic_seconds": time.monotonic(),
            "cpu_seconds": None,
            "resident_bytes": None,
            "host_cpu_percent": None,
            "host_memory_used_bytes": None,
            "host_memory_total_bytes": None,
            "reasons": reasons,
        }
        rss = 0
        complete = True
        registered = {os.getpid(), *pids}
        for pid in registered:
            try:
                process = psutil.Process(pid)
                with process.oneshot():
                    times = process.cpu_times()
                    identity = (pid, process.create_time())
                    cpu = times.user + times.system
                    self._cpu_total += max(0.0, cpu - self._process_cpu.get(identity, 0.0))
                    self._process_cpu[identity] = cpu
                    rss += process.memory_info().rss
            except (psutil.Error, OSError):
                complete = False
        for identity in list(self._process_cpu):
            if identity[0] not in registered and not psutil.pid_exists(identity[0]):
                del self._process_cpu[identity]
        if complete:
            result.update(cpu_seconds=self._cpu_total, resident_bytes=rss)
        else:
            reasons["application"] = "registered_process_unavailable"
        try:
            memory = psutil.virtual_memory()
            result.update(
                host_memory_used_bytes=memory.total - memory.available,
                host_memory_total_bytes=memory.total,
            )
            times = psutil.cpu_times()
            # Linux guest times are already included in user/nice.
            total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
            idle = times.idle + getattr(times, "iowait", 0)
            if self._host_cpu is not None:
                previous_total, previous_idle = self._host_cpu
                elapsed = total - previous_total
                if elapsed > 0:
                    result["host_cpu_percent"] = max(
                        0.0, min(100.0, 100 * (1 - (idle - previous_idle) / elapsed))
                    )
            else:
                reasons["host_cpu"] = "baseline_required"
            self._host_cpu = total, idle
        except (psutil.Error, OSError):
            reasons["host"] = "host_probe_unavailable"
        return result
