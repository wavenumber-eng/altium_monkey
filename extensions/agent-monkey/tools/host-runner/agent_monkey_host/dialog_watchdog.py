"""Capture unexpected visible windows on an inactive X2 desktop."""

from __future__ import annotations

import ctypes
import json
import os
import struct
import threading
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

_GENERIC_ALL = 0x10000000
_GW_OWNER = 4
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_WM_CLOSE = 0x0010
_SMTO_ABORTIFHUNG = 0x0002
_DIALOG_CLASSES = {"#32770", "TMessageForm"}
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class _Win32:
    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("dialog monitoring requires Windows")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        self.open_desktop = self.user32.OpenDesktopW
        self.open_desktop.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        self.open_desktop.restype = wintypes.HANDLE
        self.close_desktop = self.user32.CloseDesktop
        self.close_desktop.argtypes = [wintypes.HANDLE]
        self.close_desktop.restype = wintypes.BOOL
        self.set_thread_desktop = self.user32.SetThreadDesktop
        self.set_thread_desktop.argtypes = [wintypes.HANDLE]
        self.set_thread_desktop.restype = wintypes.BOOL
        self.enum_windows = self.user32.EnumWindows
        self.enum_windows.argtypes = [_ENUM, wintypes.LPARAM]
        self.enum_windows.restype = wintypes.BOOL
        self.enum_children = self.user32.EnumChildWindows
        self.enum_children.argtypes = [wintypes.HWND, _ENUM, wintypes.LPARAM]
        self.enum_children.restype = wintypes.BOOL
        self.is_visible = self.user32.IsWindowVisible
        self.is_visible.argtypes = [wintypes.HWND]
        self.is_visible.restype = wintypes.BOOL
        self.get_pid = self.user32.GetWindowThreadProcessId
        self.get_pid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.get_pid.restype = wintypes.DWORD
        self.get_class = self.user32.GetClassNameW
        self.get_class.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.get_class.restype = ctypes.c_int
        self.get_rect = self.user32.GetWindowRect
        self.get_rect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.get_rect.restype = wintypes.BOOL
        self.get_window = self.user32.GetWindow
        self.get_window.argtypes = [wintypes.HWND, wintypes.UINT]
        self.get_window.restype = wintypes.HWND
        self.send_timeout = self.user32.SendMessageTimeoutW
        self.send_timeout.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self.send_timeout.restype = wintypes.LPARAM
        self.post_message = self.user32.PostMessageW
        self.post_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.post_message.restype = wintypes.BOOL
        self.get_dc = self.user32.GetDC
        self.get_dc.argtypes = [wintypes.HWND]
        self.get_dc.restype = wintypes.HDC
        self.release_dc = self.user32.ReleaseDC
        self.release_dc.argtypes = [wintypes.HWND, wintypes.HDC]
        self.release_dc.restype = ctypes.c_int
        self.print_window = self.user32.PrintWindow
        self.print_window.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        self.print_window.restype = wintypes.BOOL

        self.create_dc = self.gdi32.CreateCompatibleDC
        self.create_dc.argtypes = [wintypes.HDC]
        self.create_dc.restype = wintypes.HDC
        self.create_bitmap = self.gdi32.CreateCompatibleBitmap
        self.create_bitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        self.create_bitmap.restype = wintypes.HBITMAP
        self.select_object = self.gdi32.SelectObject
        self.select_object.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self.select_object.restype = wintypes.HGDIOBJ
        self.get_bits = self.gdi32.GetDIBits
        self.get_bits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.UINT,
        ]
        self.get_bits.restype = ctypes.c_int
        self.delete_object = self.gdi32.DeleteObject
        self.delete_object.argtypes = [wintypes.HGDIOBJ]
        self.delete_object.restype = wintypes.BOOL
        self.delete_dc = self.gdi32.DeleteDC
        self.delete_dc.argtypes = [wintypes.HDC]
        self.delete_dc.restype = wintypes.BOOL


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


