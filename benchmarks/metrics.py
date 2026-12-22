"""Aggregate actual elapsed times and native resource measurements."""

import math
import os
import platform
import statistics
import subprocess
import sys
from pathlib import Path


def summary(samples, failures=0):
    """Use nearest-rank p95. Keep failed samples outside the percentiles."""
    ordered = sorted(samples)
    return {
        "samples": len(ordered),
        "failures": failures,
        "median": statistics.median(ordered) if ordered else None,
        "p95": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
    }


def environment(root):
    info = {
        "os": platform.system(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "cpu": platform.processor() or None,
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "allowed_logical_cpus": None,
        "system_ram_bytes": None,
        "address_space_limit_bytes": None,
        "git_commit": None,
        "git_dirty": None,
    }
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            info["system_ram_bytes"] = psutil.virtual_memory().total
            if hasattr(psutil.Process(), "cpu_affinity"):
                info["allowed_logical_cpus"] = len(psutil.Process().cpu_affinity())
        except (OSError, psutil.Error):
            pass
    if hasattr(os, "sched_getaffinity"):
        info["allowed_logical_cpus"] = len(os.sched_getaffinity(0))
    if sys.platform.startswith("linux"):
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemTotal:"):
                    info["system_ram_bytes"] = int(line.split()[1]) * 1024
                    break
        with open("/proc/cpuinfo", encoding="utf-8") as stream:
            for line in stream:
                if line.startswith("model name"):
                    info["cpu"] = line.split(":", 1)[1].strip()
                    break
    if os.name != "nt":
        import resource
        limit = resource.getrlimit(resource.RLIMIT_AS)[0]
        if limit != resource.RLIM_INFINITY:
            info["address_space_limit_bytes"] = limit
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                         stderr=subprocess.DEVNULL, timeout=5, text=True)
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=root, stderr=subprocess.DEVNULL,
            timeout=5, text=True)
        info.update(git_commit=commit.strip(), git_dirty=bool(dirty.strip()))
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def process_sample(pid):
    """Read the service process only. Report an unavailable metric as null."""
    if sys.platform.startswith("linux"):
        proc = Path("/proc") / str(pid)
        fields = {}
        for line in (proc / "status").read_text(encoding="ascii").splitlines():
            key, _, value = line.partition(":")
            if key in ("VmRSS", "VmHWM"):
                fields[key] = int(value.split()[0]) * 1024
        stat = (proc / "stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
        return {
            "rss_bytes": fields.get("VmRSS"),
            "peak_rss_bytes": fields.get("VmHWM"),
            "cpu_seconds": (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK"),
        }
    try:
        import psutil
    except ImportError:
        return {"rss_bytes": None, "peak_rss_bytes": None, "cpu_seconds": None}
    try:
        process = psutil.Process(pid)
        memory = process.memory_info()
        cpu = process.cpu_times()
    except psutil.Error as exc:
        raise OSError("Cannot inspect the owned service process.") from exc
    return {"rss_bytes": memory.rss, "peak_rss_bytes": getattr(memory, "peak_wset", None),
            "cpu_seconds": cpu.user + cpu.system}


def linux_runtime_state(pid):
    """Check actual process mappings and direct children at the sample point."""
    if not sys.platform.startswith("linux"):
        return None
    proc = Path("/proc") / str(pid)
    libraries = ("libcuda", "libcudart", "libnvidia", "libvulkan", "libonnxruntime",
                 "libllama", "libcactus")
    matches = set()
    for line in (proc / "maps").read_text(encoding="utf-8").splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6:
            name = Path(fields[5]).name.lower()
            matches.update(prefix for prefix in libraries if name.startswith(prefix))
    children = set()
    for thread in (proc / "task").iterdir():
        try:
            children.update((thread / "children").read_text(encoding="ascii").split())
        except FileNotFoundError:
            # A service request thread can exit after enumeration.
            if thread.exists():
                raise
    return {"checked_library_prefixes": libraries, "mapped_prefixes": sorted(matches),
            "direct_children": len(children)}
