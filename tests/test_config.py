"""Tests for config discovery, command quoting, and workspace scanning."""

from __future__ import annotations

import sys
from pathlib import Path

from pam_composites_mcp.config import (
    build_cmd_invocation,
    discover_installation,
    list_workspace_models,
)


def test_discover_installation_prefers_valid_highest_version(
    monkeypatch, fake_esi_tree: tuple[Path, Path]
) -> None:
    pam_root, ve_root = fake_esi_tree
    monkeypatch.delenv("PAM_COMPOSITES_HOME", raising=False)
    monkeypatch.delenv("VISUAL_ENVIRONMENT_HOME", raising=False)

    cfg = discover_installation(
        pam_roots=(str(pam_root),),
        ve_roots=(str(ve_root),),
    )
    assert cfg.pam_composites_version == "2022.0"
    assert cfg.ve_version == "18.0"
    assert cfg.rtm_solver_bat is not None and cfg.rtm_solver_bat.endswith("pamcmxdmp.bat")
    assert cfg.form_solver_bat is not None and cfg.form_solver_bat.endswith("pamform.bat")
    dist_bat = cfg.distortion_solver_bat
    assert dist_bat is not None and dist_bat.endswith("pamdistortion.bat")
    assert cfg.ve_batch_bat is not None and cfg.ve_batch_bat.endswith("VEBatch.bat")
    assert all(cfg.available_modules.values())


def test_discover_installation_env_override(monkeypatch, fake_esi_tree: tuple[Path, Path]) -> None:
    pam_root, ve_root = fake_esi_tree
    monkeypatch.setenv("PAM_COMPOSITES_HOME", str(pam_root / "2022.0"))
    monkeypatch.setenv("VISUAL_ENVIRONMENT_HOME", str(ve_root / "18.0"))

    cfg = discover_installation(pam_roots=(), ve_roots=())
    assert cfg.pam_composites_home == str(pam_root / "2022.0")
    assert cfg.visual_environment_home == str(ve_root / "18.0")
    assert any("PAM_COMPOSITES_HOME" in n for n in cfg.notes)


def test_build_cmd_invocation_quotes_spaces() -> None:
    bat = Path(r"C:\Program Files\ESI Group\PAM-COMPOSITES\2022.0\RTMSolver\bin\pamcmxdmp.bat")
    cmd = build_cmd_invocation(bat, ["-rtm", "-prefix", r"E:\my work\case 1.vdb", "-np", "4"])
    assert cmd.startswith('cmd.exe /d /s /c ""')
    assert r'"C:\Program Files\ESI Group\PAM-COMPOSITES\2022.0\RTMSolver\bin\pamcmxdmp.bat"' in cmd
    assert r'"E:\my work\case 1.vdb"' in cmd
    assert "-rtm" in cmd


def test_list_workspace_models_groups_cases_and_filters_cpu_logs(tmp_path: Path) -> None:
    # MPI rank logs should be counted separately rather than polluting case list
    for i in range(4):
        (tmp_path / f"CPU{i}.out").write_text("rank log", encoding="utf-8")

    # PAM-RTM case + companion logs
    (tmp_path / "curing.vdb").write_bytes(b"vdb")
    (tmp_path / "curingp.dat").write_text("FLOW 0\nTHERMAL 1\n", encoding="utf-8")
    (tmp_path / "curing_RESULT.erfh5").write_bytes(b"h5")
    (tmp_path / "curingd.out").write_text("d out", encoding="utf-8")
    (tmp_path / "curingp.out").write_text("p out", encoding="utf-8")

    # PAM-DISTORTION multi-stage case
    (tmp_path / "dist.pc").write_text("SOLVER CRASH\nSTAGE / 2\n", encoding="utf-8")
    (tmp_path / "dist-STAGE2_RESULT.erfh5").write_bytes(b"h5")
    (tmp_path / "dist-STAGE2_CATCSM.erfh5").write_bytes(b"h5")
    (tmp_path / "dist_status.txt").write_text("NORMAL    TERMINATION", encoding="utf-8")

    res = list_workspace_models(str(tmp_path), recursive=False)
    assert res["mpi_rank_log_count"] == 4
    assert res["case_count"] == 2
    by_name = {c["case_prefix"]: c for c in res["cases"]}
    assert by_name["curing"]["inferred_module"] == "PAM-RTM"
    assert len(by_name["curing"]["files"]) == 5
    assert by_name["dist"]["inferred_module"] == "PAM-DISTORTION"
    assert len(by_name["dist"]["files"]) == 4
    assert sys.platform == sys.platform
