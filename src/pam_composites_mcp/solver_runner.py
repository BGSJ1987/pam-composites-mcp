"""Headless solver job submission, monitoring, log diagnostics, and lifecycle management."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pam_composites_mcp.config import PamCompositesConfig, build_cmd_invocation

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_pid_running(pid: int | None) -> bool:
    """Check whether a process ID is currently alive without invoking external shells."""
    if pid is None or pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return False
            return exit_code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        proc_stat = Path(f"/proc/{pid}/stat")
        if proc_stat.is_file():
            try:
                content = proc_stat.read_text(encoding="utf-8", errors="ignore")
                rparen = content.rfind(")")
                if rparen >= 0 and len(content) > rparen + 2:
                    state = content[rparen + 2]
                    if state == "Z":
                        return False
            except OSError:
                pass
        return True


def _tail_lines(path: Path, n: int) -> list[str]:
    if not path.is_file() or n <= 0:
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    return lines[-n:]


def _extract_log_diagnostics(lines: list[str]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    progress_lines: list[str] = []

    for line in lines:
        upper = line.upper()
        if any(tok in upper for tok in ("FATAL", "ERROR:", "*** ERROR", "ABORTED", "FAILED")):
            errors.append(line.strip())
        elif "WARNING" in upper:
            warnings.append(line.strip())
        if re.search(
            r"\b(CYCLE|STEP|FILLING|FILLED|TIME\s*=|NORMAL\s+TERMINATION|STOPPED)\b", upper
        ):
            progress_lines.append(line.strip())

    return {
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors[-15:],
        "warnings": warnings[-15:],
        "latest_progress": progress_lines[-10:],
    }


class SolverJobManager:
    """Manages asynchronous PAM-COMPOSITES solver jobs and persistent metadata."""

    def __init__(self, config: PamCompositesConfig) -> None:
        self.config = config
        self.data_dir = Path(config.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.data_dir / "jobs.json"
        self._processes: dict[str, subprocess.Popen[bytes]] = {}

    def _load_registry(self) -> dict[str, dict[str, Any]]:
        if not self.registry_path.is_file():
            return {}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
                return data["jobs"]
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_registry(self, jobs: dict[str, dict[str, Any]]) -> None:
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"jobs": jobs}, indent=2), encoding="utf-8")
        os.replace(tmp, self.registry_path)

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HDF5_USE_FILE_LOCKING"] = "FALSE"
        if self.config.visual_environment_home:
            env["VISUALENV_INSTALLPATH"] = self.config.visual_environment_home
        if self.config.pam_composites_home:
            env["PAM_COMPOSITES_HOME"] = self.config.pam_composites_home
        return env

    def _launch_job(
        self,
        module: str,
        executable: str,
        args: list[str],
        input_file: Path,
        working_dir: Path,
        dry_run: bool,
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cmd_str = build_cmd_invocation(executable, args)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        job_id = f"{module}-{ts}-{uuid.uuid4().hex[:6]}"
        log_file = working_dir / f"{job_id}.mcp.log"
        env_overrides: dict[str, str] = {"HDF5_USE_FILE_LOCKING": "FALSE"}
        if self.config.visual_environment_home:
            env_overrides["VISUALENV_INSTALLPATH"] = self.config.visual_environment_home

        record: dict[str, Any] = {
            "job_id": job_id,
            "module": module,
            "executable": executable,
            "args": args,
            "command": cmd_str,
            "input_file": str(input_file),
            "working_dir": str(working_dir),
            "log_file": str(log_file),
            "pid": None,
            "status": "dry_run" if dry_run else "running",
            "created_at": _utc_now_iso(),
            "finished_at": None,
            "exit_code": None,
            "env_overrides": env_overrides,
        }
        if extra_meta:
            record.update(extra_meta)

        if dry_run:
            return record

        working_dir.mkdir(parents=True, exist_ok=True)
        env = self._build_env()
        popen_kwargs: dict[str, Any] = {
            "cwd": str(working_dir),
            "env": env,
            "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        log_fh = open(log_file, "wb")
        try:
            proc = subprocess.Popen(
                cmd_str,
                shell=(sys.platform != "win32"),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        finally:
            log_fh.close()

        self._processes[job_id] = proc
        record["pid"] = proc.pid

        jobs = self._load_registry()
        jobs[job_id] = record
        self._save_registry(jobs)
        return record

    def submit_pam_rtm_job(
        self,
        input_file: str,
        np: int = 1,
        omp_threads: int = 1,
        working_dir: str | None = None,
        restart: bool = False,
        skip_pre: bool = False,
        launch_pre_only: bool = False,
        coupled_xmx: bool | None = None,
        verbose: bool = False,
        extra_args: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Build and optionally launch a headless PAM-RTM job via `pamcmxdmp.bat`."""
        exe = self.config.rtm_solver_bat
        if not exe:
            raise FileNotFoundError(
                "PAM-RTM solver launcher (RTMSolver/bin/pamcmxdmp.bat) was not detected. "
                "Set PAM_COMPOSITES_HOME if installed in a non-standard directory."
            )
        inp = Path(input_file).expanduser().resolve()
        if not dry_run and not inp.is_file():
            raise FileNotFoundError(f"PAM-RTM input file not found: {inp}")
        wdir = Path(working_dir).expanduser().resolve() if working_dir else inp.parent

        # CRITICAL: Always pass `-rtm` so pamcmxdmp.bat selects esi_pamrtm rather than esi_procast
        args: list[str] = [
            "-rtm",
            "-prefix",
            str(inp),
            "-np",
            str(max(1, int(np))),
            "-omp_num_threads",
            str(max(1, int(omp_threads))),
        ]
        if restart:
            args.append("-restart")
        if skip_pre:
            args.append("-skippre")
        if launch_pre_only:
            args.append("-launchpre")
        if coupled_xmx is True:
            args.append("-xmx")
        elif coupled_xmx is False:
            args.append("-noxmx")
        if verbose:
            args.append("-verbose")
        if extra_args:
            args.extend(str(a) for a in extra_args)

        return self._launch_job(
            module="pam_rtm",
            executable=exe,
            args=args,
            input_file=inp,
            working_dir=wdir,
            dry_run=dry_run,
        )

    def submit_pam_form_job(
        self,
        input_file: str,
        np: int = 1,
        nt: int = 1,
        precision: str = "sp",
        working_dir: str | None = None,
        stage: str | None = None,
        extra_args: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Build and optionally launch a headless PAM-FORM job via `pamform.bat`."""
        prec = precision.strip().lower()
        if prec not in {"sp", "dp"}:
            raise ValueError(f"precision must be 'sp' or 'dp', got {precision!r}")

        exe = self.config.form_dp_solver_bat if prec == "dp" else self.config.form_solver_bat
        if not exe:
            exe = self.config.form_solver_bat
        if not exe:
            raise FileNotFoundError(
                "PAM-FORM solver launcher (Solver/bin/pamform.bat) was not detected. "
                "Set PAM_COMPOSITES_HOME if installed in a non-standard directory."
            )

        inp = Path(input_file).expanduser().resolve()
        if not dry_run and not inp.is_file():
            raise FileNotFoundError(f"PAM-FORM input file not found: {inp}")
        wdir = Path(working_dir).expanduser().resolve() if working_dir else inp.parent

        args: list[str] = [
            "-np",
            str(max(1, int(np))),
            "-nt",
            str(max(1, int(nt))),
            "-wd",
            str(wdir),
        ]
        if prec == "dp" and self.config.form_dp_solver_bat != exe:
            args.append("-dp")
        if stage:
            args.extend(["-s", stage])
        if extra_args:
            args.extend(str(a) for a in extra_args)
        args.append(str(inp))

        return self._launch_job(
            module="pam_form",
            executable=exe,
            args=args,
            input_file=inp,
            working_dir=wdir,
            dry_run=dry_run,
            extra_meta={"precision": prec},
        )

    def submit_pam_distortion_job(
        self,
        input_file: str,
        np: int = 1,
        nt: int = 1,
        working_dir: str | None = None,
        stage: str | None = None,
        extra_args: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Build and optionally launch a headless PAM-DISTORTION job via `pamdistortion.bat`."""
        exe = self.config.distortion_solver_bat
        if not exe:
            raise FileNotFoundError(
                "PAM-DISTORTION solver launcher (Solver/bin/pamdistortion.bat) was not detected. "
                "Set PAM_COMPOSITES_HOME if installed in a non-standard directory."
            )

        inp = Path(input_file).expanduser().resolve()
        if not dry_run and not inp.is_file():
            raise FileNotFoundError(f"PAM-DISTORTION input file not found: {inp}")
        wdir = Path(working_dir).expanduser().resolve() if working_dir else inp.parent

        args: list[str] = [
            "-np",
            str(max(1, int(np))),
            "-nt",
            str(max(1, int(nt))),
            "-wd",
            str(wdir),
        ]
        if stage:
            args.extend(["-s", stage])
        if extra_args:
            args.extend(str(a) for a in extra_args)
        args.append(str(inp))

        return self._launch_job(
            module="pam_distortion",
            executable=exe,
            args=args,
            input_file=inp,
            working_dir=wdir,
            dry_run=dry_run,
        )

    def _refresh_job_state(self, record: dict[str, Any]) -> bool:
        """Update job state if its process exited. Returns True if modified."""
        if record.get("status") not in {"running", "stopping"}:
            return False

        job_id = record["job_id"]
        proc = self._processes.get(job_id)
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                record["exit_code"] = rc
                record["finished_at"] = _utc_now_iso()
                if record["status"] == "stopping":
                    record["status"] = "stopped"
                else:
                    record["status"] = "completed" if rc == 0 else "failed"
                return True
            return False

        pid = record.get("pid")
        if pid is not None and not is_pid_running(pid):
            record["finished_at"] = record.get("finished_at") or _utc_now_iso()
            log_path = Path(record["log_file"])
            lines = _tail_lines(log_path, 80)
            diag = _extract_log_diagnostics(lines)
            if record["status"] == "stopping":
                record["status"] = "stopped"
            elif diag["error_count"] > 0:
                record["status"] = "failed"
            else:
                record["status"] = "completed"
            return True
        return False

    def get_job_status(self, job_id: str, tail_lines: int = 60) -> dict[str, Any]:
        """Inspect status, recent log tail, error diagnostics, and result files for a job."""
        jobs = self._load_registry()
        if job_id not in jobs:
            raise KeyError(f"Unknown job_id: {job_id!r}. Known jobs: {list(jobs.keys())}")

        record = dict(jobs[job_id])
        changed = self._refresh_job_state(record)
        if changed:
            jobs[job_id] = record
            self._save_registry(jobs)

        log_path = Path(record["log_file"])
        mcp_tail = _tail_lines(log_path, tail_lines)

        wdir = Path(record["working_dir"])
        inp_stem = Path(record["input_file"]).stem
        solver_logs: dict[str, list[str]] = {}
        erfh5_outputs: list[str] = []
        status_file_lines: list[str] = []
        if wdir.is_dir():
            for p in sorted(wdir.iterdir()):
                if not p.is_file():
                    continue
                if p.suffix.lower() == ".erfh5":
                    erfh5_outputs.append(str(p))
                elif p.name.lower() == f"{inp_stem.lower()}_status.txt":
                    status_file_lines = _tail_lines(p, tail_lines)
                elif (
                    p.suffix.lower() in {".out", ".msg", ".log"}
                    and p != log_path
                    and (inp_stem.lower() in p.name.lower() or p.stat().st_size < 5_000_000)
                ):
                    solver_logs[p.name] = _tail_lines(p, tail_lines)

        all_lines = list(mcp_tail) + list(status_file_lines)
        for lines in solver_logs.values():
            all_lines.extend(lines)

        return {
            **record,
            "log_tail": mcp_tail,
            "status_file_lines": status_file_lines,
            "solver_logs_tail": solver_logs,
            "diagnostics": _extract_log_diagnostics(all_lines),
            "detected_erfh5_outputs": erfh5_outputs,
        }

    def list_jobs(self, status_filter: str | None = None) -> dict[str, Any]:
        """List persisted solver jobs, refreshing active PID statuses."""
        jobs = self._load_registry()
        modified = False
        for record in jobs.values():
            if self._refresh_job_state(record):
                modified = True
        if modified:
            self._save_registry(jobs)

        items = list(jobs.values())
        if status_filter:
            items = [j for j in items if j.get("status") == status_filter]
        items.sort(key=lambda j: j.get("created_at", ""), reverse=True)
        return {"count": len(items), "jobs": items}

    def stop_job(self, job_id: str, force: bool = False) -> dict[str, Any]:
        """Stop a running solver job gracefully (`signal` file for PAM-CSM) or forcefully by PID."""
        jobs = self._load_registry()
        if job_id not in jobs:
            raise KeyError(f"Unknown job_id: {job_id!r}")

        record = dict(jobs[job_id])
        self._refresh_job_state(record)
        if record["status"] not in {"running", "stopping"}:
            jobs[job_id] = record
            self._save_registry(jobs)
            return {
                "job_id": job_id,
                "status": record["status"],
                "action": "none",
                "message": f"Job is already in terminal state '{record['status']}'.",
            }

        module = record.get("module")
        wdir = Path(record["working_dir"])

        if not force and module in {"pam_form", "pam_distortion"}:
            signal_file = wdir / "signal"
            signal_file.write_text("STOP\n", encoding="utf-8")
            record["status"] = "stopping"
            jobs[job_id] = record
            self._save_registry(jobs)
            return {
                "job_id": job_id,
                "status": "stopping",
                "action": "graceful_signal_file",
                "signal_file": str(signal_file),
                "message": "Wrote STOP signal to PAM-CSM working directory.",
            }

        pid = record.get("pid")
        proc = self._processes.get(job_id)
        if sys.platform == "win32" and pid:
            # Terminate only this specific tracked solver job PID tree
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                check=False,
            )
        elif proc is not None:
            proc.terminate()
        elif pid:
            import signal as _sig

            try:
                os.kill(int(pid), _sig.SIGTERM)
            except ProcessLookupError:
                pass

        record["status"] = "stopped"
        record["finished_at"] = _utc_now_iso()
        jobs[job_id] = record
        self._save_registry(jobs)
        return {
            "job_id": job_id,
            "status": "stopped",
            "action": "force_terminate_pid",
            "pid": pid,
            "message": f"Terminated tracked solver process tree (PID={pid}).",
        }
