"""Configuration, installation discovery, and workspace scanning for pam-composites-mcp."""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_PAM_COMPOSITES_ROOTS = (
    r"C:\Program Files\ESI Group\PAM-COMPOSITES",
    r"C:\Program Files\ESI_Software\PAM-COMPOSITES",
    r"C:\ESI\PAM-COMPOSITES",
    "/opt/esi/PAM-COMPOSITES",
    "/opt/esi/pam-composites",
)

DEFAULT_VE_ROOTS = (
    r"C:\Program Files\ESI Group\Visual-Environment",
    r"C:\Program Files\ESI_Software\Visual-Environment",
    r"C:\ESI\Visual-Environment",
    "/opt/esi/Visual-Environment",
    "/opt/esi/visual-environment",
)

SIMULATION_EXTENSIONS = {
    ".vdb",
    ".pc",
    ".ori",
    ".rtm",
    ".dat",
    ".erfh5",
    ".out",
    ".log",
    ".msg",
    ".mtr",
    ".py",
}

_CMD_SPECIAL_CHARS = set(' \t&|<>()^;,"')


class PamCompositesConfig(BaseModel):
    """Resolved installation paths and runtime directories."""

    pam_composites_home: str | None = None
    pam_composites_version: str | None = None
    visual_environment_home: str | None = None
    ve_version: str | None = None
    ipc_dir: str
    data_dir: str

    ve_gui_bat: str | None = None
    ve_batch_bat: str | None = None
    ve_python_exe: str | None = None

    vdb_datacast_cmd: str | None = None
    erf_converter_cmd: str | None = None
    erf2nastran_cmd: str | None = None
    rtm2dmp_bat: str | None = None

    rtm_solver_bat: str | None = None
    rtm_datacast_bat: str | None = None
    form_solver_bat: str | None = None
    form_dp_solver_bat: str | None = None
    distortion_solver_bat: str | None = None
    csm_cmd: str | None = None

    visual_rtm_bat: str | None = None
    visual_form_bat: str | None = None
    visual_distortion_bat: str | None = None

    os_platform: str = sys.platform
    available_modules: dict[str, bool] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


def _version_sort_key(name: str) -> tuple[int, tuple[int, ...], str]:
    """Return a semantic sort key favoring numeric versions like '2022.0' > '2022'."""
    match = re.match(r"^(\d+(?:\.\d+)*)", name.strip())
    if not match:
        return (0, (), name)
    parts = tuple(int(p) for p in match.group(1).split("."))
    return (1, parts, name)


def _first_existing(base: Path, candidates: tuple[str, ...]) -> Path | None:
    for rel in candidates:
        candidate = base / rel
        if candidate.is_file():
            return candidate
    return None


def _is_valid_pam_root(path: Path) -> bool:
    if not path.is_dir():
        return False
    markers = (
        "RTMSolver/bin/pamcmxdmp.bat",
        "RTMSolver/bin/pamcmxdmp.sh",
        "Solver/bin/pamform.bat",
        "Solver/bin/pamform.sh",
        "Solver/bin/pamdistortion.bat",
        "Solver/bin/pamcsm.cmd",
    )
    return _first_existing(path, markers) is not None


def _is_valid_ve_root(path: Path) -> bool:
    if not path.is_dir():
        return False
    markers = (
        "Windows-x64/VEBatch.bat",
        "Windows-x64/VisualEnvironment.bat",
        "Windows-x86/VEBatch.bat",
        "Linux-x64/VEBatch.sh",
        "VEBatch.sh",
    )
    return _first_existing(path, markers) is not None


def _scan_version_dirs(
    roots: tuple[str, ...],
    validator: Any,
    override_env: str,
    notes: list[str],
) -> Path | None:
    env_val = os.environ.get(override_env, "").strip()
    if env_val:
        candidate = Path(env_val)
        if validator(candidate):
            notes.append(f"Using {override_env}={candidate}")
            return candidate
        notes.append(
            f"Warning: {override_env}={candidate} does not contain expected binaries; "
            "falling back to auto-discovery."
        )

    found: list[Path] = []
    for root_str in roots:
        root = Path(root_str)
        if not root.exists():
            continue
        if validator(root):
            found.append(root)
            continue
        if root.is_dir():
            for child in root.iterdir():
                if child.is_dir() and validator(child):
                    found.append(child)

    if not found:
        return None
    found.sort(key=lambda p: _version_sort_key(p.name), reverse=True)
    return found[0]


