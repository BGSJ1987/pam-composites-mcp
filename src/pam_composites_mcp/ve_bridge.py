"""Visual-Environment headless batch execution, live IPC client, and script generator."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pam_composites_mcp.config import PamCompositesConfig, build_cmd_invocation


def get_ve_bridge_script_path() -> Path:
    """Return the path to the bundled Python 3.8 VE live bridge script."""
    return Path(__file__).resolve().parent / "ve_plugin" / "ve_live_bridge.py"


def get_ve_bridge_script_content() -> str:
    """Return the full source of `ve_live_bridge.py`."""
    return get_ve_bridge_script_path().read_text(encoding="utf-8")


def ve_run_batch_script(
    config: PamCompositesConfig,
    script_code: str | None = None,
    script_path: str | None = None,
    input_file: str | None = None,
    active_app: str = "VisualRTM",
    active_config: str = "Trade:CompositesandPlastics",
    working_dir: str | None = None,
    timeout_sec: int = 300,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run a Python script headlessly inside Visual-Environment via `VEBatch.bat`."""
    ve_batch = config.ve_batch_bat
    if not ve_batch:
        raise FileNotFoundError(
            "VEBatch launcher (VEBatch.bat) was not detected. "
            "Set VISUAL_ENVIRONMENT_HOME if installed in a non-standard directory."
        )

    if not script_code and not script_path:
        raise ValueError("Either 'script_code' or 'script_path' must be provided.")

    if working_dir:
        wdir = Path(working_dir).expanduser().resolve()
    elif input_file:
        wdir = Path(input_file).expanduser().resolve().parent
    elif script_path:
        wdir = Path(script_path).expanduser().resolve().parent
    else:
        wdir = Path(config.data_dir) / "ve_batch"

    wdir.mkdir(parents=True, exist_ok=True)
    run_id = f"vebatch-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    log_file = wdir / f"{run_id}.console.log"
    result_json_path = wdir / f"{run_id}.result.json"

    if script_path:
        resolved_script = Path(script_path).expanduser().resolve()
        if not dry_run and not resolved_script.is_file():
            raise FileNotFoundError(f"VE script file not found: {resolved_script}")
    else:
        assert script_code is not None
        ast.parse(script_code)
        resolved_script = wdir / f"{run_id}.py"
        preamble_lines = [
            "# Auto-generated VEBatch wrapper",
            "import os",
            "import VExpMngr",
            f'os.environ["PAM_MCP_RESULT_JSON"] = r"{result_json_path}"',
        ]
        if input_file and "LoadFile" not in script_code:
            inp_abs = Path(input_file).expanduser().resolve()
            preamble_lines.append(f'VExpMngr.LoadFile(r"{inp_abs}", 0)')
        full_code = "\n".join(preamble_lines) + "\n\n" + script_code + "\n"
        resolved_script.write_text(full_code, encoding="utf-8")

    # CRITICAL: `-activeconfig` MUST be the first argument to VEBatch.bat
    args = [
        "-activeconfig",
        active_config,
        "-activeapp",
        active_app,
        "-sessionrun",
        str(resolved_script),
        "-consolelog",
        str(log_file),
        "-exit",
    ]
    cmd_str = build_cmd_invocation(ve_batch, args)

    if dry_run:
        return {
            "status": "dry_run",
            "command": cmd_str,
            "executable": ve_batch,
            "args": args,
            "script_path": str(resolved_script),
            "working_dir": str(wdir),
            "console_log": str(log_file),
        }

    env = os.environ.copy()
    env["HDF5_USE_FILE_LOCKING"] = "FALSE"
    env["PAM_MCP_RESULT_JSON"] = str(result_json_path)

    timed_out = False
    exit_code: int | None = None
    stdout_text = ""
    stderr_text = ""
    try:
        proc = subprocess.run(
            cmd_str,
            shell=(sys.platform != "win32"),
            cwd=str(wdir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=max(5, int(timeout_sec)),
            check=False,
        )
        exit_code = proc.returncode
        stdout_text = proc.stdout or ""
        stderr_text = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout_text = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr_text = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )

    log_tail: list[str] = []
    if log_file.is_file():
        log_tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]

    result_json: Any = None
    if result_json_path.is_file():
        try:
            result_json = json.loads(result_json_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    return {
        "status": "timed_out" if timed_out else ("completed" if exit_code == 0 else "failed"),
        "command": cmd_str,
        "script_path": str(resolved_script),
        "working_dir": str(wdir),
        "console_log": str(log_file),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "log_tail": log_tail,
        "stdout_tail": stdout_text.splitlines()[-30:],
        "stderr_tail": stderr_text.splitlines()[-30:],
        "result_json": result_json,
    }


class VeLiveBridgeClient:
    """Atomic File-IPC client communicating with `ve_live_bridge.py` inside VE."""

    def __init__(self, ipc_dir: str | Path) -> None:
        self.ipc_dir = Path(ipc_dir)
        self.requests_dir = self.ipc_dir / "requests"
        self.responses_dir = self.ipc_dir / "responses"
        self.heartbeat_path = self.ipc_dir / "heartbeat.json"

    def get_heartbeat(self) -> dict[str, Any] | None:
        if not self.heartbeat_path.is_file():
            return None
        try:
            data = json.loads(self.heartbeat_path.read_text(encoding="utf-8"))
            ts = float(data.get("timestamp", 0.0))
            data["age_seconds"] = round(max(0.0, time.time() - ts), 3)
            return data
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def send_request(
        self, action: str, payload: dict[str, Any] | None = None, timeout_sec: float = 15.0
    ) -> dict[str, Any]:
        self.requests_dir.mkdir(parents=True, exist_ok=True)
        self.responses_dir.mkdir(parents=True, exist_ok=True)

        req_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        req_file = self.requests_dir / f"{req_id}.json"
        tmp_file = self.requests_dir / f".{req_id}.tmp"
        resp_file = self.responses_dir / f"{req_id}.json"

        envelope = {
            "id": req_id,
            "action": action,
            "payload": payload or {},
            "created_at": time.time(),
        }
        tmp_file.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        os.replace(tmp_file, req_file)

        deadline = time.monotonic() + float(timeout_sec)
        while time.monotonic() < deadline:
            if resp_file.is_file():
                try:
                    raw = resp_file.read_text(encoding="utf-8")
                    data = json.loads(raw)
                except (OSError, json.JSONDecodeError):
                    time.sleep(0.05)
                    continue
                finally:
                    try:
                        resp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                return data
            time.sleep(0.05)

        try:
            req_file.unlink(missing_ok=True)
        except OSError:
            pass
        hb = self.get_heartbeat()
        bridge_script = get_ve_bridge_script_path()
        if hb is None:
            raise TimeoutError(
                f"Visual-Environment live bridge did not respond within {timeout_sec}s "
                f"(no heartbeat in '{self.ipc_dir}'). Open Visual-Environment and run session "
                f"script: '{bridge_script}'."
            )
        raise TimeoutError(
            f"Visual-Environment live bridge timed out after {timeout_sec}s for action '{action}' "
            f"(last heartbeat age: {hb.get('age_seconds')}s)."
        )

    def ping(self, timeout_sec: float = 5.0) -> dict[str, Any]:
        return self.send_request("ping", {}, timeout_sec=timeout_sec)

    def get_model_info(self, timeout_sec: float = 10.0) -> dict[str, Any]:
        return self.send_request("get_model_info", {}, timeout_sec=timeout_sec)

    def execute_python(self, code: str, timeout_sec: float = 30.0) -> dict[str, Any]:
        ast.parse(code)
        return self.send_request("execute_python", {"code": code}, timeout_sec=timeout_sec)

    def export_screenshot(
        self,
        output_path: str,
        white_background: bool = True,
        fit_view: bool = True,
        timeout_sec: float = 20.0,
    ) -> dict[str, Any]:
        abs_out = str(Path(output_path).expanduser().resolve())
        return self.send_request(
            "export_screenshot",
            {
                "output_path": abs_out,
                "white_background": white_background,
                "fit_view": fit_view,
            },
            timeout_sec=timeout_sec,
        )


def ve_generate_parameter_script(
    operation: str,
    model_vdb_path: str,
    parameters: dict[str, Any],
    output_vdb_path: str | None = None,
    output_solver_input: str | None = None,
) -> dict[str, Any]:
    """Generate a Python 3.8 Visual-Environment macro script for Composites automation.

    Uses verified Visual-Environment `VCmd` interfaces from ESI's VisualProcessExec modules.
    Supported operations:
      - `rtm_bc_update`: update RTM boundary condition via `VRTMUtilities.VRTMInterface`
      - `material_update`: update material scalar property via `VMaterial.VMaterialInterface`
      - `export_rtm_run_params`: export VDB & `*p.dat` via `VCastUtilities.VCastInterface`
      - `load_and_export_vdb`: load VDB and export/save to target path
    """
    op = operation.strip().lower()
    src_vdb = str(Path(model_vdb_path))
    dest_vdb = str(Path(output_vdb_path)) if output_vdb_path else src_vdb

    lines = [
        "#!/usr/bin/env python",
        "# -*- coding: UTF-8 -*-",
        '"""Auto-generated Visual-Environment 18.0 Composites Python 3.8 script."""',
        "",
        "import os",
        "import VE",
        "import VCmd",
        "import VExpMngr",
        "import VistaDb",
        "",
        'VCmd.Activate(0, r"VHostManagerPlugin.VhmInterface", r"VhmCommand")',
        'VCmd.Activate(0, r"VSessionManager.Command", r"SessionCommand")',
    ]

    if op in {"rtm_bc_update", "export_rtm_run_params"}:
        lines.append('VE.ChangeContext(r"Visual-RTM")')

    lines.append(f'VExpMngr.LoadFile(r"{src_vdb}", 0)')
    lines.append("VE.SetCurrentPage(1)")

    if op == "rtm_bc_update":
        bc_type = str(parameters["bc_type"])
        bc_name = str(parameters["bc_name"])
        param_name = str(parameters["param_name"])
        param_value = float(parameters["param_value"])
        unit = str(parameters.get("unit", ""))

        lines.extend(
            [
                "",
                'bcdb = VCmd.Activate(0, r"VRTMUtilities.VRTMInterface", r"BoundaryConditions")',
                'VCmd.SetStringValue(bcdb, r"ActiveBcParam", r"bcTypes")',
                f'VCmd.SetStringValue(bcdb, r"ActiveBcType", r"{bc_type}")',
                f'VCmd.SetStringValue(bcdb, r"ActiveBcName", r"{bc_name}")',
                'VCmd.SetStringValue(bcdb, r"Mode", "2")',
                'VCmd.ExecuteCommand(bcdb, r"RefreshList")',
                f'VCmd.SetStringValue(bcdb, r"ActiveBcParam", r"{param_name}")',
                f'VCmd.SetStringValue(bcdb, r"ActiveProperty", r"{param_name}")',
            ]
        )
        if unit:
            lines.extend(
                [
                    f'VCmd.SetStringValue(bcdb, r"PropertyValueUnit", r"{unit}")',
                    'VCmd.ExecuteCommand(bcdb, r"UpdateParamForUnit")',
                ]
            )
        lines.extend(
            [
                f'VCmd.SetDoubleValue(bcdb, r"ParamDoubleValue", {param_value})',
                'VCmd.ExecuteCommand(bcdb, r"RefreshView")',
                "VCmd.Accept(bcdb)",
                "VCmd.Quit(bcdb)",
            ]
        )
    elif op == "material_update":
        mat_db = str(parameters.get("db", "Model"))
        mat_class = str(parameters["material_class"])
        mat_name = str(parameters["material_name"])
        category = str(parameters["category"])
        prop_id = str(parameters["property_id"])
        prop_val = str(parameters["property_value"])

        lines.extend(
            [
                "",
                'mat_cmd = VCmd.Activate(0, r"VMaterial.VMaterialInterface", '
                'r"GenericMaterialEditor")',
            ]
        )
        if mat_db != "Model":
            lines.extend(
                [
                    f'VCmd.SetStringValue(mat_cmd, r"SelectDb", r"{mat_db}")',
                    f'VCmd.SetStringValue(mat_cmd, r"ActiveFolderClassID", r"{mat_class}")',
                    f'VCmd.SetStringValue(mat_cmd, r"ActiveMaterial", r"{mat_name}")',
                    'VCmd.ExecuteCommand(mat_cmd, r"MoveMaterialToModelDB")',
                    "VCmd.Accept(mat_cmd)",
                    "VCmd.Quit(mat_cmd)",
                    'mat_cmd = VCmd.Activate(0, r"VMaterial.VMaterialInterface", '
                    'r"GenericMaterialEditor")',
                ]
            )
        lines.extend(
            [
                'VCmd.SetStringValue(mat_cmd, r"SelectDb", r"Model")',
                f'VCmd.SetStringValue(mat_cmd, r"ActiveFolderClassID", r"{mat_class}")',
                f'VCmd.SetStringValue(mat_cmd, r"ActiveMaterial", r"{mat_name}")',
                f'VCmd.SetStringValue(mat_cmd, r"ActiveCategoryTab", r"{category}")',
                f'VCmd.SetStringValue(mat_cmd, r"ActiveProperty", r"{prop_id}")',
                f'VCmd.SetStringValue(mat_cmd, r"PropertySValue", r"{prop_val}")',
                "VCmd.Accept(mat_cmd)",
                "VCmd.Quit(mat_cmd)",
            ]
        )
    elif op in {"export_rtm_run_params", "load_and_export_vdb"}:
        pass
    else:
        raise ValueError(
            f"Unsupported operation '{operation}'. Supported: "
            "rtm_bc_update, material_update, export_rtm_run_params, load_and_export_vdb."
        )

    lines.extend(["", f'VExpMngr.ExportFile(r"{dest_vdb}", 0)'])

    if op == "export_rtm_run_params" or output_solver_input:
        run_param_path = output_solver_input or str(
            Path(dest_vdb).with_name(Path(dest_vdb).stem + "p.dat")
        )
        lines.extend(
            [
                'rp = VCmd.Activate(0, r"VCastUtilities.VCastInterface", r"RunParameter")',
                f'VCmd.SetStringValue(rp, r"File Path", r"{run_param_path}")',
                "VCmd.Accept(rp)",
                "VCmd.Quit(rp)",
            ]
        )

    script = "\n".join(lines) + "\n"
    ast.parse(script)
    return {
        "operation": op,
        "python_version_target": "3.8+",
        "syntax_valid": True,
        "script": script,
    }
