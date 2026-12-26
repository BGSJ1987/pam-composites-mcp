"""Tests for Visual-Environment batch runner, macro generator, and live IPC bridge."""

from __future__ import annotations

import ast
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pam_composites_mcp.config import PamCompositesConfig
from pam_composites_mcp.ve_bridge import (
    VeLiveBridgeClient,
    get_ve_bridge_script_content,
    ve_generate_parameter_script,
    ve_run_batch_script,
)
from pam_composites_mcp.ve_plugin import ve_live_bridge


def test_ve_live_bridge_python38_ast_compatible() -> None:
    src = get_ve_bridge_script_content()
    tree = ast.parse(src, feature_version=(3, 8))
    assert tree is not None


def test_ve_run_batch_script_dry_run_puts_activeconfig_first(
    tmp_path: Path, fake_config: PamCompositesConfig
) -> None:
    res = ve_run_batch_script(
        config=fake_config,
        script_code="import VE\nprint(VE.GetActiveContext())\n",
        input_file=str(tmp_path / "model.vdb"),
        active_app="VisualDistortion",
        working_dir=str(tmp_path),
        dry_run=True,
    )
    assert res["status"] == "dry_run"
    assert res["args"][0] == "-activeconfig"
    assert res["args"][1] == "Trade:CompositesandPlastics"
    assert "-activeapp" in res["args"]
    assert "VisualDistortion" in res["args"]
    assert Path(res["script_path"]).is_file()


def test_ve_generate_parameter_script_valid_python() -> None:
    rtm_script = ve_generate_parameter_script(
        operation="rtm_bc_update",
        model_vdb_path=r"C:\models\plate.vdb",
        parameters={
            "bc_type": "Injection",
            "bc_name": "Inlet_1",
            "param_name": "Pressure",
            "param_value": 250000.0,
            "unit": "Pa",
        },
        output_solver_input=r"C:\models\platep.dat",
    )
    assert rtm_script["syntax_valid"] is True
    assert "VRTMUtilities.VRTMInterface" in rtm_script["script"]
    assert "VCastUtilities.VCastInterface" in rtm_script["script"]

    mat_script = ve_generate_parameter_script(
        operation="material_update",
        model_vdb_path=r"C:\models\plate.vdb",
        parameters={
            "db": "Model",
            "material_class": "Resin",
            "material_name": "RTM6",
            "category": "Thermal",
            "property_id": "Conductivity",
            "property_value": "0.18",
        },
    )
    assert mat_script["syntax_valid"] is True
    assert "VMaterial.VMaterialInterface" in mat_script["script"]


def test_ve_live_bridge_ipc_roundtrip_with_mock_ve_modules(tmp_path: Path) -> None:
    ipc_dir = tmp_path / "ipc"
    client = VeLiveBridgeClient(ipc_dir)

    mock_ve = SimpleNamespace(GetActiveContext=lambda: "Visual-RTM")
    mock_vdb = SimpleNamespace(
        GetCurrentModel=lambda: "M  @0",
        GetStringValue=lambda obj, key: (
            "C:/models/test.vdb"
            if obj == "M  @0"
            else (obj if key == "OrganizeSubModFileName" else f"Part_{obj}")
        ),
        GetCurrentSolver=lambda: 15,
        ModelGetObjectList=lambda model, cls: (
            (2, ["P1", "P2"]) if cls == "FePartClass" else (1, ["Stage_1"])
        ),
        GetId=lambda obj: 10 if obj == "P1" else 20,
    )
    mock_mods = {"VE": mock_ve, "VistaDb": mock_vdb}

    stop_flag = threading.Event()

    def _worker() -> None:
        while not stop_flag.is_set():
            ve_live_bridge.process_pending_requests(str(ipc_dir), mods=mock_mods)
            time.sleep(0.02)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    try:
        ping = client.ping(timeout_sec=3.0)
        assert ping["ok"] is True
        assert ping["result"]["context"] == "Visual-RTM"
        assert ping["result"]["model_path"] == "C:/models/test.vdb"

        info = client.get_model_info(timeout_sec=3.0)
        assert info["ok"] is True
        assert info["result"]["part_count"] == 2
        assert info["result"]["stages"] == ["Stage_1"]

        exec_res = client.execute_python(
            "print('hello VE')\n"
            "result = {'ctx': VE.GetActiveContext(), 'solver': VistaDb.GetCurrentSolver()}\n",
            timeout_sec=3.0,
        )
        assert exec_res["ok"] is True
        assert "hello VE" in exec_res["stdout"]
        assert exec_res["result"]["result"] == {"ctx": "Visual-RTM", "solver": 15}
    finally:
        stop_flag.set()
        t.join(timeout=2.0)


def test_ve_live_bridge_handles_esi_vestr_monkeypatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_ve_str(s: object) -> str:
        return f"ve:{s}"

    def fake_veisinstance(obj: object, classinfo: Any) -> bool:
        if classinfo == fake_ve_str:
            return isinstance(obj, bytes)
        return isinstance(obj, classinfo)

    monkeypatch.setattr(ve_live_bridge, "str", fake_ve_str, raising=False)
    monkeypatch.setattr(ve_live_bridge, "isinstance", fake_veisinstance, raising=False)

    ipc_dir = tmp_path / "ipc_vestr"
    client = VeLiveBridgeClient(ipc_dir)
    mock_mods = {
        "VE": SimpleNamespace(GetActiveContext=lambda: "Visual-RTM"),
        "VistaDb": SimpleNamespace(
            GetCurrentModel=lambda: "M  @0",
            GetStringValue=lambda obj, key: (
                "C:/models/test.vdb" if obj == "M  @0" else "Stage_1"
            ),
            GetCurrentSolver=lambda: 15,
            ModelGetObjectList=lambda model, cls: (
                (1, ["P1"]) if cls == "FePartClass" else (1, ["Stage_1"])
            ),
            GetId=lambda obj: 10,
        ),
    }

    stop_flag = threading.Event()

    def _worker() -> None:
        while not stop_flag.is_set():
            ve_live_bridge.process_pending_requests(str(ipc_dir), mods=mock_mods)
            time.sleep(0.02)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    try:
        ping = client.ping(timeout_sec=3.0)
        assert ping["ok"] is True
        assert ping["result"]["context"] == "Visual-RTM"

        info = client.get_model_info(timeout_sec=3.0)
        assert info["ok"] is True
        assert info["result"]["part_count"] == 1
        assert info["result"]["stages"] == ["Stage_1"]

        exec_res = client.execute_python("result = {'msg': 'ok'}\n", timeout_sec=3.0)
        assert exec_res["ok"] is True
        assert exec_res["result"]["result"] == {"msg": "ok"}
    finally:
        stop_flag.set()
        t.join(timeout=2.0)
