"""Tests for ERF-HDF5 result inspection, composites analytics, and CSV export."""

from __future__ import annotations

import csv
from pathlib import Path

import h5py
import numpy as np
import pytest

from pam_composites_mcp.erfh5_reader import (
    analyze_composites_results,
    export_erfh5_field_csv,
    extract_erfh5_field_stats,
    inspect_erfh5,
)
from tests.conftest import build_erfh5_file


def test_erfh5_rtm_zoned_layout_inspection_and_analytics(tmp_path: Path) -> None:
    erfh5 = build_erfh5_file(
        tmp_path / "rtm_RESULT.erfh5",
        root_name="post",
        zoned=True,
        part_titles=[(1, "Composite_Shell"), (2, "Core")],
        constant_fields={
            "SOLID": {"FIBER_FRACTION": np.array([[0.6], [0.6], [0.62]], dtype=np.float32)}
        },
        states={
            "state000000000001": {
                "NODE": {
                    "FILLING_FACTOR": np.array([[0.5], [1.0], [0.2], [1.0]], dtype=np.float32),
                    "CURE": np.array([[0.1], [0.2], [0.1], [0.2]], dtype=np.float32),
                }
            },
            "state000000000002": {
                "NODE": {
                    "FILLING_FACTOR": np.array([[1.0], [1.0], [0.8], [1.0]], dtype=np.float32),
                    "CURE": np.array([[0.90], [0.95], [0.88], [0.80]], dtype=np.float32),
                    "TEMPERATURE": np.array([[390.0], [395.0], [388.0], [380.0]], dtype=np.float32),
                }
            },
        },
        state_times={"state000000000001": 10.0, "state000000000002": 18100.0},
    )

    meta = inspect_erfh5(str(erfh5))
    assert meta["state_count"] == 2
    assert meta["states"][-1]["time"] == 18100.0
    assert meta["constant"]["parts"] == [
        {"pid": 1, "title": "Composite_Shell"},
        {"pid": 2, "title": "Core"},
    ]

    analysis = analyze_composites_results(
        str(erfh5), dry_spot_threshold=0.95, cure_target=0.85
    )
    assert analysis["detected_module"] == "pam_rtm"
    assert analysis["time"] == 18100.0
    assert analysis["metrics"]["filling"]["dry_spot_entity_count"] == 1
    assert analysis["metrics"]["filling"]["dry_spot_fraction"] == pytest.approx(0.25)
    assert analysis["metrics"]["cure"]["cured_fraction"] == pytest.approx(0.75)
    assert analysis["metrics"]["fiber_fraction"]["mean"] == pytest.approx(0.6066667, rel=1e-4)


def test_erfh5_form_flat_layout_shear_analysis(tmp_path: Path) -> None:
    erfh5 = build_erfh5_file(
        tmp_path / "form_RESULT.erfh5",
        root_name="post",
        zoned=False,
        states={
            "state000001": {
                "SHELL": {
                    "SHEAR_ANGLE": np.array([-50.0, 20.0, 48.0, 10.0], dtype=np.float32),
                    "THICKNESS": np.array([1.9, 2.0, 2.1, 2.0], dtype=np.float32),
                }
            }
        },
        state_times={"state000001": 1.0},
    )

    analysis = analyze_composites_results(str(erfh5), shear_angle_limit_deg=45.0)
    assert analysis["detected_module"] == "pam_form"
    shear = analysis["metrics"]["shear_angle_deg"]
    assert shear["max_abs_shear_deg"] == pytest.approx(50.0)
    assert shear["exceed_limit_count"] == 2
    assert shear["exceed_limit_fraction"] == pytest.approx(0.5)


def test_erfh5_distortion_csmimpl_root_vector_stats_and_csv_export(tmp_path: Path) -> None:
    disp = np.array(
        [[0.0, 0.0, 0.0], [3.0, 4.0, 0.0], [0.0, 0.0, 1.0], [0.0, 2.0, 0.0]],
        dtype=np.float32,
    )
    erfh5 = build_erfh5_file(
        tmp_path / "dist-STAGE2_RESULT.erfh5",
        root_name="CSMIMPL",
        zoned=True,
        states={
            "state000000000002": {
                "NODE": {
                    "Translational_Displacement": disp,
                    "Degree_cure": np.array([[0.99], [0.99], [0.99], [0.99]], dtype=np.float32),
                },
                "SOLID": {
                    "Stress3D": np.array([[1e6, 0, 0, 0, 0, 0]], dtype=np.float32),
                },
            }
        },
        state_times={"state000000000002": 18200.0},
    )

    analysis = analyze_composites_results(str(erfh5))
    assert analysis["detected_module"] == "pam_distortion"
    assert analysis["metrics"]["displacement"]["max_magnitude"] == pytest.approx(5.0)

    stats = extract_erfh5_field_stats(str(erfh5), "Translational_Displacement", threshold=1.5)
    assert stats["is_vector"] is True
    assert stats["magnitude_stats"]["threshold_count"] == 2

    out_csv = tmp_path / "disp.csv"
    exp = export_erfh5_field_csv(
        str(erfh5),
        "Translational_Displacement",
        str(out_csv),
        include_coordinates=True,
    )
    assert exp["row_count"] == 4
    assert exp["included_coordinates"] is True
    with open(out_csv, "r", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == [
        "entity_id",
        "x",
        "y",
        "z",
        "Translational_Displacement_0",
        "Translational_Displacement_1",
        "Translational_Displacement_2",
        "Translational_Displacement_mag",
    ]
    assert float(rows[2][-1]) == pytest.approx(5.0)


def test_erfh5_missing_field_error(tmp_path: Path) -> None:
    erfh5 = build_erfh5_file(
        tmp_path / "simple.erfh5",
        states={"state000001": {"NODE": {"TEMP": np.array([300.0], dtype=np.float32)}}},
    )
    with pytest.raises(KeyError, match="Available fields"):
        extract_erfh5_field_stats(str(erfh5), "NON_EXISTENT")
    assert isinstance(h5py.version.version, str)
