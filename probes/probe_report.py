"""Write the shareable UTF-8 report within its line and byte budgets."""

import platform
import textwrap


MAX_LINES = 200
MAX_BYTES = 16 * 1024


def _line(value):
    return " ".join(str(value).splitlines()).strip()


def _encoded(lines):
    return ("\n".join(lines) + "\n").encode("utf-8")


def _fits(lines):
    return len(lines) <= MAX_LINES and len(_encoded(lines)) <= MAX_BYTES


def pages(record):
    header = [
        f"Alias Model Diff | M0b | {record['run_id']}",
        f"Build: {record['version']} | git={record['commit']} | {record['built']}",
        f"Config: {record['config']}",
        f"Target: Alias AutoStudio 2027.1 | runtime: {record['runtime']}",
        f"OS: {record['os']} | RAM: {record['ram']}",
    ]
    if "input_note" in record:
        header.append(record["input_note"])
    rows = []
    detail = []
    more = []
    for check in record["checks"]:
        name, status, lines = check["id"], check["status"], check["lines"]
        summary = _line(lines[0]) if lines else ""
        rows.append(textwrap.shorten(f"{name} {status} | {summary}", 220))
        if status == "PASS":
            continue
        for index, line in enumerate(lines[1:]):
            line = f"{name} | " + textwrap.shorten(_line(line), 260)
            (detail if index < 9 else more).append(line)
    manual = record.get("manual", [])
    first = header + [""] + rows + [""] + manual
    tail_room = "Continued in probe_report_part2.txt. Full logs are stored locally."
    result = [first]
    for ordinal, entry in enumerate(detail + more):
        # Keep each warning or failure to ten lines on part one.
        if (ordinal == len(detail) and more and len(result) == 1) or not _fits(
            result[-1] + [entry, tail_room]
        ):
            result.append(header + [f"Part {len(result) + 1}", ""])
        result[-1].append(entry)
    for index, lines in enumerate(result[:-1]):
        lines.append(f"Continued in probe_report_part{index + 2}.txt. Full logs are stored locally.")
    for lines in result:
        if not _fits(lines):
            raise ValueError("probe report exceeds its UTF-8 budget")
    return [_encoded(lines) for lines in result]


def ram_label():
    if platform.system() != "Windows":
        return "unavailable"

    import ctypes
    from ctypes import wintypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.DWORD),
            ("load", wintypes.DWORD),
            ("total_phys", ctypes.c_uint64),
            ("avail_phys", ctypes.c_uint64),
            ("total_page", ctypes.c_uint64),
            ("avail_page", ctypes.c_uint64),
            ("total_virtual", ctypes.c_uint64),
            ("avail_virtual", ctypes.c_uint64),
            ("avail_extended", ctypes.c_uint64),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    memory_status = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
    memory_status.argtypes = [ctypes.POINTER(MemoryStatus)]
    memory_status.restype = wintypes.BOOL
    if memory_status(ctypes.byref(status)):
        return f"{status.total_phys / 1024**3:.1f} GiB"
    return "unavailable"
