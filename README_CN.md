# pam-composites-mcp

[English Documentation](README.md)

面向 **ESI PAM-COMPOSITES**（含 **PAM-RTM**、**PAM-FORM**、**PAM-DISTORTION**）与 **Visual-Environment** 的开源 **Model Context Protocol (MCP)** 服务器，支持 AI 助手开展复合材料工艺输入卡解析与安全改参、无头批处理求解提交与监控、Visual-Environment 会话自动化以及 ERF-HDF5（`.erfh5`）工程结果分析。

---

## 核心架构

`pam-composites-mcp` 采用**四通道混合架构**，兼顾批处理效率、GUI 交互与免许可证离线后处理：

1. **环境发现与工作区扫描 (`config.py`)**
   - 自动识别本地 `Visual-Environment` 与 `PAM-COMPOSITES` 安装目录（支持 `PAM_COMPOSITES_HOME` 与 `VISUAL_ENVIRONMENT_HOME` 环境变量覆盖）。
   - 按算例前缀聚合 `.vdb`、`.pc`、`.ori`、`.rtm`、`*p.dat`、`.erfh5`、`.mtr`、`_status.txt` 及日志，自动归并 MPI 分核日志（`CPU*.out`）。
2. **输入卡解析与参数化编辑 (`deck_parser.py`)**
   - 精确解析 PAM `.pc` 卡片（`$#` 定宽列头、`MATER`、`PART`、`PLY`、`LAYER`、`STAGE`、`RUNEND`、`TCTRL`、`OCTRL`、`HEAT`、`CKCTRL`、`PICIMP` 等）。
   - 流式解析大体积 `.ori` 纤维取向文件（统计单元类型、向量归一化误差及正交性）。
   - 安全修改 ASCII `*p.dat` / `.dat` 参数文件与 `.pc` 参数，自动生成 `.bak` 备份并返回 Unified Diff。
3. **无头求解器调度与作业监控 (`solver_runner.py`)**
   - 异步调用 `pamcmxdmp.bat -rtm`（PAM-RTM）、`pamform.bat`/`pamformdp.bat`（PAM-FORM）及 `pamdistortion.bat`（PAM-DISTORTION），支持 `dry_run` 命令预览、持久化作业表（`jobs.json`）、日志/状态文件诊断及 PAM-CSM `signal` 文件优雅停机。
4. **Visual-Environment 批处理与实时会话桥接 (`ve_bridge.py`, `ve_live_bridge.py`)**
   - **无头批处理**：调用 `VEBatch.bat -activeconfig Trade:CompositesandPlastics -activeapp ... -sessionrun ... -exit`。
   - **实时会话桥接**：严格兼容内置 Python 3.8 的插件 `ve_live_bridge.py`，在 Windows 下基于 `SetTimer` 于 VE 主 UI 线程处理原子文件 IPC 请求，支持状态探活、模型/铺层查询、执行 `VCmd`/`VistaDb` 脚本及视口截图导出。
5. **ERF-HDF5 离线结果解析与工程分析 (`erfh5_reader.py`)**
   - 通过 `h5py`（自动设置 `HDF5_USE_FILE_LOCKING=FALSE`）免 GUI 许可证直接读取 `.erfh5`，兼容 `ZONE1_set0/erfblock/res` 层级、`/post` 与 `/CSMIMPL` 根节点及 `indexval` 仿真时间，提供充模/干斑、固化度、纤维剪切角、残余应力与翘曲位移统计及 CSV 导出。

---

## 环境要求与安装

- Python `>= 3.10`（运行 MCP Server）
- 本地已安装 **ESI PAM-COMPOSITES** 与 **Visual-Environment**（仅离线解析 `.pc`/`.erfh5` 或运行单元测试时无需本地安装）

```bash
git clone https://github.com/BGSJ1987/pam-composites-mcp.git
cd pam-composites-mcp
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
```

---

## 客户端配置示例

在支持 MCP 的客户端配置中加入以下条目（详见 [`examples/mcp_config.json`](examples/mcp_config.json)）：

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

---

## 启动 Visual-Environment 实时桥接

