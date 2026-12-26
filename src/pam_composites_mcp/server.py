"""FastMCP / MCPServer definition exposing PAM-COMPOSITES & Visual-Environment tools."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _BaseMCPServer
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _BaseMCPServer

from pam_composites_mcp import config as cfg_mod
from pam_composites_mcp import deck_parser, erfh5_reader, ve_bridge
from pam_composites_mcp.solver_runner import SolverJobManager

# Never log to stdout; stdout is reserved strictly for MCP stdio JSON-RPC messages.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("pam_composites_mcp")

mcp = _BaseMCPServer(
    name="pam-composites-mcp",
    instructions=(
        "MCP server for ESI PAM-COMPOSITES (PAM-RTM, PAM-FORM, PAM-DISTORTION) "
        "and Visual-Environment: installation discovery, .pc / RTM parameter editing, "
        "headless solver batch jobs, Visual-Environment batch/live Python bridge, and "
        "ERF-HDF5 (.erfh5) composites engineering analytics."
    ),
)


def _get_config() -> cfg_mod.PamCompositesConfig:
    return cfg_mod.discover_installation()


def _get_job_manager() -> SolverJobManager:
    return SolverJobManager(_get_config())


def _get_live_client() -> ve_bridge.VeLiveBridgeClient:
    return ve_bridge.VeLiveBridgeClient(_get_config().ipc_dir)


# ---------------------------------------------------------------------------
# Group A: Environment & Discovery (3 tools)
# ---------------------------------------------------------------------------


@mcp.tool()
def check_environment() -> dict[str, Any]:
    """Detect local ESI PAM-COMPOSITES and Visual-Environment paths, versions, and tools."""
    conf = _get_config()
    hb = ve_bridge.VeLiveBridgeClient(conf.ipc_dir).get_heartbeat()
    return {
        **conf.model_dump(mode="json"),
        "ve_live_bridge_heartbeat": hb,
    }


@mcp.tool()
def list_workspace_models(directory: str, recursive: bool = True) -> dict[str, Any]:
    """Scan a workspace directory and group simulation files (.vdb, .pc, .ori, .erfh5) by case."""
    return cfg_mod.list_workspace_models(directory=directory, recursive=recursive)


@mcp.tool()
def get_ve_bridge_setup() -> dict[str, Any]:
    """Return Visual-Environment live bridge script path, IPC directory, and launch instructions."""
    conf = _get_config()
    script_path = ve_bridge.get_ve_bridge_script_path()
    hb = ve_bridge.VeLiveBridgeClient(conf.ipc_dir).get_heartbeat()
    return {
        "ve_gui_launcher": conf.ve_gui_bat,
        "ve_batch_launcher": conf.ve_batch_bat,
        "ve_python_exe": conf.ve_python_exe,
        "bridge_script_path": str(script_path),
        "ipc_dir": conf.ipc_dir,
        "active_heartbeat": hb,
        "instructions": [
            "1. Open Visual-Environment (or Visual-RTM / Visual-FORM / Visual-Distortion).",
            (
                "2. Load the live bridge via Home Page -> Execute Session "
                f"(or File -> Execute Session): {script_path}"
            ),
            "3. Verify connection using the `ve_live_ping` tool.",
            (
                "4. When launching Visual-Environment GUI from a Job-Object-managed shell, "
                "set HOST_BATCH=1 (without -nodisplay or -exit) and run VisualEnvironment.bat "
                "in a persistent daemon task so VisualEnv.exe stays open."
            ),
        ],
    }


# ---------------------------------------------------------------------------
# Group B: Input Deck Inspection & Parametric Editing (5 tools)
# ---------------------------------------------------------------------------


@mcp.tool()
def inspect_pc_deck(file_path: str, include_cards: bool = False) -> dict[str, Any]:
    """Parse a PAM .pc deck summarizing directives, mesh, materials, parts, plies, and controls."""
    return deck_parser.inspect_pc_deck(file_path=file_path, include_cards=include_cards)


@mcp.tool()
def get_pc_card(
    file_path: str,
    keyword: str,
    card_id: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Retrieve matching keyword card(s) with raw lines and parsed fields from a PAM .pc deck."""
    return deck_parser.get_pc_card(
        file_path=file_path, keyword=keyword, card_id=card_id, name=name
    )


