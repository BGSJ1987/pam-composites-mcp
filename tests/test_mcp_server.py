"""End-to-end stdio MCP protocol tests spawning the real pam-composites-mcp server."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from tests.conftest import build_erfh5_file


@pytest.mark.asyncio
async def test_mcp_stdio_roundtrip(tmp_path: Path, sample_pc_file: Path) -> None:
    erfh5_path = build_erfh5_file(
        tmp_path / "rtm_RESULT.erfh5",
        states={"state000001": {"NODE": {"CURE": np.array([0.92, 0.96], dtype=np.float32)}}},
        state_times={"state000001": 120.0},
    )

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "pam_composites_mcp"],
        env={
            "PAM_MCP_IPC_DIR": str(tmp_path / "ipc"),
            "PAM_MCP_DATA_DIR": str(tmp_path / "data"),
            "HDF5_USE_FILE_LOCKING": "FALSE",
        },
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            init_res = await session.initialize()
            server_info = getattr(init_res, "server_info", None) or getattr(init_res, "serverInfo")
            assert server_info.name == "pam-composites-mcp"

            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            assert len(tool_names) == 24
            assert {
                "check_environment",
                "inspect_pc_deck",
                "submit_pam_rtm_job",
                "ve_live_ping",
                "inspect_erfh5",
                "analyze_composites_results",
            } <= tool_names

            resources_res = await session.list_resources()
            res_uris = {str(r.uri) for r in resources_res.resources}
            assert res_uris == {
                "pam://environment",
                "pam://ve-bridge-script",
                "pam://docs/cli-reference",
            }

            prompts_res = await session.list_prompts()
            prompt_names = {p.name for p in prompts_res.prompts}
            assert prompt_names == {
                "rtm_filling_diagnosis",
                "form_wrinkling_check",
                "distortion_springin_review",
            }

            env_call = await session.call_tool("check_environment", {})
            assert not getattr(env_call, "is_error", getattr(env_call, "isError", False))
            env_data = json.loads(env_call.content[0].text)
            assert "available_modules" in env_data

            pc_call = await session.call_tool(
                "inspect_pc_deck", {"file_path": str(sample_pc_file), "include_cards": False}
            )
            assert not getattr(pc_call, "is_error", getattr(pc_call, "isError", False))
            pc_data = json.loads(pc_call.content[0].text)
            assert pc_data["mesh_counts"] == {"NODE": 2, "SHELL": 1}

            h5_call = await session.call_tool(
                "inspect_erfh5", {"file_path": str(erfh5_path)}
            )
            assert not getattr(h5_call, "is_error", getattr(h5_call, "isError", False))
            h5_data = json.loads(h5_call.content[0].text)
            assert h5_data["state_count"] == 1
            assert h5_data["states"][0]["time"] == 120.0

            cli_doc = await session.read_resource("pam://docs/cli-reference")
            assert "pamcmxdmp.bat" in cli_doc.contents[0].text

            prompt_res = await session.get_prompt(
                "rtm_filling_diagnosis", {"case_directory": str(tmp_path)}
            )
            assert len(prompt_res.messages) >= 1