1. 打开 Visual-Environment（或 `VisualRTM` / `VisualFORM` / `VisualDistortion`），也可直接运行 [`examples/start_ve_bridge.bat`](examples/start_ve_bridge.bat)。
2. 手动加载或重载脚本时，在 Visual-RTM / Visual-Environment 18.0 中通过 **Home Page → Execute Session**（或 **File → Execute Session**）选择 `src/pam_composites_mcp/ve_plugin/ve_live_bridge.py`。
3. 在 MCP 客户端调用 `ve_live_ping` 验证会话连通性。

### 运行环境与兼容性说明（基于 VE 18.0 实测）

- **Windows Job Object / Agent 守护启动**：在受 Job Object 托管的命令行环境中启动交互界面时，应设置 `HOST_BATCH=1` 并以常驻后台任务运行 `Windows-x64\VisualEnvironment.bat`（参数示例：`-activeconfig Trade:CompositesandPlastics -activeapp VisualRTM -sessionrun <ve_live_bridge.py> -consolelog <log_file>`，**不要**传 `-nodisplay` 或 `-exit`），使 `VisualEnv.bat` 执行 `start /WAIT`，防止母进程退出时误杀 `VisualEnv.exe`。
- **`vestr.py` 兼容性（`ve_live_execute_python`）**：Visual-Environment 18.0 内置 `vestr.py` 会将 Python 内置 `str` 替换为函数 `ve_str`、将 `isinstance` 替换为 `veisinstance`。`ve_live_bridge.py` 已通过 `_PY_STR = type("")` 与重载前 Win32 `KillTimer` 清理规避该问题；向 `ve_live_execute_python` 提交自定义脚本时，也应使用 `type("")` 替代 `str` 进行类型判断与转换。

---

## Visual-Mesh 脚本与批处理网格划分

当本地具备 `VISUAL_MESH` 授权时，可通过 `ve_live_execute_python`（实时 GUI）或 `ve_run_batch_script`（无头批处理）调用软件内置网格功能：

- **Python 3.8 原生接口**：通过 `VExpMngr.LoadFile` 导入几何；调用 `VCmd.Activate(..., "VMeshModeler.VmmICommandGui", "TopologyMesh")`（`StitchNodes`、`BatchMeshAllFaces`）生成 2D 面网格（`Tria`/`Quad`/`Mixed`，一阶/二阶）；调用 `VMeshMdlr` 生成体网格（`Tetra`/`Penta`/`Hexa`）。
- **批处理命令行开关**：支持 `-batch_mesh`、`-param_file`、`-elem_qual_file`、`-tetra_mesh`。
- **适用边界**：优先使用中性格式（STEP `.stp`/`.step`、IGES `.igs`/`.iges`、STL `.stl`）并放置于纯英文路径（专有 CAD 格式依赖独立转换器许可）；存在严重破面缺陷的几何或全结构化多块六面体网格通常需先清理几何或交互切分拓扑。

---

## 工具列表（共 24 个工具、3 个资源、3 个 Prompt）

- **A. 环境与发现（3）**：`check_environment`、`list_workspace_models`、`get_ve_bridge_setup`
- **B. 输入卡与参数编辑（5）**：`inspect_pc_deck`、`get_pc_card`、`update_pc_parameter`、`inspect_rtm_parameters`、`update_rtm_parameter`
- **C. 求解器作业管理（6）**：`submit_pam_rtm_job`、`submit_pam_form_job`、`submit_pam_distortion_job`、`list_jobs`、`get_job_status`、`stop_job`
- **D. Visual-Environment 自动化（6）**：`ve_run_batch_script`、`ve_live_ping`、`ve_live_get_model_info`、`ve_live_execute_python`、`ve_live_export_screenshot`、`ve_generate_parameter_script`
- **E. ERF-HDF5 后处理分析（4）**：`inspect_erfh5`、`extract_erfh5_field_stats`、`analyze_composites_results`、`export_erfh5_field_csv`
- **Resources（3）**：`pam://environment`、`pam://ve-bridge-script`、`pam://docs/cli-reference`
- **Prompts（3）**：`rtm_filling_diagnosis`、`form_wrinkling_check`、`distortion_springin_review`

---

## 测试与开发

```bash
ruff check src tests
pytest -v
```

## 开源协议

MIT License — 详见 [`LICENSE`](LICENSE)。
