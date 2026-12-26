# pam-composites-mcp

[中文文档](README_CN.md)

An open-source **Model Context Protocol (MCP)** server for **ESI PAM-COMPOSITES** (**PAM-RTM**, **PAM-FORM**, **PAM-DISTORTION**) and **Visual-Environment**, enabling AI coding/engineering assistants to inspect composite decks, edit simulation parameters safely, launch and monitor headless solver jobs, automate Visual-Environment sessions, and analyze ERF-HDF5 (`.erfh5`) manufacturing results.

---

## Architecture

`pam-composites-mcp` uses a **hybrid 4-channel architecture** so pre-processing, solver execution, GUI automation, and post-processing do not block each other or waste GUI licenses:

1. **Auto-Discovery & Workspace Scanner (`config.py`)**
   - Automatically locates local `Visual-Environment` and `PAM-COMPOSITES` installations (e.g., VE `18.0` + PAM-COMPOSITES `2022.0`), with `PAM_COMPOSITES_HOME` and `VISUAL_ENVIRONMENT_HOME` overrides.
   - Groups `.vdb`, `.pc`, `.ori`, `.rtm`, `*p.dat`, `.erfh5`, `.mtr`, `_status.txt`, and solver logs by case prefix while filtering MPI rank logs (`CPU*.out`).
2. **Input Deck Parser & Safe Parametric Editor (`deck_parser.py`)**
   - Column-aware parser for PAM `.pc` decks (`$#` fixed-width headers, `MATER`, `PART`, `PLY`, `LAYER`, `STAGE`, `RUNEND`, `TCTRL`, `OCTRL`, `HEAT`, `CKCTRL`, `PICIMP`, etc.).
   - Streaming `.ori` fiber orientation validator (unit-norm & orthogonality checks on 1M+ elements).
   - ASCII PAM-RTM `*p.dat` / `.dat` parameter editor with automatic `.bak` backup and unified diff output.
3. **Headless Solver Runner & Job Manager (`solver_runner.py`)**
   - Launches `pamcmxdmp.bat -rtm` (PAM-RTM), `pamform.bat` / `pamformdp.bat` (PAM-FORM), and `pamdistortion.bat` (PAM-DISTORTION) asynchronously with `dry_run` preview, persistent job tracking (`jobs.json`), log/status diagnostics, and graceful PAM-CSM `signal` file stopping.
4. **Visual-Environment Batch & Live Session Bridge (`ve_bridge.py`, `ve_live_bridge.py`)**
   - **Headless batch**: invokes `VEBatch.bat -activeconfig Trade:CompositesandPlastics -activeapp ... -sessionrun ... -exit`.
   - **Live session bridge**: a strict Python 3.8 plugin (`ve_live_bridge.py`) running on VE's main GUI thread via Win32 `SetTimer` + atomic File-IPC to ping, inspect loaded parts/stages, run VE `VCmd`/`VistaDb` Python snippets, and export viewport screenshots.
5. **ERF-HDF5 Result Reader & Analytics (`erfh5_reader.py`)**
   - Reads `.erfh5` files directly via `h5py` (with `HDF5_USE_FILE_LOCKING=FALSE`, no VE license required), supporting zone/layer nested blocks (`ZONE1_set0/erfblock/res`), `/post` and `/CSMIMPL` roots, `indexval` simulation times, vector magnitude statistics, composites domain metrics (fill/dry spots, cure conversion, shear angle limits, warpage/residual stress), and CSV export.

---

## Requirements

- Python `>= 3.10` (for the MCP server)
- Local installation of **ESI PAM-COMPOSITES** and/or **Visual-Environment** (optional for offline `.pc` / `.erfh5` inspection and unit tests)

---

## Installation

```bash
git clone https://github.com/BGSJ1987/pam-composites-mcp.git
cd pam-composites-mcp
python -m venv .venv
# Windows:
.venv\Scripts\pip install -e ".[dev]"
# Linux / macOS:
.venv/bin/pip install -e ".[dev]"
```

---

## MCP Client Configuration

Add the server to your MCP client configuration (see [`examples/mcp_config.json`](examples/mcp_config.json)):

```json
{
  "mcpServers": {
    "pam-composites": {
      "command": "pam-composites-mcp",
      "args": ["--transport", "stdio"],
      "env": {
        "PAM_COMPOSITES_HOME": "C:\\Program Files\\ESI Group\\PAM-COMPOSITES\\2022.0",
        "VISUAL_ENVIRONMENT_HOME": "C:\\Program Files\\ESI Group\\Visual-Environment\\18.0"
      }
    }
  }
}
```

Or run directly via your virtual environment Python: `python -m pam_composites_mcp`.

---

## Visual-Environment Live Bridge Usage

To connect the MCP server to an interactive Visual-Environment GUI session:

1. Open Visual-Environment (or `VisualRTM` / `VisualFORM` / `VisualDistortion`), or launch via [`examples/start_ve_bridge.bat`](examples/start_ve_bridge.bat).
2. In Visual-RTM / Visual-Environment 18.0, load `src/pam_composites_mcp/ve_plugin/ve_live_bridge.py` via **Home Page → Execute Session** (or **File → Execute Session**) when attaching manually or reloading the bridge.
3. Call `ve_live_ping` from your MCP client to verify connection.

### Runtime & Job-Object Notes (Verified on VE 18.0)