def get_default_ipc_dir() -> Path:
    """Return default IPC directory for Visual-Environment live bridge."""
    env_dir = os.environ.get("PAM_MCP_IPC_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        base = Path(local_app) if local_app else Path.home() / "AppData" / "Local"
        return base / "pam-composites-mcp" / "ipc"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "pam-composites-mcp" / "ipc"


def get_default_data_dir() -> Path:
    """Return default directory for persisted solver job metadata."""
    env_dir = os.environ.get("PAM_MCP_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        base = Path(local_app) if local_app else Path.home() / "AppData" / "Local"
        return base / "pam-composites-mcp" / "data"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "pam-composites-mcp" / "data"


def discover_installation(
    pam_roots: tuple[str, ...] = DEFAULT_PAM_COMPOSITES_ROOTS,
    ve_roots: tuple[str, ...] = DEFAULT_VE_ROOTS,
) -> PamCompositesConfig:
    """Auto-discover local PAM-COMPOSITES and Visual-Environment installations."""
    notes: list[str] = []

    pam_home = _scan_version_dirs(
        pam_roots, _is_valid_pam_root, "PAM_COMPOSITES_HOME", notes
    )
    ve_home = _scan_version_dirs(
        ve_roots, _is_valid_ve_root, "VISUAL_ENVIRONMENT_HOME", notes
    )

    ve_gui_bat: Path | None = None
    ve_batch_bat: Path | None = None
    ve_python_exe: Path | None = None
    ve_version: str | None = None
    vdb_datacast_cmd: Path | None = None
    erf_converter_cmd: Path | None = None
    erf2nastran_cmd: Path | None = None

    if ve_home is not None:
        ve_plat = ve_home / "Windows-x64"
        if not ve_plat.is_dir():
            ve_plat = ve_home
        ve_gui_bat = _first_existing(
            ve_plat, ("VisualEnvironment.bat", "VisualEnvironment.sh")
        )
        ve_batch_bat = _first_existing(ve_plat, ("VEBatch.bat", "VEBatch.sh"))
        ve_python_exe = _first_existing(
            ve_plat,
            ("Python38/python.exe", "Python38/python", "python/bin/python3"),
        )
        vdb_datacast_cmd = _first_existing(
            ve_plat, ("Tools/VDBTools/datacast.cmd", "Tools/VDBTools/datacast")
        )
        erf_converter_cmd = _first_existing(
            ve_plat, ("Tools/VDBTools/ERFConverter.cmd",)
        )
        erf2nastran_cmd = _first_existing(
            ve_plat, ("Tools/VDBTools/ERF2Nastran.cmd",)
        )
        ver_file = ve_plat / "VisualEnvironment.version"
        if ver_file.is_file():
            ve_version = ver_file.read_text(encoding="utf-8", errors="ignore").strip()
        else:
            ve_version = ve_home.name

    rtm_solver_bat: Path | None = None
    rtm_datacast_bat: Path | None = None
    form_solver_bat: Path | None = None
    form_dp_solver_bat: Path | None = None
    distortion_solver_bat: Path | None = None
    csm_cmd: Path | None = None
    visual_rtm_bat: Path | None = None
    visual_form_bat: Path | None = None
    visual_distortion_bat: Path | None = None
    pam_version: str | None = None

    if pam_home is not None:
        pam_version = pam_home.name
        rtm_solver_bat = _first_existing(
            pam_home, ("RTMSolver/bin/pamcmxdmp.bat", "RTMSolver/bin/pamcmxdmp.sh")
        )
        rtm_datacast_bat = _first_existing(
            pam_home, ("RTMSolver/bin/datacast_cmx.bat",)
        )
        form_solver_bat = _first_existing(
            pam_home, ("Solver/bin/pamform.bat", "Solver/bin/pamform.sh")
        )
        form_dp_solver_bat = _first_existing(
            pam_home, ("Solver/bin/pamformdp.bat", "Solver/bin/pamformdp.sh")
        )
        distortion_solver_bat = _first_existing(
            pam_home, ("Solver/bin/pamdistortion.bat", "Solver/bin/pamdistortion.sh")
        )
        csm_cmd = _first_existing(pam_home, ("Solver/bin/pamcsm.cmd",))
        visual_rtm_bat = _first_existing(pam_home, ("RTMSolver/Visual/VisualRTM.bat",))
        visual_form_bat = _first_existing(pam_home, ("Solver/Visual/VisualForm.bat",))
        visual_distortion_bat = _first_existing(
            pam_home, ("Solver/Visual/VisualDistortion.bat",)
        )

    rtm2dmp_bat: Path | None = None
    if ve_home is not None:
        rtm2dmp_bat = _first_existing(
            ve_home / "Windows-x64" if (ve_home / "Windows-x64").is_dir() else ve_home,
            ("Tools/PamRtm/rtm2dmp.bat",),
        )

    available_modules = {
        "pam_rtm": rtm_solver_bat is not None,
        "pam_form": form_solver_bat is not None,
        "pam_distortion": distortion_solver_bat is not None,
        "ve_batch": ve_batch_bat is not None,
        "ve_gui": ve_gui_bat is not None,
    }

    return PamCompositesConfig(
        pam_composites_home=str(pam_home) if pam_home else None,
        pam_composites_version=pam_version,
        visual_environment_home=str(ve_home) if ve_home else None,
        ve_version=ve_version,
        ipc_dir=str(get_default_ipc_dir()),
        data_dir=str(get_default_data_dir()),
        ve_gui_bat=str(ve_gui_bat) if ve_gui_bat else None,
        ve_batch_bat=str(ve_batch_bat) if ve_batch_bat else None,
        ve_python_exe=str(ve_python_exe) if ve_python_exe else None,
        vdb_datacast_cmd=str(vdb_datacast_cmd) if vdb_datacast_cmd else None,
        erf_converter_cmd=str(erf_converter_cmd) if erf_converter_cmd else None,
        erf2nastran_cmd=str(erf2nastran_cmd) if erf2nastran_cmd else None,
        rtm2dmp_bat=str(rtm2dmp_bat) if rtm2dmp_bat else None,
        rtm_solver_bat=str(rtm_solver_bat) if rtm_solver_bat else None,
        rtm_datacast_bat=str(rtm_datacast_bat) if rtm_datacast_bat else None,
        form_solver_bat=str(form_solver_bat) if form_solver_bat else None,
        form_dp_solver_bat=str(form_dp_solver_bat) if form_dp_solver_bat else None,
        distortion_solver_bat=str(distortion_solver_bat) if distortion_solver_bat else None,
        csm_cmd=str(csm_cmd) if csm_cmd else None,
        visual_rtm_bat=str(visual_rtm_bat) if visual_rtm_bat else None,
        visual_form_bat=str(visual_form_bat) if visual_form_bat else None,
        visual_distortion_bat=str(visual_distortion_bat) if visual_distortion_bat else None,
        os_platform=sys.platform,
        available_modules=available_modules,
        notes=notes,
    )


def _quote_cmd_arg(arg: str) -> str:
    """Quote a single argument for Windows cmd.exe /d /s /c."""
    if not arg:
        return '""'
    if any(ch in _CMD_SPECIAL_CHARS for ch in arg):
        escaped = arg.replace('"', '\\"')
        return f'"{escaped}"'
    return arg


def build_cmd_invocation(executable_path: Path | str, args: list[str]) -> str:
    """Build a shell command string handling Windows paths with spaces safely.

    For Windows `.bat`/`.cmd` files, returns:
        cmd.exe /d /s /c ""C:\\Program Files\\...\\script.bat" arg1 "arg 2""
    which passes through CreateProcess without stripping quotes inside paths.
    """
    exe = Path(executable_path)
    if exe.suffix.lower() in {".bat", ".cmd"} or sys.platform == "win32":
        exe_quoted = f'"{exe}"'
        args_str = " ".join(_quote_cmd_arg(str(a)) for a in args)
        inner = f"{exe_quoted} {args_str}".strip()
        return f'cmd.exe /d /s /c "{inner}"'
    return shlex.join([str(exe), *(str(a) for a in args)])


def _extract_case_prefix(path: Path) -> str:
    """Normalize a simulation file name into its logical case prefix."""
    name = path.name
    lower = name.lower()
    for suffix in (
        "_result.erfh5",
        "_catcsm.erfh5",
        "_catgen.erfh5",
        ".erfh5",
        "_status.txt",
        ".vdb",
        ".pc",
        ".ori",
        ".rtm",
        ".out",
        ".log",
        ".msg",
        ".mtr",
        ".py",
    ):
        if lower.endswith(suffix):
            stem = name[: -len(suffix)]
            stem = re.sub(r"-STAGE\d+$", "", stem, flags=re.IGNORECASE)
            return stem
    if lower.endswith("p.dat") and len(name) > 5:
        return name[:-5]
    if lower.endswith(".dat"):
        return name[:-4]
    return path.stem


def _infer_case_module(files: list[Path]) -> str:
    exts = {f.suffix.lower() for f in files}
    names_lower = [f.name.lower() for f in files]
    if ".rtm" in exts or any(n.endswith("p.dat") for n in names_lower):
        return "PAM-RTM"
    if any("-stage" in n for n in names_lower):
        return "PAM-DISTORTION"
    if ".pc" in exts:
        for f in files:
            if f.suffix.lower() == ".pc":
                try:
                    head = f.read_text(encoding="utf-8", errors="ignore")[:4096].upper()
                except OSError:
                    head = ""
                if "DISTORTION" in head or "CURING" in head:
                    return "PAM-DISTORTION"
                if "SOLVER CRASH" in head or "EXPLICIT" in head or "FORM" in head:
                    return "PAM-FORM"
        return "PAM-COMPOSITES (.pc)"
    if ".vdb" in exts:
        return "Visual-Environment"
    if ".erfh5" in exts:
        return "ERF-HDF5 Result"
    return "Unknown"


def list_workspace_models(directory: str, recursive: bool = True) -> dict[str, Any]:
    """Scan a workspace directory and group simulation files by case prefix."""
    root = Path(directory).expanduser().resolve()
    if not root.exists():
        raise FileNotFoundError(f"Directory does not exist: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {root}")

    iterator = root.rglob("*") if recursive else root.glob("*")
    grouped: dict[str, list[Path]] = {}
    mpi_rank_logs: list[str] = []
    total_files = 0

    for item in iterator:
        if not item.is_file():
            continue
        ext = item.suffix.lower()
        name_lower = item.name.lower()
        if ext not in SIMULATION_EXTENSIONS and not name_lower.endswith("_status.txt"):
            continue
        total_files += 1
        if re.match(r"^cpu\d+\.out$", name_lower):
            mpi_rank_logs.append(str(item))
            continue
        prefix = _extract_case_prefix(item)
        key = f"{item.parent}::{prefix}"
        grouped.setdefault(key, []).append(item)

    # Merge PAM-RTM companion logs (`<prefix>d.out`, `<prefix>p.out`, `<prefix>pl.out`)
    # into `<prefix>` when `<prefix>` exists in the same directory.
    for key in list(grouped.keys()):
        parent_dir, prefix = key.split("::", 1)
        files = grouped[key]
        if len(files) == 1 and files[0].suffix.lower() == ".out":
            for rtm_suffix in ("pl", "p", "d"):
                if prefix.lower().endswith(rtm_suffix) and len(prefix) > len(rtm_suffix):
                    base_prefix = prefix[: -len(rtm_suffix)]
                    base_key = f"{parent_dir}::{base_prefix}"
                    if base_key in grouped:
                        grouped[base_key].extend(files)
                        del grouped[key]
                        break

    cases: list[dict[str, Any]] = []
    for key in sorted(grouped):
        files = sorted(grouped[key], key=lambda p: p.name.lower())
        parent_dir, prefix = key.split("::", 1)
        cases.append(
            {
                "case_prefix": prefix,
                "directory": parent_dir,
                "inferred_module": _infer_case_module(files),
                "files": [
                    {
                        "name": f.name,
                        "path": str(f),
                        "extension": f.suffix.lower(),
                        "size_bytes": f.stat().st_size,
                    }
                    for f in files
                ],
                "has_erfh5": any(f.suffix.lower() == ".erfh5" for f in files),
                "has_pc": any(f.suffix.lower() == ".pc" for f in files),
                "has_vdb": any(f.suffix.lower() == ".vdb" for f in files),
            }
        )

    return {
        "directory": str(root),
        "recursive": recursive,
        "total_matched_files": total_files,
        "mpi_rank_log_count": len(mpi_rank_logs),
        "case_count": len(cases),
        "cases": cases,
    }
