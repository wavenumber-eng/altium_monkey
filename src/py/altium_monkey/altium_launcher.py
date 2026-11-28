"""Windows launcher helper for opening files and scripts in Altium Designer."""

import logging
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_INSTALLATION_FOLDER = re.compile(r"^AD(\d+|Develop)$", re.IGNORECASE)


def _folder_version(match: re.Match[str]) -> tuple[int, ...]:
    """
    Version from an installation folder name, for an X2.EXE without one.

    ADnn gives (nn,); ADDevelop gives (), so it ranks below any known version.
    """
    number = match.group(1)
    return (int(number),) if number.isdigit() else ()


@dataclass(frozen=True)
class AltiumProcessInfo:
    """
    Minimal process record for a running Altium X2.exe instance.
    """

    pid: int
    executable: str


class AltiumLauncher:
    """
    Launches Altium Designer on Windows and opens files programmatically.
    """

    def __init__(
        self, altium_path: Path | None = None, preferred_version: int | None = None
    ) -> None:
        """
        Initialize Altium launcher.

        Args:
            altium_path: Path to X2.exe. If None, auto-detects from Program Files.
            preferred_version: Preferred Altium version (e.g., 24, 25), the number of
                an ADnn folder. If None, uses `ALTIUM_PREFERRED_VERSION` when set and
                otherwise the newest installation.
        """
        if platform.system() != "Windows":
            raise OSError("AltiumLauncher is supported on Windows only.")

        preferred_version = self._resolve_preferred_version(preferred_version)
        if altium_path is None:
            altium_path = self._find_altium_installation(preferred_version)

        if altium_path is None or not Path(altium_path).exists():
            raise FileNotFoundError(
                "Altium Designer (X2.exe) not found. Please install Altium Designer or specify path manually."
            )

        self.altium_path = Path(altium_path)
        log.info(f"Using Altium: {self.altium_path}")

    @staticmethod
    def _resolve_preferred_version(preferred_version: int | None) -> int | None:
        """
        Resolve the preferred Altium major version for auto-detection.
        """
        if preferred_version is not None:
            return preferred_version

        env_value = os.environ.get("ALTIUM_PREFERRED_VERSION", "").strip()
        if env_value:
            try:
                return int(env_value.removeprefix("AD").strip())
            except ValueError:
                log.warning("Ignoring invalid ALTIUM_PREFERRED_VERSION=%r", env_value)

        return None

    def _find_altium_installation(
        self, preferred_version: int | None = None
    ) -> Path | None:
        """
        Find Altium Designer installation by searching Program Files.

        Installations are the ``ADnn`` and ``ADDevelop`` folders that hold
        X2.EXE. Returns the ``AD<preferred_version>`` one when present, and
        otherwise the newest by X2.EXE file version.

        Args:
            preferred_version: Preferred Altium version (e.g., 24, 25), the number of
                an ADnn folder.

        Returns:
            Path to X2.exe or None if not found
        """
        if platform.system() != "Windows":
            return None

        search_paths = [
            Path(r"C:\Program Files\Altium"),
            Path(r"C:\Program Files (x86)\Altium"),
        ]
        found = self._installations(search_paths)
        if not found:
            log.warning("No Altium Designer installations found in Program Files")
            return None

        if preferred_version is not None:
            wanted = f"AD{preferred_version}".upper()
            for _, folder, path in found:
                if folder.upper() == wanted:
                    log.info(f"Using preferred Altium version: {folder}")
                    return path
            log.warning(f"Preferred Altium version AD{preferred_version} not found")
            log.info(f"Available versions: {', '.join(f for _, f, _ in found)}")

        version, folder, path = found[0]
        log.info(f"Using newest Altium: {folder} {'.'.join(map(str, version))}")
        return path

    def _installations(
        self, search_paths: list[Path]
    ) -> list[tuple[tuple[int, ...], str, Path]]:
        """
        Installations under ``search_paths``, newest first.
        """
        found: list[tuple[tuple[int, ...], str, Path]] = []
        for base_path in search_paths:
            if not base_path.exists():
                continue
            for item in base_path.iterdir():
                match = _INSTALLATION_FOLDER.match(item.name)
                exe_path = item / "X2.EXE"
                if match is None or not exe_path.is_file():
                    continue
                version = self._x2_file_version(exe_path) or _folder_version(match)
                found.append((version, item.name, exe_path))
                log.info(f"Found Altium Designer {item.name}: {exe_path}")
        found.sort(key=lambda entry: entry[0], reverse=True)
        return found

    @staticmethod
    def _x2_file_version(exe_path: Path) -> tuple[int, ...] | None:
        """
        X2.EXE's file version from its version resource, or None without one.
        """
        import ctypes
        from ctypes import wintypes

        version_dll = ctypes.WinDLL("version")
        size = version_dll.GetFileVersionInfoSizeW(str(exe_path), None)
        if not size:
            return None
        block = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(exe_path), 0, size, block):
            return None
        info = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version_dll.VerQueryValueW(
            block, "\\", ctypes.byref(info), ctypes.byref(length)
        ):
            return None
        # VS_FIXEDFILEINFO: dwSignature, dwStrucVersion, dwFileVersionMS,
        # dwFileVersionLS, ...
        words = ctypes.cast(info, ctypes.POINTER(wintypes.DWORD * 4)).contents
        high, low = int(words[2]), int(words[3])
        return (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF)

    def _open_file_impl(self, file_path: Path) -> bool:
        """
        Internal implementation for opening files in Altium Designer.

        Directly launches X2.EXE with the file path as an argument.
        This is more reliable than os.startfile() which depends on Windows
        file associations being properly configured.

        Args:
            file_path: Path to file to open

        Returns:
            True if launch succeeded
        """
        file_path = Path(file_path).resolve()

        if not file_path.exists():
            log.error(f"File not found: {file_path}")
            return False

        log.info(f"Opening file: {file_path}")

        try:
            # Launch X2.EXE directly with the file path
            # Use 'start' to run asynchronously (non-blocking)
            cmd = f'start "" "{self.altium_path}" "{file_path}"'
            result = os.system(cmd)
            if result != 0:
                log.error(f"Failed to launch Altium (exit code {result})")
                return False
            return True
        except OSError as e:
            log.error(f"Failed to open file: {e}")
            return False

    def run_script(
        self,
        script_project: str | Path,
        unit_name: str,
        procedure_name: str,
    ) -> int:
        """
        Launch Altium and run a script procedure on startup.

        Execute a startup script through Altium.

        Uses os.system() with cmd.exe to reliably handle the pipe character
        in Altium's -R argument syntax. Python subprocess has escaping issues
        with this complex argument format.

        Args:
            script_project: Path to .PrjScr script project file
            unit_name: Name of the script unit (e.g., "MyScriptUnit")
            procedure_name: Name of the procedure to run (e.g., "Run")

        Returns:
            Exit code from os.system() (0 = success)
        """
        script_project = Path(script_project).resolve()

        if not script_project.exists():
            raise FileNotFoundError(f"Script project not found: {script_project}")

        # Build the cmd.exe invocation that matches the working startup path.
        # The ^| escapes the pipe character in cmd.exe
        # The start "" runs it asynchronously (doesn't block)
        cmd = f'start "" "{self.altium_path}" -RScriptingSystem:RunScript(ProjectName="{script_project}"^|ProcName="{unit_name}>{procedure_name}")'

        log.info(
            f"Running script: {unit_name}>{procedure_name} from {script_project.name}"
        )
        log.info(f"Command: {cmd}")

        return os.system(cmd)

    @staticmethod
    def running_x2_processes() -> tuple[AltiumProcessInfo, ...]:
        """
        Return running Altium X2.exe processes on this machine.

        The returned executable path may be empty if Windows cannot expose it
        to the current process.
        """
        if os.name != "nt":
            return ()

        try:
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    (
                        "Get-CimInstance Win32_Process -Filter "
                        "'Name = \"X2.EXE\"' | ForEach-Object { "
                        '"{0}`t{1}" -f $_.ProcessId, $_.ExecutablePath }'
                    ),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return ()

        if result.returncode != 0:
            return ()

        processes: list[AltiumProcessInfo] = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            pid_text, _separator, executable = line.partition("\t")
            try:
                pid = int(pid_text.strip())
            except ValueError:
                continue
            processes.append(AltiumProcessInfo(pid=pid, executable=executable.strip()))
        return tuple(processes)

    def open(self, file_path: str | Path) -> bool:
        """
        Open a file in Altium Designer.

        Open a file or project in Altium.

        Directly launches X2.EXE with the file path as an argument.
        This is more reliable than os.startfile() which depends on Windows
        file associations being properly configured.
        Supports all Altium file types: SchDoc, SchLib, PcbDoc, PcbLib, PrjPcb.

        Args:
            file_path: Path to the file to open

        Returns:
            True if file was opened successfully
        """
        return self._open_file_impl(Path(file_path))

    def kill(self) -> bool:
        """
        Kill all running Altium Designer processes on this machine.

        Terminate running Altium processes.

        Uses Windows taskkill to forcefully terminate every X2.EXE process. It
        is not scoped to an instance launched by this object.

        Returns:
            True if Altium was killed or wasn't running
        """
        try:
            result = subprocess.run(
                ["taskkill", "/F", "/IM", "X2.EXE"], capture_output=True, text=True
            )
            if result.returncode == 0:
                log.info("Altium Designer processes killed")
                return True
            else:
                log.warning(f"Could not kill Altium: {result.stderr}")
                return False
        except Exception as e:
            log.error(f"Error killing Altium: {e}")
            return False
