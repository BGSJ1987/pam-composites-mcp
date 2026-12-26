"""Shared pytest fixtures for pam-composites-mcp."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

import h5py  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402

from pam_composites_mcp.config import PamCompositesConfig  # noqa: E402


@pytest.fixture()
def fake_esi_tree(tmp_path: Path) -> tuple[Path, Path]:
    """Create a synthetic PAM-COMPOSITES + Visual-Environment installation tree."""
    pam_root = tmp_path / "ESI Group" / "PAM-COMPOSITES"
    ve_root = tmp_path / "ESI Group" / "Visual-Environment"

    # Partial 2022 dir (missing solvers) vs valid 2022.0 dir
    (pam_root / "2022" / "Solver" / "SolverManager").mkdir(parents=True)
    v2022 = pam_root / "2022.0"
    (v2022 / "RTMSolver" / "bin").mkdir(parents=True)
    (v2022 / "RTMSolver" / "Visual").mkdir(parents=True)
    (v2022 / "Solver" / "bin").mkdir(parents=True)
    (v2022 / "Solver" / "Visual").mkdir(parents=True)

    for rel in (
        "RTMSolver/bin/pamcmxdmp.bat",
        "RTMSolver/bin/datacast_cmx.bat",
        "RTMSolver/Visual/VisualRTM.bat",
        "Solver/bin/pamform.bat",
        "Solver/bin/pamformdp.bat",
        "Solver/bin/pamdistortion.bat",
        "Solver/bin/pamcsm.cmd",
        "Solver/Visual/VisualForm.bat",
        "Solver/Visual/VisualDistortion.bat",
    ):
        (v2022 / rel).write_text("@echo off\n", encoding="utf-8")

    ve18 = ve_root / "18.0"
    ve_plat = ve18 / "Windows-x64"
    (ve_plat / "Python38").mkdir(parents=True)
    (ve_plat / "Tools" / "VDBTools").mkdir(parents=True)
    (ve_plat / "Tools" / "PamRtm").mkdir(parents=True)
    (ve_plat / "VisualEnvironment.version").write_text("18.0\n", encoding="utf-8")
    for rel in (
        "VisualEnvironment.bat",
        "VEBatch.bat",
        "Python38/python.exe",
        "Tools/VDBTools/datacast.cmd",
        "Tools/VDBTools/ERFConverter.cmd",
        "Tools/VDBTools/ERF2Nastran.cmd",
        "Tools/PamRtm/rtm2dmp.bat",
    ):
        (ve_plat / rel).write_text("@echo off\n", encoding="utf-8")

    return pam_root, ve_root


@pytest.fixture()
def fake_config(tmp_path: Path, fake_esi_tree: tuple[Path, Path]) -> PamCompositesConfig:
    """Return a PamCompositesConfig pointing to fake installation and isolated data/ipc dirs."""
    pam_root, ve_root = fake_esi_tree
    v2022 = pam_root / "2022.0"
    ve18 = ve_root / "18.0"
    ve_plat = ve18 / "Windows-x64"
    ipc_dir = tmp_path / "ipc"
    data_dir = tmp_path / "data"
    return PamCompositesConfig(
        pam_composites_home=str(v2022),
        pam_composites_version="2022.0",
        visual_environment_home=str(ve18),
        ve_version="18.0",
        ipc_dir=str(ipc_dir),
        data_dir=str(data_dir),
        ve_gui_bat=str(ve_plat / "VisualEnvironment.bat"),
        ve_batch_bat=str(ve_plat / "VEBatch.bat"),
        ve_python_exe=str(ve_plat / "Python38/python.exe"),
        rtm_solver_bat=str(v2022 / "RTMSolver/bin/pamcmxdmp.bat"),
        form_solver_bat=str(v2022 / "Solver/bin/pamform.bat"),
        form_dp_solver_bat=str(v2022 / "Solver/bin/pamformdp.bat"),
        distortion_solver_bat=str(v2022 / "Solver/bin/pamdistortion.bat"),
        available_modules={
            "pam_rtm": True,
            "pam_form": True,
            "pam_distortion": True,
            "ve_batch": True,
            "ve_gui": True,
        },
    )


@pytest.fixture()
def sample_pc_file(tmp_path: Path) -> Path:
    """Write a realistic multi-card `.pc` deck for testing."""
    content = """$ Sample composite deck
