"""The development Mac's own figures for ``host.status`` ``pi`` (dev server only; never on the Pi).

Owner's decision 2026-11-28: the Mac proof of concept shows the Mac's CPU, memory, temperature and disk writes in
the fields the contract names for the Pi. They are this machine's real measurements, not samples:

- CPU: Mach ``host_statistics(HOST_CPU_LOAD_INFO)`` ticks, busy share between two reads (the first read covers
  the time since boot), like ``/proc/stat`` on the Pi.
- RAM: Activity Monitor's "Memory Used" (app memory + wired + compressed) from ``host_statistics64(HOST_VM_INFO64)``
  over ``hw.memsize``.
- Temperature: the hottest CPU die sensor (``PMU tdie*``) through IOKit's HID event system. That interface is
  private but needs no root; if it stops working, ``available()`` is False and no ``host.status`` is sent.
- Disk writes over 24 h: the block storage drivers' ``Bytes (Write)`` counters (``ioreg``) through the same 24 h
  window as the Pi's card writes. A Mac SSD writes far more than the Pi's 100 MB/day card budget the HUD shows.

Standard library only (``ctypes``): no dependency is added for a development convenience.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any, Final

from atlas.core.hoststatus import WriteWindow

Json = dict[str, Any]

HOST_CPU_LOAD_INFO: Final = 3
HOST_VM_INFO64: Final = 4
CPU_STATE_IDLE: Final = 2
TEMP_SENSOR_PREFIX: Final = "PMU tdie"
TEMP_PLAUSIBLE_C: Final = (-20.0, 150.0)  # unused sensors report about -9200
IOREG: Final = "/usr/sbin/ioreg"
_WRITE_BYTES: Final = re.compile(rb'"Bytes \(Write\)"=(\d+)')


def _running_on_macos() -> bool:
    """True on the development Mac.

    The comparison stays in this function. An inline ``sys.platform`` check is a constant to mypy,
    so on Linux the Mac-only body is unreachable and the ctypes handles are never typed. Callers
    see a plain ``bool``. Tests patch ``macmetrics.sys.platform``.
    """
    return sys.platform == "darwin"


def _load_library(name: str, *, use_errno: bool = False) -> ctypes.CDLL:
    path = ctypes.util.find_library(name)
    if not path:
        raise OSError(f"{name} not found")
    return ctypes.CDLL(path, use_errno=use_errno)


class _VmStatistics64(ctypes.Structure):
    """``struct vm_statistics64`` (mach/vm_statistics.h)."""

    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


class _Mach:
    """Mach host statistics and ``sysctlbyname`` through libSystem."""

    def __init__(self) -> None:
        if not _running_on_macos():
            raise OSError("not macOS")
        lib = _load_library("System", use_errno=True)
        lib.mach_host_self.restype = ctypes.c_uint32
        lib.host_statistics.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        lib.host_statistics64.argtypes = lib.host_statistics.argtypes
        lib.host_page_size.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_size_t)]
        lib.sysctlbyname.argtypes = [
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        self._lib = lib
        self._host = lib.mach_host_self()  # one send right for the process's lifetime

    def cpu_ticks(self) -> tuple[int, int]:
        """(busy, total) ticks since boot, all CPUs."""
        ticks = (ctypes.c_uint32 * 4)()
        count = ctypes.c_uint32(4)
        if self._lib.host_statistics(self._host, HOST_CPU_LOAD_INFO, ticks, ctypes.byref(count)) != 0:
            raise OSError("host_statistics failed")
        total = sum(ticks)
        return total - ticks[CPU_STATE_IDLE], total

    def memory_used(self) -> tuple[int, int]:
        """(used, total) bytes, used as Activity Monitor counts it."""
        vm = _VmStatistics64()
        count = ctypes.c_uint32(ctypes.sizeof(vm) // 4)
        if self._lib.host_statistics64(self._host, HOST_VM_INFO64, ctypes.byref(vm), ctypes.byref(count)) != 0:
            raise OSError("host_statistics64 failed")
        page = ctypes.c_size_t()
        if self._lib.host_page_size(self._host, ctypes.byref(page)) != 0:
            raise OSError("host_page_size failed")
        app = max(vm.internal_page_count - vm.purgeable_count, 0)
        used = (app + vm.wire_count + vm.compressor_page_count) * page.value
        return used, self._sysctl_u64(b"hw.memsize")

    def boot_time(self) -> float:
        tv = (ctypes.c_int64 * 2)()  # struct timeval: tv_sec (long), tv_usec (int, padded)
        size = ctypes.c_size_t(ctypes.sizeof(tv))
        if self._lib.sysctlbyname(b"kern.boottime", tv, ctypes.byref(size), None, 0) != 0:
            raise OSError(ctypes.get_errno(), "sysctl kern.boottime")
        return float(tv[0])

    def _sysctl_u64(self, name: bytes) -> int:
        value = ctypes.c_uint64()
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if self._lib.sysctlbyname(name, ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
            raise OSError(ctypes.get_errno(), name.decode())
        return value.value


class _Sensors:
    """CPU die temperatures from IOKit's HID event system (``kIOHIDEventTypeTemperature``)."""

    UTF8: Final = 0x08000100
    EVENT_TEMPERATURE: Final = 15

    def __init__(self) -> None:
        if not _running_on_macos():
            raise OSError("not macOS")
        v, p = ctypes.c_void_p, ctypes.c_char_p
        cf = _load_library("CoreFoundation")
        iokit = _load_library("IOKit")
        cf.CFStringCreateWithCString.restype = v
        cf.CFStringCreateWithCString.argtypes = [v, p, ctypes.c_uint32]
        cf.CFNumberCreate.restype = v
        cf.CFNumberCreate.argtypes = [v, ctypes.c_int, v]
        cf.CFDictionaryCreate.restype = v
        cf.CFDictionaryCreate.argtypes = [v, ctypes.POINTER(v), ctypes.POINTER(v), ctypes.c_long, v, v]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [v]
        cf.CFArrayGetValueAtIndex.restype = v
        cf.CFArrayGetValueAtIndex.argtypes = [v, ctypes.c_long]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [v, p, ctypes.c_long, ctypes.c_uint32]
        cf.CFRelease.argtypes = [v]
        iokit.IOHIDEventSystemClientCreate.restype = v
        iokit.IOHIDEventSystemClientCreate.argtypes = [v]
        iokit.IOHIDEventSystemClientSetMatching.argtypes = [v, v]
        iokit.IOHIDEventSystemClientCopyServices.restype = v
        iokit.IOHIDEventSystemClientCopyServices.argtypes = [v]
        iokit.IOHIDServiceClientCopyProperty.restype = v
        iokit.IOHIDServiceClientCopyProperty.argtypes = [v, v]
        iokit.IOHIDServiceClientCopyEvent.restype = v
        iokit.IOHIDServiceClientCopyEvent.argtypes = [v, ctypes.c_int64, ctypes.c_int32, ctypes.c_int64]
        iokit.IOHIDEventGetFloatValue.restype = ctypes.c_double
        iokit.IOHIDEventGetFloatValue.argtypes = [v, ctypes.c_int32]
        self._cf, self._iokit = cf, iokit

        def number(value: int) -> Any:
            raw = ctypes.c_int32(value)
            return cf.CFNumberCreate(None, 3, ctypes.byref(raw))  # kCFNumberSInt32Type

        # Apple vendor usage page 0xff00, usage 5: temperature sensors.
        keys = (v * 2)(self._string("PrimaryUsagePage"), self._string("PrimaryUsage"))
        values = (v * 2)(number(0xFF00), number(5))
        key_cb = v.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        value_cb = v.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        matching = cf.CFDictionaryCreate(None, keys, values, 2, ctypes.addressof(key_cb), ctypes.addressof(value_cb))
        self._client = iokit.IOHIDEventSystemClientCreate(None)
        if not self._client or not matching:
            raise OSError("IOHIDEventSystemClient unavailable")
        iokit.IOHIDEventSystemClientSetMatching(self._client, matching)
        self._product = self._string("Product")
        services = iokit.IOHIDEventSystemClientCopyServices(self._client)
        if not services:
            raise OSError("no HID temperature services")
        # Keep only the die sensors' service handles; the array (and so the handles) lives as long as this object.
        self._services = services
        self._die = [
            cf.CFArrayGetValueAtIndex(services, i)
            for i in range(cf.CFArrayGetCount(services))
            if self._name(cf.CFArrayGetValueAtIndex(services, i)).startswith(TEMP_SENSOR_PREFIX)
        ]
        if not self._die:
            raise OSError("no CPU die sensors")

    def _string(self, text: str) -> Any:
        return self._cf.CFStringCreateWithCString(None, text.encode(), self.UTF8)

    def _name(self, service: Any) -> str:
        name = self._iokit.IOHIDServiceClientCopyProperty(service, self._product)
        if not name:
            return ""
        buf = ctypes.create_string_buffer(128)
        ok = self._cf.CFStringGetCString(name, buf, 128, self.UTF8)
        self._cf.CFRelease(name)
        return buf.value.decode("utf-8", "replace") if ok else ""

    def die_temps(self) -> list[float]:
        out = []
        for service in self._die:
            event = self._iokit.IOHIDServiceClientCopyEvent(service, self.EVENT_TEMPERATURE, 0, 0)
            if event:
                out.append(self._iokit.IOHIDEventGetFloatValue(event, self.EVENT_TEMPERATURE << 16))
                self._cf.CFRelease(event)
        return out


