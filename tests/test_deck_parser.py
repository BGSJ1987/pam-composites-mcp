"""Tests for .pc deck parsing, fixed-width editing, and RTM/ORI parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from pam_composites_mcp.deck_parser import (
    get_pc_card,
    inspect_pc_deck,
    inspect_rtm_parameters,
    update_pc_parameter,
    update_rtm_parameter,
)


def test_inspect_pc_deck_extracts_directives_parts_materials_and_plies(
    sample_pc_file: Path,
) -> None:
    info = inspect_pc_deck(str(sample_pc_file), include_cards=False)
    assert info["header_directives"]["SOLVER"] == "CRASH"
    assert info["header_directives"]["TITLE"] == "Composite Test Case"
    assert info["mesh_counts"] == {"NODE": 2, "SHELL": 1}

    assert len(info["parts"]) == 1
    part = info["parts"][0]
    assert part["id"] == "2"
    assert part["fields"]["IDMAT"] == "1"
    assert part["fields"]["IDPMAT"] == "0"
    assert part["fields"]["IDNUMPAR"] == "0"

    assert len(info["materials"]) == 1
    mat = info["materials"][0]
    assert mat["id"] == "1"
    assert mat["type"] == "30"
    assert mat["fields"]["E"] == "65.0"
    assert mat["fields"]["SIGMA_Y"] == "CURVE"
    assert mat["fields"]["NUE"] == "0.3"

    assert len(info["composites_cards"]) == 1
    assert info["composites_cards"][0]["keyword"] == "PLY"
    assert info["composites_cards"][0]["id"] == "3"


def test_get_pc_card_and_update_pc_parameter_fixed_width_and_options(sample_pc_file: Path) -> None:
    # 1. Update block card scalar option in-place with backup
    res1 = update_pc_parameter(
        str(sample_pc_file),
        target_keyword="RUNEND",
        parameter_name="TIME",
        new_value=25.0,
    )
    assert Path(res1["backup_path"]).is_file()
    assert "- TIME        10.0" in res1["diff"]
    assert "+ TIME        25.0" in res1["diff"]

    # 2. Edit `$#`-aligned column adjacent to `CURVE` without shifting neighbors
    out2 = sample_pc_file.parent / "modified.pc"
    res2 = update_pc_parameter(
        str(sample_pc_file),
        target_keyword="MATER",
        card_id="1",
        parameter_name="E",
        new_value="72.5",
        output_path=str(out2),
    )
    assert res2["old_value"] == "65.0"
    card = get_pc_card(str(out2), "MATER", card_id="1")["matches"][0]
    assert card["fields"]["E"] == "72.5"
    assert card["fields"]["SIGMA_Y"] == "CURVE"
    assert card["fields"]["NUE"] == "0.3"

    # 3. Overflowing fixed-width column must raise ValueError instead of corrupting neighbors
    with pytest.raises(ValueError, match="exceeds fixed column width"):
        update_pc_parameter(
            str(sample_pc_file),
            target_keyword="MATER",
            card_id="1",
            parameter_name="E",
            new_value="123456789012345",
            output_path=str(out2),
        )


def test_inspect_and_update_rtm_parameters_and_ori(tmp_path: Path) -> None:
    pdat = tmp_path / "casep.dat"
    pdat.write_text(
        "COM ** None **\nFLOW 1\nDT 1 1.00000e-04 # timestep\nENDFILL 0.9980\n",
        encoding="utf-8",
    )
    parsed = inspect_rtm_parameters(str(pdat))
    assert parsed["format"] == "rtm_ascii"
    assert parsed["parameter_count"] == 4

    upd = update_rtm_parameter(str(pdat), "ENDFILL", "0.9995")
    assert upd["old_value"] == "0.9980"
    assert Path(upd["backup_path"]).is_file()
    assert "0.9995" in pdat.read_text(encoding="utf-8")

    # Binary `.rtm` must not crash
    bin_rtm = tmp_path / "case.rtm"
    bin_rtm.write_bytes(b"\x00\x01\x02\x03BINARYDATA\x00\xff")
    bin_info = inspect_rtm_parameters(str(bin_rtm))
    assert bin_info["format"] == "binary"
    assert bin_info["is_editable_ascii"] is False

    # `.ori` orientation check
    ori = tmp_path / "fibers.ori"
    ori.write_text(
        "# Orientation file\n"
        "SOLID / 1 1.0 0.0 0.0 0.0 1.0 0.0\n"
        "SOLID / 2 0.0 1.0 0.0 0.0 0.0 1.0\n",
        encoding="utf-8",
    )
    ori_info = inspect_rtm_parameters(str(ori))
    assert ori_info["format"] == "ori_ascii"
    assert ori_info["orientation_entry_count"] == 2
    assert ori_info["element_types"] == {"SOLID": 2}
    assert ori_info["non_unit_vector_count"] == 0
    assert ori_info["max_orthogonality_dot"] == 0.0


def test_real_installed_pc_example_if_present() -> None:
    real_pc = Path(
        r"C:\Program Files\ESI Group\Visual-Environment\18.0\Windows-x64"
        r"\Tools\VPSolver\users\examples\EXP_mat185_0.pc"
    )
    if not real_pc.is_file():
        pytest.skip("ESI Visual-Environment example .pc not present on this host")
    info = inspect_pc_deck(str(real_pc), include_cards=False)
    assert info["header_directives"]["SOLVER"] == "CRASH"
    assert info["mesh_counts"]["NODE"] > 0
    assert len(info["materials"]) == 1
    assert info["materials"][0]["fields"]["RHO"] == "7.85E-6"