INPUTVERSION 2022
SOLVER CRASH
ANALYSIS EXPLICIT
UNIT MM KG MS KELVIN
TITLE /  Composite Test Case
$
RUNEND/
 TIME        10.0
END_RUNEND
$
OCTRL /
 CONTOUR_PLOT STATE         10
END_OCTRL
$
$#         IDPRT   ATYPE   IDMAT IDVAMAT IDTHMAT  IDPMATIDNUMPAR
PART  /        2   SOLID       1       0       0       0       0
NAME Composite_Part
END_PART
$
$#         IDMAT   MATYP             RHO   ISINT    ISHG  ISTRAT   IFROZ
MATER /        1      30          1.55e-6      0       0       1       0
$# BLANK                                                     QVM THERMAL   IDMPD
                                                              1.       0       0
NAME Laminate_Mat
$#       E   SIGMA_Y       NUE
      65.0CURVE            0.3
$
$#         IDPLY    ITYP             RHO FAILINP                     KSI
PLY   /        3       9          1549.2       0
NAME Ply_3
$#   E11RB     E22RB     E33RB
4.83384E104.83384E103.094295E9
$
NODE  /        1             0.0             0.0             0.0
NODE  /        2             1.0             0.0             0.0
SHELL /        1       2       1       2       2       1
ENDDATA
"""
    p = tmp_path / "test_model.pc"
    p.write_text(content, encoding="utf-8")
    return p


def build_erfh5_file(
    path: Path,
    root_name: str = "post",
    zoned: bool = True,
    states: dict[str, dict[str, dict[str, np.ndarray]]] | None = None,
    state_times: dict[str, float] | None = None,
    constant_fields: dict[str, dict[str, np.ndarray]] | None = None,
    part_titles: list[tuple[int, str]] | None = None,
) -> Path:
    """Create a synthetic ERF-HDF5 file supporting both zoned and flat erfblock layouts."""
    with h5py.File(path, "w") as h5:
        root = h5.create_group(root_name)
        const = root.create_group("constant")
        c_er = const.create_group("entityresults")
        coords = np.array(
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]],
            dtype=np.float32,
        )
        node_ids = np.array([101, 102, 103, 104], dtype=np.int32)
        node_grp = c_er.create_group("NODE")
        coord_grp = node_grp.create_group("COORDINATE")
        eb = coord_grp.create_group("ZONE1_set0/erfblock" if zoned else "erfblock")
        eb.create_dataset("res", data=coords)
        eb.create_dataset("entid", data=node_ids)

        if constant_fields:
            for et, fields in constant_fields.items():
                et_g = c_er.require_group(et)
                for fn, arr in fields.items():
                    fg = et_g.create_group(fn)
                    feb = fg.create_group("ZONE1_set0/erfblock" if zoned else "erfblock")
                    feb.create_dataset("res", data=arr)
                    feb.create_dataset("entid", data=np.arange(1, arr.shape[0] + 1, dtype=np.int32))

        if part_titles:
            p_eb = const.create_group("parts/PART/erfblock")
            p_eb.create_dataset("pid", data=np.array([p[0] for p in part_titles], dtype=np.int32))
            p_eb.create_dataset(
                "title",
                data=np.array([p[1].encode("utf-8") for p in part_titles], dtype="S64"),
            )

        ss = root.create_group("singlestate")
        states = states or {}
        state_times = state_times or {}
        for sname, entities in states.items():
            sgrp = ss.create_group(sname)
            t_val = state_times.get(sname)
            if not zoned and t_val is not None:
                sgrp.attrs["time"] = float(t_val)
            er = sgrp.create_group("entityresults")
            for et, fdict in entities.items():
                et_grp = er.create_group(et)
                for fn, arr in fdict.items():
                    f_grp = et_grp.create_group(fn)
                    feb = f_grp.create_group("ZONE1_set1/erfblock" if zoned else "erfblock")
                    feb.create_dataset("res", data=arr)
                    feb.create_dataset("entid", data=np.arange(1, arr.shape[0] + 1, dtype=np.int32))
                    if zoned and t_val is not None:
                        feb.create_dataset("indexval", data=np.array([t_val], dtype=np.float32))
    return path