@dataclass
class DialogRecord:
    first_seen_utc: str
    hwnd: int
    process_id: int
    window_class: str
    caption: str
    rect: tuple[int, int, int, int]
    owner_hwnd: int
    child_texts: list[str]
    buttons: list[str]
    screenshot: str

    def to_json(self) -> dict[str, object]:
        return asdict(self)


class DialogWatchdog(threading.Thread):
    """Inventory windows and capture dialogs without interacting with them
    (except closing Altium's 'Update Available' startup nag via WM_CLOSE when
    dismiss_startup_update_nags=True)."""

    def __init__(
        self,
        *,
        desktop_name: str,
        x2_pid: int,
        output_directory: Path,
        poll_seconds: float = 1.0,
        on_dialog: Callable[[DialogRecord], None] | None = None,
        expected_window_captions: frozenset[str] = frozenset(),
        expected_native_windows: frozenset[tuple[str, str]] = frozenset(),
        dismiss_startup_update_nags: bool = False,
    ) -> None:
        super().__init__(daemon=True, name="agent-monkey-dialog-watchdog")
        self.desktop_name = desktop_name
        self.x2_pid = x2_pid
        self.output_directory = output_directory
        self.poll_seconds = poll_seconds
        self.on_dialog = on_dialog
        self.expected_window_captions = expected_window_captions
        self.expected_native_windows = expected_native_windows
        self.dismiss_startup_update_nags = dismiss_startup_update_nags
        self.stop_event = threading.Event()
        self.records: list[DialogRecord] = []
        self.dismissed_nags: list[dict[str, object]] = []
        self.last_nag_dismissed_monotonic: float = 0.0
        self.error = ""
        self._seen: set[tuple[int, int, str, str]] = set()
        self._last_signature: tuple[tuple[int, int, str, str], ...] = ()
        self._native_capture_times: dict[str, float] = {}

    def _is_expected_window(self, pid: int, window_class: str, caption: str) -> bool:
        return (
            pid == self.x2_pid
            and (
                (window_class.startswith("HwndWrapper[") and caption in self.expected_window_captions)
                or (window_class, caption) in self.expected_native_windows
            )
        )

    def run(self) -> None:
        try:
            win32 = _Win32()
            try:
                win32.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except (AttributeError, OSError):
                pass
            desktop = win32.open_desktop(self.desktop_name, 0, False, _GENERIC_ALL)
            if not desktop:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not win32.set_thread_desktop(desktop):
                    raise ctypes.WinError(ctypes.get_last_error())
                while not self.stop_event.wait(self.poll_seconds):
                    self._scan(win32)
            finally:
                win32.close_desktop(desktop)
        except BaseException as exc:  # diagnostics must survive watchdog faults
            self.error = f"{type(exc).__name__}: {exc}"

    def _scan(self, win32: _Win32) -> None:
        windows = _top_level_windows(win32)
        self._write_inventory(win32, windows)
        main_hwnd = _main_x2_window(win32, windows, self.x2_pid)
        for hwnd in windows:
            children = _children(win32, hwnd)
            buttons = [
                item[1]
                for item in children
                if "button" in item[0].casefold() and item[1].strip()
            ]
            window_class = _class_name(win32, hwnd)
            caption = _window_text(win32, hwnd)
            rect = _window_rect(win32, hwnd)
            owner_hwnd = int(win32.get_window(hwnd, _GW_OWNER) or 0)
            signature = (hwnd, _window_pid(win32, hwnd), window_class, caption)
            if self._is_expected_window(signature[1], window_class, caption):
                if ((window_class, caption) in self.expected_native_windows
                        and time.monotonic() - self._native_capture_times.get(window_class, 0) >= 1):
                    screenshot = self.output_directory / f"expected_{window_class}.bmp"
                    pending = screenshot.with_suffix(".pending.bmp")
                    _capture_bmp(win32, hwnd, pending)
                    if pending.is_file():
                        try:
                            pending.replace(screenshot)
                        except PermissionError:
                            # A coordinator may be reading the previous complete diagnostic.
                            # Keep it intact and retry a later refresh.
                            continue
                    self._native_capture_times[window_class] = time.monotonic()
                continue
            if signature in self._seen:
                continue
            if not _is_dialog_candidate(
                hwnd=hwnd,
                main_hwnd=main_hwnd,
                window_class=window_class,
                caption=caption,
                rect=rect,
                owner_hwnd=owner_hwnd,
                buttons=buttons,
            ):
                continue
            self._seen.add(signature)
            child_texts = [f"{kind}: {text}" for kind, text in children if text]
            if (
                self.dismiss_startup_update_nags
                and signature[1] == self.x2_pid
                and window_class == "TThemedConfirmDialog"
                and caption == "Update Available"
                and any("Update Now" in t for t in child_texts)
            ):
                win32.post_message(hwnd, _WM_CLOSE, 0, 0)
                self.last_nag_dismissed_monotonic = time.monotonic()
                self.dismissed_nags.append({"utc": _utc_now(), "hwnd": hwnd, "caption": caption, "child_texts": child_texts})
                continue
            screenshot = self.output_directory / f"dialog_{len(self.records):03d}.bmp"
            screenshot_detail = _capture_bmp(win32, hwnd, screenshot)
            record = DialogRecord(
                first_seen_utc=_utc_now(),
                hwnd=hwnd,
                process_id=signature[1],
                window_class=window_class,
                caption=caption,
                rect=rect,
                owner_hwnd=owner_hwnd,
                child_texts=child_texts,
                buttons=buttons,
                screenshot=screenshot_detail,
            )
            self.records.append(record)
            if self.on_dialog is not None:
                self.on_dialog(record)

    def _write_inventory(self, win32: _Win32, windows: list[int]) -> None:
        signature = tuple(
            sorted(
                (
                    hwnd,
                    _window_pid(win32, hwnd),
                    _class_name(win32, hwnd),
                    _window_text(win32, hwnd),
                )
                for hwnd in windows
            )
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature
        rows = [
            {
                "hwnd": hwnd,
                "process_id": _window_pid(win32, hwnd),
                "class": _class_name(win32, hwnd),
                "caption": _window_text(win32, hwnd),
                "rect": _window_rect(win32, hwnd),
            }
            for hwnd in windows
        ]
        self.output_directory.mkdir(parents=True, exist_ok=True)
        with (self.output_directory / "windows.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"utc": _utc_now(), "windows": rows}) + "\n")


def _top_level_windows(win32: _Win32) -> list[int]:
    found: list[int] = []

    def visit(hwnd: int, _: int) -> bool:
        if win32.is_visible(hwnd):
            found.append(int(hwnd))
        return True

    callback = _ENUM(visit)
    win32.enum_windows(callback, 0)
    return found


def _children(win32: _Win32, hwnd: int) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []

    def visit(child: int, _: int) -> bool:
        if len(found) < 400 and win32.is_visible(child):
            found.append((_class_name(win32, child), _window_text(win32, child)))
        return True

    callback = _ENUM(visit)
    win32.enum_children(hwnd, callback, 0)
    return found


def _main_x2_window(win32: _Win32, windows: list[int], x2_pid: int) -> int | None:
    candidates = [
        (_window_area(win32, hwnd), hwnd)
        for hwnd in windows
        if _window_pid(win32, hwnd) == x2_pid and _class_name(win32, hwnd) not in _DIALOG_CLASSES
    ]
    return max(candidates, default=(0, None))[1]


def _window_pid(win32: _Win32, hwnd: int) -> int:
    value = wintypes.DWORD()
    win32.get_pid(hwnd, ctypes.byref(value))
    return int(value.value)


def _class_name(win32: _Win32, hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    win32.get_class(hwnd, buffer, len(buffer))
    return buffer.value


def _window_text(win32: _Win32, hwnd: int) -> str:
    length = ctypes.c_size_t()
    if not win32.send_timeout(
        hwnd, _WM_GETTEXTLENGTH, 0, 0, _SMTO_ABORTIFHUNG, 500, ctypes.byref(length)
    ):
        return ""
    buffer = ctypes.create_unicode_buffer(min(int(length.value), 8192) + 1)
    result = ctypes.c_size_t()
    win32.send_timeout(
        hwnd,
        _WM_GETTEXT,
        len(buffer),
        ctypes.cast(buffer, ctypes.c_void_p).value or 0,
        _SMTO_ABORTIFHUNG,
        500,
        ctypes.byref(result),
    )
    return buffer.value


def _window_rect(win32: _Win32, hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not win32.get_rect(hwnd, ctypes.byref(rect)):
        return (0, 0, 0, 0)
    return (rect.left, rect.top, rect.right, rect.bottom)


def _window_area(win32: _Win32, hwnd: int) -> int:
    left, top, right, bottom = _window_rect(win32, hwnd)
    return max(0, right - left) * max(0, bottom - top)


def _is_dialog_candidate(
    *,
    hwnd: int,
    main_hwnd: int | None,
    window_class: str,
    caption: str,
    rect: tuple[int, int, int, int],
    owner_hwnd: int,
    buttons: list[str],
) -> bool:
    """Distinguish actionable dialogs from normal X2 frame helper windows.

    Every visible top-level window remains in ``windows.jsonl``. Only windows
    with dialog semantics stop the run: a known dialog class, a visible named
    button, or a meaningful non-main window with a caption. This excludes X2's
    startup splash, non-modal notification popups, zero-area input helpers,
    and captionless ``TSideShadowForm`` windows.
    """
    if hwnd == main_hwnd and window_class not in _DIALOG_CLASSES:
        return False
    if window_class in _DIALOG_CLASSES or buttons:
        return True
    if window_class in {"TStartUpWindow", "TThemedNotificationPopup"}:
        return False
    left, top, right, bottom = rect
    area = max(0, right - left) * max(0, bottom - top)
    return bool(caption.strip() and area >= 40 * 40)


def _capture_bmp(win32: _Win32, hwnd: int, target: Path) -> str:
    left, top, right, bottom = _window_rect(win32, hwnd)
    width, height = max(1, right - left), max(1, bottom - top)
    screen = win32.get_dc(0)
    if not screen:
        return "screenshot unavailable: GetDC failed"
    memory = win32.create_dc(screen)
    if not memory:
        win32.release_dc(0, screen)
        return "screenshot unavailable: CreateCompatibleDC failed"
    bitmap = win32.create_bitmap(screen, width, height)
    if not bitmap:
        win32.delete_dc(memory)
        win32.release_dc(0, screen)
        return "screenshot unavailable: CreateCompatibleBitmap failed"
    previous = win32.select_object(memory, bitmap)
    try:
        if not win32.print_window(hwnd, memory, 2):
            return "screenshot unavailable: PrintWindow failed"
        header = _BitmapInfoHeader()
        header.biSize = ctypes.sizeof(header)
        header.biWidth = width
        header.biHeight = -height
        header.biPlanes = 1
        header.biBitCount = 32
        image_size = width * height * 4
        pixels = ctypes.create_string_buffer(image_size)
        if not win32.get_bits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0):
            return "screenshot unavailable: GetDIBits failed"
        target.parent.mkdir(parents=True, exist_ok=True)
        file_header = struct.pack("<2sIHHI", b"BM", 54 + image_size, 0, 0, 54)
        info_header = struct.pack(
            "<IiiHHIIiiII", 40, width, -height, 1, 32, 0, image_size, 0, 0, 0, 0
        )
        target.write_bytes(file_header + info_header + pixels.raw)
        return str(target)
    except BaseException as exc:
        return f"screenshot unavailable: {type(exc).__name__}: {exc}"
    finally:
        win32.select_object(memory, previous)
        win32.delete_object(bitmap)
        win32.delete_dc(memory)
        win32.release_dc(0, screen)