def ioreg_write_bytes() -> int:
    """Bytes written since boot, summed over the block storage drivers."""
    out = subprocess.run(  # noqa: S603 (fixed absolute path and arguments)
        [IOREG, "-r", "-c", "IOBlockStorageDriver", "-w0", "-d1"], capture_output=True, timeout=5, check=True
    ).stdout
    counts = [int(m) for m in _WRITE_BYTES.findall(out)]
    if not counts:
        raise LookupError("no block storage write counters")
    return sum(counts)


class MacMetrics:
    """``HostMetrics`` for the development Mac. Every reader is injectable for tests."""

    def __init__(
        self,
        *,
        cpu: Callable[[], tuple[int, int]] | None = None,
        memory: Callable[[], tuple[int, int]] | None = None,
        temps: Callable[[], list[float]] | None = None,
        write_bytes: Callable[[], int] = ioreg_write_bytes,
        uptime: Callable[[], float] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        mach: _Mach | None = None
        if cpu is None or memory is None or uptime is None:
            mach = _Mach()
        self._cpu = cpu or mach.cpu_ticks  # type: ignore[union-attr]
        self._memory = memory or mach.memory_used  # type: ignore[union-attr]
        self._uptime = uptime or (lambda: time.time() - mach.boot_time())  # type: ignore[union-attr]
        self._temps = temps or _Sensors().die_temps
        self._write_bytes = write_bytes
        self._clock = clock
        self._last_cpu: tuple[int, int] | None = None
        self._writes = WriteWindow()

    def available(self) -> bool:
        try:
            self._cpu()
            self._memory()
            self._temp()
            self._write_bytes()
            self._uptime()
        except (OSError, ValueError, LookupError, subprocess.SubprocessError):
            return False
        return True

    def read(self) -> Json:
        cpu = self._cpu()
        last, self._last_cpu = self._last_cpu, cpu
        busy, total = (cpu[0] - last[0], cpu[1] - last[1]) if last else cpu
        used, mem_total = self._memory()
        written, window = self._writes.observe(self._write_bytes(), self._uptime(), self._clock())
        return {
            "cpu_pct": round(100.0 * busy / total, 1) if total > 0 else 0.0,
            "ram_pct": round(min(100.0, 100.0 * used / mem_total), 1),
            "temp_c": round(self._temp(), 1),
            "disk_write_mb_24h": round(written / 1e6, 1),
            "disk_write_window": window,
        }

    def _temp(self) -> float:
        lo, hi = TEMP_PLAUSIBLE_C
        valid = [t for t in self._temps() if lo < t < hi]
        if not valid:
            raise LookupError("no plausible die temperature")
        return max(valid)
