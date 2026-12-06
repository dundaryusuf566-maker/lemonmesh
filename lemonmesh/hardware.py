"""Read-only hardware snapshot; no benchmark or optimization claims."""
import ctypes
import os
import platform
import shutil


def memory_snapshot():
    if os.name == "nt":
        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "available", "page", "available_page", "virtual", "available_virtual", "extended")]
        memory = Memory()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            return {"total_bytes": memory.total, "available_bytes": memory.available}
    elif platform.system() == "Linux":
        try:
            with open("/proc/meminfo") as file:
                values = {row.split(':')[0]: int(row.split()[1]) * 1024 for row in file}
            return {"total_bytes": values["MemTotal"], "available_bytes": values["MemAvailable"]}
        except (OSError, KeyError, ValueError):
            pass
    return None


def snapshot():
    result = {"platform": platform.platform(), "logical_cpus": os.cpu_count(),
              "processor": platform.processor(), "memory": memory_snapshot(), "disks": []}
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                result["processor"] = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass

    for path in (["C:\\", "D:\\"] if os.name == "nt" else ["/"]):
        try:
            usage = shutil.disk_usage(path)
            result["disks"].append({"path": path, "total_bytes": usage.total, "free_bytes": usage.free})
        except OSError:
            pass
    return result
