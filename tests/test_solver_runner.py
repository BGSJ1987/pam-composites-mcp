"""Tests for headless solver job submission, monitoring, and graceful stopping."""

from __future__ import annotations

import time
from pathlib import Path

from pam_composites_mcp.config import PamCompositesConfig
from pam_composites_mcp.solver_runner import SolverJobManager


def test_dry_run_commands_include_critical_flags(
    tmp_path: Path, fake_config: PamCompositesConfig
) -> None:
    mgr = SolverJobManager(fake_config)
    rtm_inp = tmp_path / "case.vdb"
    pc_inp = tmp_path / "form.pc"

    rtm_job = mgr.submit_pam_rtm_job(
        str(rtm_inp), np=8, omp_threads=2, skip_pre=True, dry_run=True
    )
    assert rtm_job["status"] == "dry_run"
    assert "-rtm" in rtm_job["args"]
    assert "-prefix" in rtm_job["args"]
    assert "-skippre" in rtm_job["args"]
    assert rtm_job["env_overrides"]["VISUALENV_INSTALLPATH"] == fake_config.visual_environment_home

    form_job = mgr.submit_pam_form_job(
        str(pc_inp), np=4, nt=2, precision="dp", stage="1:2", dry_run=True
    )
    assert form_job["executable"].endswith("pamformdp.bat")
    assert form_job["args"][-1] == str(pc_inp.resolve())
    assert "-s" in form_job["args"]

    dist_job = mgr.submit_pam_distortion_job(str(pc_inp), np=6, dry_run=True)
    assert dist_job["executable"].endswith("pamdistortion.bat")
    assert dist_job["args"][-1] == str(pc_inp.resolve())


def test_real_subprocess_job_lifecycle_and_status_file(
    tmp_path: Path, fake_config: PamCompositesConfig
) -> None:
    # Replace pamform.bat with a real cross-platform echo script that finishes cleanly
    form_bat = Path(fake_config.form_solver_bat)
    form_bat.write_text(
        "@echo off\necho CYCLE 10\necho NORMAL    TERMINATION\nexit /b 0\n",
        encoding="utf-8",
    )
    if not str(form_bat).endswith(".bat"):
        form_bat.chmod(0o755)

    pc = tmp_path / "demo.pc"
    pc.write_text("ENDDATA\n", encoding="utf-8")
    (tmp_path / "demo_status.txt").write_text(
        "STAGE 1 ; NORMAL    TERMINATION ; 01/01/2026 AT 12:00:00\n", encoding="utf-8"
    )
    (tmp_path / "demo_RESULT.erfh5").write_bytes(b"h5")

    mgr = SolverJobManager(fake_config)
    # Only execute live cmd.exe test on Windows; POSIX mocks would need .sh
    import sys

    if sys.platform != "win32":
        form_sh = tmp_path / "pamform.sh"
        form_sh.write_text(
            "#!/bin/sh\necho 'CYCLE 10'\necho 'NORMAL    TERMINATION'\n",
            encoding="utf-8",
        )
        form_sh.chmod(0o755)
        fake_config.form_solver_bat = str(form_sh)

    job = mgr.submit_pam_form_job(str(pc), np=2, dry_run=False)
    job_id = job["job_id"]

    deadline = time.monotonic() + 5.0
    status = mgr.get_job_status(job_id)
    while status["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        status = mgr.get_job_status(job_id)

    assert status["status"] == "completed"
    assert status["exit_code"] == 0
    assert status["diagnostics"]["error_count"] == 0
    assert len(status["status_file_lines"]) == 1
    assert any(p.endswith("demo_RESULT.erfh5") for p in status["detected_erfh5_outputs"])

    listed = mgr.list_jobs()
    assert listed["count"] == 1
    assert listed["jobs"][0]["job_id"] == job_id


def test_graceful_stop_writes_signal_file_for_pam_csm(
    tmp_path: Path, fake_config: PamCompositesConfig
) -> None:
    mgr = SolverJobManager(fake_config)
    # Register a fake running pam_distortion job directly in registry
    pc = tmp_path / "long_run.pc"
    pc.write_text("ENDDATA\n", encoding="utf-8")
    import os

    fake_record = {
        "job_id": "pam_distortion-test-1",
        "module": "pam_distortion",
        "executable": fake_config.distortion_solver_bat,
        "args": [],
        "command": "mock",
        "input_file": str(pc),
        "working_dir": str(tmp_path),
        "log_file": str(tmp_path / "pam_distortion-test-1.mcp.log"),
        "pid": os.getpid(),  # alive process so _refresh_job_state sees it running
        "status": "running",
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": None,
        "exit_code": None,
    }
    mgr._save_registry({fake_record["job_id"]: fake_record})

    res = mgr.stop_job("pam_distortion-test-1", force=False)
    assert res["status"] == "stopping"
    assert res["action"] == "graceful_signal_file"
    sig_path = tmp_path / "signal"
    assert sig_path.is_file()
    assert sig_path.read_text(encoding="utf-8").strip() == "STOP"
