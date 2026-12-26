#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""Visual-Environment live session bridge plugin (strict Python 3.8 compatible).

Load this script once inside an open Visual-Environment 18.0 session via:
    File -> Run Session ... (or `-sessionrun ve_live_bridge.py`)

It registers a non-blocking main-thread Win32 timer (on Windows) or runs a polling
loop to handle JSON File-IPC commands from `pam-composites-mcp` safely on VE's GUI thread.
"""

from __future__ import annotations, print_function

import ctypes
import io
import json
import os
import sys
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple

# ESI Visual-Environment 18.0 (`vestr.py`) replaces builtins `str` -> function `ve_str`
# and `isinstance` -> `veisinstance`; bind the genuine Python `str` type safely here.
_PY_STR = type("")

_DEFAULT_POLL_MS = 200
_HEARTBEAT_INTERVAL_SEC = 2.0

for _prev_state in (
    getattr(sys, "_pam_composites_mcp_bridge_state", None),
    globals().get("_BRIDGE_STATE"),
):
    if isinstance(_prev_state, dict):
        _old_tid = _prev_state.get("timer_id")
        if _old_tid is not None and sys.platform == "win32":
            try:
                ctypes.windll.user32.KillTimer(0, int(_old_tid))
            except Exception:
                pass
        _prev_state["running"] = False
        _prev_state["timer_id"] = None
        _prev_state["timer_proc"] = None

_BRIDGE_STATE: Dict[str, Any] = {
    "running": False,
    "ipc_dir": None,
    "timer_id": None,
    "timer_proc": None,  # Strong reference to prevent ctypes callback GC
    "last_heartbeat": 0.0,
    "processed_count": 0,
}
setattr(sys, "_pam_composites_mcp_bridge_state", _BRIDGE_STATE)


def get_default_ipc_dir() -> str:
    """Resolve the shared IPC directory matching pam_composites_mcp.config."""
    env_dir = os.environ.get("PAM_MCP_IPC_DIR", "").strip()
    if env_dir:
        return env_dir
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return os.path.join(local_app, "pam-composites-mcp", "ipc")
        return os.path.join(os.path.expanduser("~"), "AppData", "Local", "pam-composites-mcp", "ipc")
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = xdg_data if xdg_data else os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "pam-composites-mcp", "ipc")


def _atomic_write_json(target_path: str, data: Dict[str, Any]) -> None:
    parent = os.path.dirname(target_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    tmp_path = target_path + ".tmp." + _PY_STR(os.getpid())
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, default=_PY_STR)
    os.replace(tmp_path, target_path)


def _load_ve_modules() -> Dict[str, Any]:
    """Import Visual-Environment runtime modules if running inside VE."""
    mods: Dict[str, Any] = {}
    for name in (
        "VE",
        "VCmd",
        "VCmdFramework",
        "VistaDb",
        "VExpMngr",
        "VHostManager",
        "Viewer",
        "VScn",
        "VMaterial",
        "VMeshMdlr",
        "VToolKit",
        "VgPoint3",
        "VgPoint2",
        "VgMatrix",
    ):
        try:
            mods[name] = __import__(name)
        except Exception:
            pass
    return mods


def _safe_json_value(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, _PY_STR)):
        return val
    if isinstance(val, (list, tuple)):
        return [_safe_json_value(v) for v in val]
    if isinstance(val, dict):
        return {_PY_STR(k): _safe_json_value(v) for k, v in val.items()}
    return _PY_STR(val)


def _get_ve_summary(mods: Dict[str, Any]) -> Dict[str, Any]:
    ve = mods.get("VE")
    vdb = mods.get("VistaDb")
    context = None
    model_path = None
    solver_id = None
    ve_active = bool(ve is not None and vdb is not None)

    if ve is not None:
        try:
            context = ve.GetActiveContext()
        except Exception:
            context = None

    if vdb is not None:
        try:
            model = vdb.GetCurrentModel()
            if model not in (None, "", 0):
                model_path = vdb.GetStringValue(model, "Name")
            solver_id = vdb.GetCurrentSolver()
        except Exception:
            pass

    return {
        "ve_active": ve_active,
        "context": context,
        "model_path": model_path,
        "solver_id": solver_id,
        "python_version": sys.version.split()[0],
        "pid": os.getpid(),
    }


def _handle_ping(mods: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    summary = _get_ve_summary(mods)
    summary["timestamp"] = time.time()
    summary["processed_count"] = _BRIDGE_STATE.get("processed_count", 0)
    return summary


def _handle_get_model_info(mods: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    summary = _get_ve_summary(mods)
    vdb = mods.get("VistaDb")
    parts: List[Dict[str, Any]] = []
    stages: List[str] = []

    if vdb is not None:
        try:
            model = vdb.GetCurrentModel()
            if model not in (None, "", 0):
                nb_parts, part_list = vdb.ModelGetObjectList(model, "FePartClass")
                for p in part_list[:500]:
                    try:
                        pid = vdb.GetId(p)
                    except Exception:
                        pid = None
                    try:
                        pname = vdb.GetStringValue(p, "Name")
                    except Exception:
                        pname = None
                    parts.append({"id": pid, "name": pname})

                nb_sub, sub_list = vdb.ModelGetObjectList(model, "OrganizeSubModClass")
                for s in sub_list[:100]:
                    try:
                        stages.append(_PY_STR(vdb.GetStringValue(s, "OrganizeSubModFileName")))
                    except Exception:
                        pass
                summary["part_count"] = nb_parts
                summary["stage_count"] = nb_sub
        except Exception as exc:
            summary["query_warning"] = _PY_STR(exc)

    summary["parts"] = parts
    summary["stages"] = stages
    return summary


def _handle_execute_python(
    mods: Dict[str, Any], payload: Dict[str, Any]
) -> Tuple[Dict[str, Any], str, str]:
    code = payload.get("code", "")
    if not isinstance(code, _PY_STR) or not code.strip():
        raise ValueError("Payload 'code' must be a non-empty Python string.")

    exec_globals: Dict[str, Any] = {"__builtins__": __builtins__}
    exec_globals.update(mods)

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout = stdout_buf
        sys.stderr = stderr_buf
        exec(compile(code, "<ve_live_bridge>", "exec"), exec_globals)
    finally:
        sys.stdout = old_out
        sys.stderr = old_err

    result_val = exec_globals.get("result", None)
    return (
        {"executed": True, "result": _safe_json_value(result_val)},
        stdout_buf.getvalue(),
        stderr_buf.getvalue(),
    )


def _handle_export_screenshot(mods: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    output_path = payload.get("output_path", "")
    if not output_path:
        raise ValueError("Payload 'output_path' is required.")
    out_abs = os.path.abspath(output_path)
    out_dir = os.path.dirname(out_abs)
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    white_bg = 1 if payload.get("white_background", True) else 0
    fit_view = bool(payload.get("fit_view", True))

    vcmd = mods.get("VCmd")
    vhm = mods.get("VHostManager")
    method_used = None
    warnings: List[str] = []

    if vcmd is not None and fit_view:
        try:
            cmd_vhm = vcmd.Activate(0, "VHostManagerPlugin.VhmInterface", "VhmCommand")
            vcmd.ExecuteCommand(cmd_vhm, "Fit")
            vcmd.Quit(cmd_vhm)
        except Exception as exc:
            warnings.append("Fit view warning: " + _PY_STR(exc))

    # Method 1: ViewerPlugIn command (verified in VisualViewer.py)
    if vcmd is not None and not os.path.isfile(out_abs):
        try:
            cmd_obj = vcmd.Activate(2, "ViewerPlugIn.ViewerPluginCommandInterface", "VisualViewer")
            vcmd.SetStringValue(cmd_obj, "file_path", out_abs)
            vcmd.SetIntValue(cmd_obj, "white_back_ground", white_bg)
            vcmd.SetIntValue(cmd_obj, "fit_model_option", 1 if fit_view else 0)
            vcmd.SetIntValue(cmd_obj, "nb_selected_frame", 1)
            vcmd.SetStringValue(cmd_obj, "selected_frame_index", "0")
            vcmd.ExecuteCommand(cmd_obj, "model_image_framebyframe")
            vcmd.Quit(cmd_obj)
            if os.path.isfile(out_abs):
                method_used = "ViewerPlugIn.model_image_framebyframe"
        except Exception as exc:
            warnings.append("ViewerPlugIn export failed: " + _PY_STR(exc))

    # Method 2: VHostManager ExportImage if available
    if vhm is not None and not os.path.isfile(out_abs):
        for attr in ("ExportImage", "SaveImage", "CaptureScreen"):
            fn = getattr(vhm, attr, None)
            if callable(fn):
                try:
                    fn(out_abs)
                    if os.path.isfile(out_abs):
                        method_used = "VHostManager." + attr
                        break
                except Exception as exc:
                    warnings.append("VHostManager." + attr + " failed: " + _PY_STR(exc))

    # Method 3: Pillow ImageGrab fallback on Windows
    if not os.path.isfile(out_abs):
        try:
            from PIL import ImageGrab  # type: ignore

            img = ImageGrab.grab()
            img.save(out_abs)
            if os.path.isfile(out_abs):
                method_used = "PIL.ImageGrab"
        except Exception as exc:
            warnings.append("PIL.ImageGrab failed: " + _PY_STR(exc))

    if not os.path.isfile(out_abs):
        raise RuntimeError(
            "Screenshot export failed for path '{}'. Attempts: {}".format(
                out_abs, "; ".join(warnings) if warnings else "no VE export interfaces available"
            )
        )

    width = None
    height = None
    try:
        from PIL import Image  # type: ignore

        with Image.open(out_abs) as im:
            width, height = im.size
    except Exception:
        pass

    return {
        "file_path": out_abs,
        "size_bytes": os.path.getsize(out_abs),
        "width": width,
        "height": height,
        "method": method_used,
        "warnings": warnings,
    }


def write_heartbeat(ipc_dir: str, mods: Optional[Dict[str, Any]] = None) -> None:
    """Write bridge heartbeat metadata atomically."""
    if mods is None:
        mods = _load_ve_modules()
    info = _get_ve_summary(mods)
    info["timestamp"] = time.time()
    info["running"] = bool(_BRIDGE_STATE.get("running", False))
    info["processed_count"] = _BRIDGE_STATE.get("processed_count", 0)
    _atomic_write_json(os.path.join(ipc_dir, "heartbeat.json"), info)
    _BRIDGE_STATE["last_heartbeat"] = time.time()


def process_pending_requests(
    ipc_dir: Optional[str] = None, mods: Optional[Dict[str, Any]] = None
) -> int:
    """Process all pending JSON request files in `ipc_dir/requests`."""
    resolved_dir = ipc_dir or _BRIDGE_STATE.get("ipc_dir") or get_default_ipc_dir()
    req_dir = os.path.join(resolved_dir, "requests")
    resp_dir = os.path.join(resolved_dir, "responses")
    os.makedirs(req_dir, exist_ok=True)
    os.makedirs(resp_dir, exist_ok=True)

    if mods is None:
        mods = _load_ve_modules()

    now = time.time()
    if now - float(_BRIDGE_STATE.get("last_heartbeat", 0.0)) >= _HEARTBEAT_INTERVAL_SEC:
        try:
            write_heartbeat(resolved_dir, mods=mods)
        except Exception:
            pass

    entries = sorted(
        f for f in os.listdir(req_dir) if f.endswith(".json") and not f.startswith(".")
    )
    processed = 0
    for fname in entries:
        req_path = os.path.join(req_dir, fname)
        req_id = fname[:-5]
        resp_path = os.path.join(resp_dir, fname)
        stdout_str = ""
        stderr_str = ""
        try:
            with open(req_path, "r", encoding="utf-8") as fh:
                req = json.load(fh)
            req_id = _PY_STR(req.get("id") or req_id)
            action = _PY_STR(req.get("action") or "")
            payload = req.get("payload") or {}

            if action == "ping":
                result_data = _handle_ping(mods, payload)
            elif action == "get_model_info":
                result_data = _handle_get_model_info(mods, payload)
            elif action == "execute_python":
                result_data, stdout_str, stderr_str = _handle_execute_python(mods, payload)
            elif action == "export_screenshot":
                result_data = _handle_export_screenshot(mods, payload)
            elif action == "stop":
                result_data = {"stopped": True}
                stop_bridge()
            else:
                raise ValueError("Unsupported VE bridge action: {}".format(action))

            resp_data = {
                "id": req_id,
                "ok": True,
                "result": _safe_json_value(result_data),
                "error": None,
                "traceback": None,
                "stdout": stdout_str,
                "stderr": stderr_str,
                "finished_at": time.time(),
            }
        except Exception as exc:
            resp_data = {
                "id": req_id,
                "ok": False,
                "result": None,
                "error": _PY_STR(exc),
                "traceback": traceback.format_exc(),
                "stdout": stdout_str,
                "stderr": stderr_str,
                "finished_at": time.time(),
            }

        try:
            _atomic_write_json(resp_path, resp_data)
        finally:
            try:
                os.remove(req_path)
            except OSError:
                pass
        processed += 1
        _BRIDGE_STATE["processed_count"] = int(_BRIDGE_STATE.get("processed_count", 0)) + 1

    return processed


def stop_bridge() -> None:
    """Stop any active Win32 timer or polling loop cleanly."""
    timer_id = _BRIDGE_STATE.get("timer_id")
    if timer_id is not None and sys.platform == "win32":
        try:
            ctypes.windll.user32.KillTimer(0, int(timer_id))
        except Exception:
            pass
    _BRIDGE_STATE["timer_id"] = None
    _BRIDGE_STATE["timer_proc"] = None
    _BRIDGE_STATE["running"] = False


def start_bridge(
    ipc_dir: Optional[str] = None,
    poll_ms: int = _DEFAULT_POLL_MS,
    blocking: bool = False,
) -> str:
    """Start the Visual-Environment live bridge.

    On Windows with `blocking=False`, uses `SetTimer` so VE's GUI remains responsive
    and all Python/SDK calls execute on VE's main UI thread.
    """
    resolved_dir = ipc_dir or get_default_ipc_dir()
    os.makedirs(os.path.join(resolved_dir, "requests"), exist_ok=True)
    os.makedirs(os.path.join(resolved_dir, "responses"), exist_ok=True)

    stop_bridge()
    _BRIDGE_STATE["ipc_dir"] = resolved_dir
    _BRIDGE_STATE["running"] = True
    _BRIDGE_STATE["last_heartbeat"] = 0.0
    mods = _load_ve_modules()
    write_heartbeat(resolved_dir, mods=mods)

    if sys.platform == "win32" and not blocking:
        import ctypes.wintypes as wintypes

        timer_proto = ctypes.WINFUNCTYPE(
            None, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, wintypes.DWORD
        )

        def _on_timer(_hwnd: Any, _msg: Any, _id_event: Any, _dw_time: Any) -> None:
            if not _BRIDGE_STATE.get("running"):
                return
            try:
                process_pending_requests(resolved_dir)
            except Exception:
                pass

        c_cb = timer_proto(_on_timer)
        timer_id = ctypes.windll.user32.SetTimer(0, 0, max(50, int(poll_ms)), c_cb)
        if not timer_id:
            raise OSError("Win32 SetTimer failed to register VE live bridge timer.")
        _BRIDGE_STATE["timer_proc"] = c_cb
        _BRIDGE_STATE["timer_id"] = int(timer_id)

        vhm = mods.get("VHostManager")
        if vhm is not None:
            try:
                vhm.WriteHistory(
                    "[pam-composites-mcp] Live bridge active (IPC: {}, timer_id={})".format(
                        resolved_dir, timer_id
                    )
                )
            except Exception:
                pass
        return resolved_dir

    if blocking:
        try:
            while _BRIDGE_STATE.get("running"):
                process_pending_requests(resolved_dir)
                time.sleep(max(0.05, float(poll_ms) / 1000.0))
        except KeyboardInterrupt:
            stop_bridge()
    return resolved_dir


if __name__ == "__main__":
    # When executed via Visual-Environment (`File -> Run Session` or `-sessionrun`),
    # register non-blocking Win32 timer on Windows; otherwise run blocking loop if requested.
    use_blocking = "--blocking" in getattr(sys, "argv", [])
    start_bridge(blocking=use_blocking)