- **Persistent GUI launch under Windows Job Objects / agent runners**: Launch `Windows-x64\VisualEnvironment.bat` inside a persistent daemon process with `HOST_BATCH=1` (and **without** `-nodisplay` or `-exit`), passing `-activeconfig Trade:CompositesandPlastics -activeapp VisualRTM -sessionrun <ve_live_bridge.py> -consolelog <log_file>`. Setting `HOST_BATCH=1` makes `VisualEnv.bat` use `start /WAIT` so `VisualEnv.exe` is not killed when the parent shell returns.
- **`vestr.py` compatibility (`ve_live_execute_python`)**: Visual-Environment 18.0 monkey-patches Python builtins `str` → function `vestr.ve_str` and `isinstance` → `vestr.veisinstance`. `ve_live_bridge.py` binds `_PY_STR = type("")` internally and cleans up prior Win32 timers (`KillTimer`) on session reload; custom scripts sent via `ve_live_execute_python` should similarly use `type("")` instead of `str` in `isinstance(...)` checks.

---

## Visual-Mesh Scripting & Batch Meshing

When a `VISUAL_MESH` license feature is available, you can drive Visual-Environment meshing either interactively via `ve_live_execute_python` or headlessly via `ve_run_batch_script` / `Visual-Mesh` CLI switches:

- **Python 3.8 APIs**: Use `VExpMngr.LoadFile` to import CAD/mesh geometry, `VCmd.Activate(..., "VMeshModeler.VmmICommandGui", "TopologyMesh")` (`StitchNodes`, `BatchMeshAllFaces`) for 2D shell/surface meshing (`Tria`, `Quad`, `Mixed`; linear or quadratic), and `VMeshMdlr` helpers for 3D solid elements (`Tetra`, `Penta`, `Hexa`).
- **Batch CLI flags**: `-batch_mesh`, `-param_file`, `-elem_qual_file`, and `-tetra_mesh`.
- **Practical boundaries**: Prefer neutral STEP (`.stp`/`.step`), IGES (`.igs`/`.iges`), or STL (`.stl`) files on ASCII paths (proprietary CAD importers require dedicated translator licenses); severely defective geometry or structured multi-block hexahedral meshes may require geometry cleanup or interactive topological splitting.

---

## Available MCP Tools (24), Resources (3), and Prompts (3)

### Group A — Environment & Discovery
- `check_environment`: Auto-detect local PAM-COMPOSITES & Visual-Environment paths, versions, and live bridge heartbeat.
- `list_workspace_models`: Scan a directory and group simulation cases (`.vdb`, `.pc`, `.ori`, `.erfh5`, `*p.dat`, logs).
- `get_ve_bridge_setup`: Return live bridge script path, IPC directory, and setup steps.

### Group B — Input Deck Inspection & Parametric Editing
- `inspect_pc_deck`: Summarize directives, mesh counts, materials, parts, plies/layers/stages, and control cards.
- `get_pc_card`: Retrieve matching `.pc` keyword card(s) with raw lines and `$#`-aligned fields.
- `update_pc_parameter`: Safely edit a block option, `NAME`/`ULIB`, or `$#`-aligned fixed-width field with `.bak` backup and unified diff.
- `inspect_rtm_parameters`: Parse ASCII `*p.dat`/`.dat`/`.rtm` parameters or stream-validate large `.ori` fiber orientation files.
- `update_rtm_parameter`: Safely update an ASCII PAM-RTM parameter with backup and unified diff.

### Group C — Headless Solver Execution & Job Management
- `submit_pam_rtm_job`: Launch `pamcmxdmp.bat -rtm` (supports `-np`, `-omp_num_threads`, `-restart`, `-skippre`, `-xmx`/`-noxmx`, `dry_run`).
- `submit_pam_form_job`: Launch `pamform.bat` / `pamformdp.bat` (`-np`, `-nt`, `precision="sp"|"dp"`, `-stage`, `dry_run`).
- `submit_pam_distortion_job`: Launch `pamdistortion.bat` (`-np`, `-nt`, `-stage`, `dry_run`).
- `list_jobs`: List tracked solver jobs and refresh active process states.
- `get_job_status`: Read job state, `.mcp.log` / `*_status.txt` / `.out` tails, error diagnostics, and output `.erfh5` files.
- `stop_job`: Gracefully stop PAM-CSM jobs via `signal` file (`STOP`) or terminate by tracked PID when `force=True`.

### Group D — Visual-Environment Batch & Live Session Bridge
- `ve_run_batch_script`: Execute a Python 3.8 script headlessly via `VEBatch.bat`.
- `ve_live_ping`: Ping the running VE live bridge.
- `ve_live_get_model_info`: Query active VE context, loaded model, parts, and stages.
- `ve_live_execute_python`: Execute Python 3.8 code on VE's main thread.
- `ve_live_export_screenshot`: Fit view and export a viewport image.
- `ve_generate_parameter_script`: Generate syntax-checked Python 3.8 `VCmd` macro scripts for RTM BCs, materials, and run parameters.

### Group E — ERF-HDF5 Result Inspection & Engineering Analytics
- `inspect_erfh5`: Inspect constant mesh/parts, transient states, simulation times, and available fields.
- `extract_erfh5_field_stats`: Compute scalar or vector-magnitude statistics (`min`, `max`, `mean`, `std`, `p05`/`p50`/`p95`/`p99`, threshold ratios).
- `analyze_composites_results`: Extract domain metrics for `pam_rtm`, `pam_form`, or `pam_distortion`.
- `export_erfh5_field_csv`: Export entity IDs, field values, and optional nodal coordinates to CSV.

### Resources & Prompts
- **Resources**: `pam://environment`, `pam://ve-bridge-script`, `pam://docs/cli-reference`
- **Prompts**: `rtm_filling_diagnosis`, `form_wrinkling_check`, `distortion_springin_review`

---

## Development & Testing

```bash
ruff check src tests
pytest -v
```

Note: Do not commit simulation binaries (`.erfh5`, `.vdb`), license files (`*.lic`), or private local logs. `.gitignore` excludes them by default.

## License

MIT License — see [`LICENSE`](LICENSE).