@mcp.tool()
def update_pc_parameter(
    file_path: str,
    target_keyword: str,
    parameter_name: str,
    new_value: str | int | float,
    card_id: str | None = None,
    card_name: str | None = None,
    output_path: str | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """Safely update a parameter in a PAM .pc card with automatic backup and unified diff."""
    return deck_parser.update_pc_parameter(
        file_path=file_path,
        target_keyword=target_keyword,
        parameter_name=parameter_name,
        new_value=new_value,
        card_id=card_id,
        card_name=card_name,
        output_path=output_path,
        create_backup=create_backup,
    )


@mcp.tool()
def inspect_rtm_parameters(file_path: str) -> dict[str, Any]:
    """Inspect PAM-RTM ASCII parameter files (*p.dat, .dat, .rtm) or .ori orientation files."""
    return deck_parser.inspect_rtm_parameters(file_path=file_path)


@mcp.tool()
def update_rtm_parameter(
    file_path: str,
    parameter_name: str,
    new_value: str | int | float,
    output_path: str | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """Safely update an ASCII PAM-RTM parameter file (*p.dat, .dat) with backup and diff."""
    return deck_parser.update_rtm_parameter(
        file_path=file_path,
        parameter_name=parameter_name,
        new_value=new_value,
        output_path=output_path,
        create_backup=create_backup,
    )


# ---------------------------------------------------------------------------
# Group C: Headless Solver Execution & Job Management (6 tools)
# ---------------------------------------------------------------------------


@mcp.tool()
def submit_pam_rtm_job(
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
    """Submit a headless PAM-RTM job via `pamcmxdmp.bat -rtm` (or preview with dry_run=True)."""
    return _get_job_manager().submit_pam_rtm_job(
        input_file=input_file,
        np=np,
        omp_threads=omp_threads,
        working_dir=working_dir,
        restart=restart,
        skip_pre=skip_pre,
        launch_pre_only=launch_pre_only,
        coupled_xmx=coupled_xmx,
        verbose=verbose,
        extra_args=extra_args,
        dry_run=dry_run,
    )


@mcp.tool()
def submit_pam_form_job(
    input_file: str,
    np: int = 1,
    nt: int = 1,
    precision: str = "sp",
    working_dir: str | None = None,
    stage: str | None = None,
    extra_args: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Submit a headless PAM-FORM job via `pamform.bat` / `pamformdp.bat`."""
    return _get_job_manager().submit_pam_form_job(
        input_file=input_file,
        np=np,
        nt=nt,
        precision=precision,
        working_dir=working_dir,
        stage=stage,
        extra_args=extra_args,
        dry_run=dry_run,
    )


@mcp.tool()
def submit_pam_distortion_job(
    input_file: str,
    np: int = 1,
    nt: int = 1,
    working_dir: str | None = None,
    stage: str | None = None,
    extra_args: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Submit a headless PAM-DISTORTION job via `pamdistortion.bat`."""
    return _get_job_manager().submit_pam_distortion_job(
        input_file=input_file,
        np=np,
        nt=nt,
        working_dir=working_dir,
        stage=stage,
        extra_args=extra_args,
        dry_run=dry_run,
    )


@mcp.tool()
def list_jobs(status_filter: str | None = None) -> dict[str, Any]:
    """List submitted solver jobs and refresh active process states."""
    return _get_job_manager().list_jobs(status_filter=status_filter)


@mcp.tool()
def get_job_status(job_id: str, tail_lines: int = 60) -> dict[str, Any]:
    """Check job status, recent solver log lines, error diagnostics, and output .erfh5 files."""
    return _get_job_manager().get_job_status(job_id=job_id, tail_lines=tail_lines)


@mcp.tool()
def stop_job(job_id: str, force: bool = False) -> dict[str, Any]:
    """Stop a running solver job (writes PAM-CSM `signal` file gracefully unless force=True)."""
    return _get_job_manager().stop_job(job_id=job_id, force=force)


# ---------------------------------------------------------------------------
# Group D: Visual-Environment Batch & Live Session Bridge (6 tools)
# ---------------------------------------------------------------------------


@mcp.tool()
def ve_run_batch_script(
    script_code: str | None = None,
    script_path: str | None = None,
    input_file: str | None = None,
    active_app: str = "VisualRTM",
    active_config: str = "Trade:CompositesandPlastics",
    working_dir: str | None = None,
    timeout_sec: int = 300,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute a Python 3.8 script headlessly inside Visual-Environment via `VEBatch.bat`."""
    return ve_bridge.ve_run_batch_script(
        config=_get_config(),
        script_code=script_code,
        script_path=script_path,
        input_file=input_file,
        active_app=active_app,
        active_config=active_config,
        working_dir=working_dir,
        timeout_sec=timeout_sec,
        dry_run=dry_run,
    )


@mcp.tool()
def ve_live_ping(timeout_sec: float = 5.0) -> dict[str, Any]:
    """Ping a live Visual-Environment session running `ve_live_bridge.py`."""
    return _get_live_client().ping(timeout_sec=timeout_sec)


@mcp.tool()
def ve_live_get_model_info(timeout_sec: float = 10.0) -> dict[str, Any]:
    """Query active context, loaded model, parts, and stages in a live VE session."""
    return _get_live_client().get_model_info(timeout_sec=timeout_sec)


@mcp.tool()
def ve_live_execute_python(code: str, timeout_sec: float = 30.0) -> dict[str, Any]:
    """Execute Python 3.8 code inside a live VE session (`result` variable is returned)."""
    return _get_live_client().execute_python(code=code, timeout_sec=timeout_sec)


@mcp.tool()
def ve_live_export_screenshot(
    output_path: str,
    white_background: bool = True,
    fit_view: bool = True,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Fit model and export a viewport image from a live Visual-Environment session."""
    return _get_live_client().export_screenshot(
        output_path=output_path,
        white_background=white_background,
        fit_view=fit_view,
        timeout_sec=timeout_sec,
    )


@mcp.tool()
def ve_generate_parameter_script(
    operation: str,
    model_vdb_path: str,
    parameters: dict[str, Any],
    output_vdb_path: str | None = None,
    output_solver_input: str | None = None,
) -> dict[str, Any]:
    """Generate a Python 3.8 Visual-Environment script using verified VCmd Composites APIs."""
    return ve_bridge.ve_generate_parameter_script(
        operation=operation,
        model_vdb_path=model_vdb_path,
        parameters=parameters,
        output_vdb_path=output_vdb_path,
        output_solver_input=output_solver_input,
    )


# ---------------------------------------------------------------------------
# Group E: ERF-HDF5 Result Inspection & Engineering Analytics (4 tools)
# ---------------------------------------------------------------------------


@mcp.tool()
def inspect_erfh5(file_path: str) -> dict[str, Any]:
    """Inspect an `.erfh5` result file: constant mesh/parts, transient states, times, and fields."""
    return erfh5_reader.inspect_erfh5(file_path=file_path)


@mcp.tool()
def extract_erfh5_field_stats(
    file_path: str,
    field_name: str,
    state: str | int = "last",
    entity_type: str | None = None,
    threshold: float | None = None,
    threshold_op: str = "gt",
) -> dict[str, Any]:
    """Compute scalar or vector-magnitude stats (min/max/mean/percentiles) on an `.erfh5` field."""
    return erfh5_reader.extract_erfh5_field_stats(
        file_path=file_path,
        field_name=field_name,
        state=state,
        entity_type=entity_type,
        threshold=threshold,
        threshold_op=threshold_op,
    )


@mcp.tool()
def analyze_composites_results(
    file_path: str,
    module: str = "auto",
    shear_angle_limit_deg: float = 45.0,
    dry_spot_threshold: float = 0.95,
    cure_target: float = 0.85,
) -> dict[str, Any]:
    """Analyze PAM-RTM, PAM-FORM, or PAM-DISTORTION metrics on the final `.erfh5` state."""
    return erfh5_reader.analyze_composites_results(
        file_path=file_path,
        module=module,
        shear_angle_limit_deg=shear_angle_limit_deg,
        dry_spot_threshold=dry_spot_threshold,
        cure_target=cure_target,
    )


@mcp.tool()
def export_erfh5_field_csv(
    file_path: str,
    field_name: str,
    output_csv: str,
    state: str | int = "last",
    entity_type: str | None = None,
    include_coordinates: bool = False,
) -> dict[str, Any]:
    """Export entity IDs, field values, and optional nodal coordinates from `.erfh5` to CSV."""
    return erfh5_reader.export_erfh5_field_csv(
        file_path=file_path,
        field_name=field_name,
        output_csv=output_csv,
        state=state,
        entity_type=entity_type,
        include_coordinates=include_coordinates,
    )


# ---------------------------------------------------------------------------
# Resources (3)
# ---------------------------------------------------------------------------


@mcp.resource("pam://environment")
def resource_environment() -> str:
    """JSON snapshot of discovered PAM-COMPOSITES and Visual-Environment environment paths."""
    return json.dumps(_get_config().model_dump(mode="json"), indent=2)


@mcp.resource("pam://ve-bridge-script")
def resource_ve_bridge_script() -> str:
    """Source code of the Python 3.8 Visual-Environment live bridge session script."""
    return ve_bridge.get_ve_bridge_script_content()


@mcp.resource("pam://docs/cli-reference")
def resource_cli_reference() -> str:
    """Verified CLI switches for pamcmxdmp.bat, pamform.bat, pamdistortion.bat, and VEBatch.bat."""
    return """# PAM-COMPOSITES & Visual-Environment CLI Reference

## 1. PAM-RTM (`RTMSolver/bin/pamcmxdmp.bat`)
- **Required**: `-rtm` (forces RTM solver `esi_pamrtm.exe` instead of `esi_procast.exe`)
- `-prefix <input_case_or_file>`: Case prefix or input file
- `-np <N>`: Number of MPI processes
- `-omp_num_threads <N>`: OpenMP threads
- `-restart`: Restart previously stopped simulation
- `-skippre` / `-launchpre`: Skip or run only solver preprocessing
- `-xmx` / `-noxmx`: Enable or disable coupled mechanical run
- `-verbose`: Verbose DMP output
- Environment: set `VISUALENV_INSTALLPATH` to Visual-Environment root.

## 2. PAM-FORM & PAM-DISTORTION (`pamform.bat`, `pamformdp.bat`, `pamdistortion.bat`)
- `-np <N>`: DMP MPI processes
- `-nt <N>`: SMP OpenMP threads
- `-sp` / `-dp`: Single / Double precision (`pamdistortion.bat` defaults to `-dp`)
- `-wd <dir>` (or `--workdir <dir>`): Working directory
- `-s <stages>` (or `--stages <stages>`): Stage range (e.g., `1`, `1,2`, `1:2`)
- `-d` / `-c`: Describe simulation or list launch command without running
- `<input.pc>`: Must be passed as the **last** argument
- Graceful stop: write `STOP` into `<working_dir>/signal`.

## 3. Visual-Environment Batch (`Windows-x64/VEBatch.bat`)
- `-activeconfig Trade:CompositesandPlastics` (MUST be first argument to override `Trade:All`)
- `-activeapp VisualRTM|VisualFORM|VisualDistortion`
- `-sessionrun <script.py>`: Execute Python 3.8 session script
- `-consolelog <log_file>`: Write console output to file
- `-exit`: Exit after session finishes

## 4. Visual-Environment Interactive GUI & Live Bridge (`Windows-x64/VisualEnvironment.bat`)
- `-activeconfig Trade:CompositesandPlastics`
- `-activeapp VisualRTM|VisualFORM|VisualDistortion|VisualMesh`
- `-sessionrun <ve_live_bridge.py>`: Auto-register the live Win32 timer bridge on startup
- `-consolelog <log_file>`: Capture session console output (omit `-nodisplay` and `-exit`)
- Job-Object / daemon runners: set `HOST_BATCH=1` so `VisualEnv.bat` runs `start /WAIT` and
  keeps `VisualEnv.exe` alive until the GUI exits.
- VE 18.0 `vestr.py` caveat: embedded Python replaces builtins `str` -> `ve_str` and
  `isinstance` -> `veisinstance`; use `type("")` in `ve_live_execute_python` scripts for
  `isinstance(..., type(""))` checks and string conversions.

## 5. Visual-Mesh Scripted & Batch Meshing
- Batch flags (`Visual-Mesh`): `-batch_mesh`, `-param_file`, `-elem_qual_file`, `-tetra_mesh`
- Python APIs (`ve_live_execute_python` / `VEBatch.bat`):
  - `VExpMngr.LoadFile` to import CAD/mesh geometry
  - `VCmd.Activate(..., "VMeshModeler.VmmICommandGui", "TopologyMesh")` (`StitchNodes`,
    `BatchMeshAllFaces`) for 2D shell/surface meshing
  - `VMeshMdlr` helpers for solid elements (`Tetra`, `Penta`, `Hexa`)
"""


# ---------------------------------------------------------------------------
# Prompts (3)
# ---------------------------------------------------------------------------


@mcp.prompt()
def rtm_filling_diagnosis(case_directory: str, erfh5_path: str = "") -> str:
    """Guided diagnostic workflow for PAM-RTM mold filling, dry spots, and cure conversion."""
    return (
        f"Diagnose the PAM-RTM simulation in `{case_directory}`"
        + (f" focusing on result file `{erfh5_path}`" if erfh5_path else "")
        + ".\n\nSteps:\n"
        "1. Call `list_workspace_models` to locate `*p.dat`, logs, and `*_RESULT.erfh5`.\n"
        "2. Call `inspect_rtm_parameters` on `*p.dat` to check `FLOW`, `THERMAL`, `ENDFILL`, "
        "`DTMAX`, and `TFINAL`.\n"
        "3. Call `analyze_composites_results(..., module='pam_rtm')` on `*_RESULT.erfh5`.\n"
        "4. Summarize fill completeness, dry-spot fraction, cure degree, temperature, "
        "and parameter recommendations."
    )


@mcp.prompt()
def form_wrinkling_check(pc_file: str, erfh5_path: str = "", shear_limit_deg: float = 45.0) -> str:
    """Guided review of PAM-FORM draping shear angles, thickness variation, and wrinkling risk."""
    return (
        f"Evaluate forming quality for `{pc_file}`"
        + (f" and result `{erfh5_path}`" if erfh5_path else "")
        + f" with shear angle limit {shear_limit_deg} deg.\n\nSteps:\n"
        "1. Call `inspect_pc_deck` to verify `PART`, `MATER`, `PLY`/`LAYER`, `TCTRL`, "
        "and `RUNEND`.\n"
        "2. If `.erfh5` is available, call `analyze_composites_results(..., module='pam_form', "
        f"shear_angle_limit_deg={shear_limit_deg})`.\n"
        "3. Identify over-sheared regions, thickness trends, and binder/blank adjustments."
    )


@mcp.prompt()
def distortion_springin_review(pc_file: str, erfh5_path: str = "") -> str:
    """Guided review of PAM-DISTORTION curing residual stress, spring-in, and warpage."""
    return (
        f"Review curing distortion and spring-in for `{pc_file}`"
        + (f" using `{erfh5_path}`" if erfh5_path else "")
        + ".\n\nSteps:\n"
        "1. Call `inspect_pc_deck` to check `STAGE`, `HEAT`, `CKCTRL`, `ECTRL`, "
        "`PLY` CTE/cure shrinkage (`a*`/`b*`), and `PICIMP` mapping.\n"
        "2. Call `analyze_composites_results(..., module='pam_distortion')` on `*_RESULT.erfh5`.\n"
        "3. Report max/p95 displacement magnitude, directional components, residual stress, "
        "cure state, and tool compensation considerations."
    )


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for `pam-composites-mcp`."""
    parser = argparse.ArgumentParser(
        prog="pam-composites-mcp",
        description="MCP server for ESI PAM-COMPOSITES and Visual-Environment",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "sse", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    args = parser.parse_args(argv)
    logger.info("Starting pam-composites-mcp (transport=%s)", args.transport)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
