"""ERF-HDF5 (.erfh5) result file reader and composites engineering analytics."""

from __future__ import annotations

import csv
import math
import os
import re
from pathlib import Path
from typing import Any

# Disable HDF5 file locking before importing/opening h5py to avoid Windows/network share errors.
os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

import h5py  # noqa: E402
import numpy as np  # noqa: E402

_METADATA_DATASET_NAMES = {
    "entid",
    "fidglob",
    "indexident",
    "indexval",
    "idele",
    "pid",
    "uid",
    "ic",
    "cnt",
    "offs",
    "iparam",
    "fparam",
}


def _decode_attr(val: Any) -> Any:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").rstrip("\x00").strip()
    if isinstance(val, np.ndarray):
        if val.size == 1:
            return _decode_attr(val.item())
        return [_decode_attr(v) for v in val.tolist()]
    if isinstance(val, (np.integer, np.floating)):
        return val.item()
    return val


def _natural_state_key(name: str) -> tuple[int, str]:
    m = re.search(r"(\d+)$", name)
    return (int(m.group(1)) if m else -1, name)


def _find_post_group(h5: h5py.File) -> h5py.Group:
    for preferred in ("post", "CSMIMPL", "CATCSM", "CSMEXPL"):
        if preferred in h5 and isinstance(h5[preferred], h5py.Group):
            grp = h5[preferred]
            if "constant" in grp or "singlestate" in grp:
                return grp
    if "constant" in h5 or "singlestate" in h5:
        return h5
    for key in h5.keys():
        obj = h5[key]
        if isinstance(obj, h5py.Group) and ("constant" in obj or "singlestate" in obj):
            return obj
    raise KeyError(
        f"Could not find ERF post group ('/post', '/CSMIMPL', etc.) in file. "
        f"Top-level keys: {list(h5.keys())}"
    )


def _read_dataset_array(ds: h5py.Dataset) -> np.ndarray:
    try:
        return np.asarray(ds)
    except OSError as exc:
        raise RuntimeError(
            f"Cannot read HDF5 dataset '{ds.name}' (possibly uses an unsupported HDF5 "
            f"compression plugin/filter): {exc}. Try reading the companion '*_RESULT.erfh5' "
            "file or converting with Visual-Environment ERFConverter.cmd."
        ) from exc


def _extract_state_time(state_grp: h5py.Group) -> float | None:
    for key in ("time", "TIME", "Time", "step_time", "value"):
        if key in state_grp.attrs:
            try:
                return float(_decode_attr(state_grp.attrs[key]))
            except (TypeError, ValueError):
                pass

    for sub_name in ("time", "TIME", "simulation_time", "header"):
        if sub_name in state_grp:
            obj = state_grp[sub_name]
            if isinstance(obj, h5py.Dataset) and obj.size >= 1:
                try:
                    return float(_read_dataset_array(obj).flat[0])
                except (TypeError, ValueError, RuntimeError):
                    pass
            elif isinstance(obj, h5py.Group):
                for attr_k in ("time", "TIME", "value"):
                    if attr_k in obj.attrs:
                        try:
                            return float(_decode_attr(obj.attrs[attr_k]))
                        except (TypeError, ValueError):
                            pass

    # Real ESI ERF-HDF5 files store state simulation time in
    # `entityresults/<ENTITY>/<FIELD>/<ZONE>/erfblock/indexval`
    er = state_grp.get("entityresults")
    if isinstance(er, h5py.Group):
        for et in er.keys():
            et_grp = er[et]
            if not isinstance(et_grp, h5py.Group):
                continue
            for fn in et_grp.keys():
                f_grp = et_grp[fn]
                if not isinstance(f_grp, h5py.Group):
                    continue
                check_groups: list[h5py.Group] = []
                if "erfblock" in f_grp and isinstance(f_grp["erfblock"], h5py.Group):
                    check_groups.append(f_grp["erfblock"])
                for child_name in f_grp.keys():
                    child = f_grp[child_name]
                    if isinstance(child, h5py.Group):
                        if "erfblock" in child and isinstance(child["erfblock"], h5py.Group):
                            check_groups.append(child["erfblock"])
                        check_groups.append(child)
                for cg in check_groups:
                    if "indexval" in cg and isinstance(cg["indexval"], h5py.Dataset):
                        ds = cg["indexval"]
                        if ds.size >= 1:
                            try:
                                return float(np.asarray(ds).flat[0])
                            except (TypeError, ValueError, OSError):
                                pass
    return None


def _resolve_field_datasets(
    field_grp: h5py.Group | h5py.Dataset,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Extract numeric result array and optional entity IDs from an ERF-HDF5 field node."""
    if isinstance(field_grp, h5py.Dataset):
        return _read_dataset_array(field_grp), None

    # Standard ESI ERF-HDF5 layouts:
    # 1. <field>/erfblock/{res, entid}
    # 2. <field>/<ZONE_OR_LAYER>/erfblock/{res, entid}
    # 3. <field>/<ZONE_OR_LAYER>/{res, entid}
    candidates: list[h5py.Group] = []
    if "erfblock" in field_grp and isinstance(field_grp["erfblock"], h5py.Group):
        candidates.append(field_grp["erfblock"])

    for child_name in sorted(field_grp.keys()):
        if child_name == "erfblock":
            continue
        child = field_grp[child_name]
        if isinstance(child, h5py.Group):
            if "erfblock" in child and isinstance(child["erfblock"], h5py.Group):
                candidates.append(child["erfblock"])
            candidates.append(child)

    candidates.append(field_grp)

    res_chunks: list[np.ndarray] = []
    id_chunks: list[np.ndarray] = []
    seen_groups: set[str] = set()

    for grp in candidates:
        if grp.name in seen_groups:
            continue
        seen_groups.add(grp.name)
        res_ds = None
        for key in ("res", "values", "data", "indexeval", "RES"):
            if key in grp and isinstance(grp[key], h5py.Dataset):
                res_ds = grp[key]
                break
        if res_ds is not None:
            arr = _read_dataset_array(res_ds)
            res_chunks.append(arr)
            id_ds = None
            for id_key in ("entid", "indexident", "ids", "ENTID"):
                if id_key in grp and isinstance(grp[id_key], h5py.Dataset):
                    id_ds = grp[id_key]
                    break
            if id_ds is not None:
                id_chunks.append(_read_dataset_array(id_ds).reshape(-1))

    if res_chunks:
        res_arr = res_chunks[0] if len(res_chunks) == 1 else np.concatenate(res_chunks, axis=0)
        if id_chunks and len(id_chunks) == len(res_chunks):
            ent_ids = id_chunks[0] if len(id_chunks) == 1 else np.concatenate(id_chunks, axis=0)
        else:
            ent_ids = None
        return res_arr, ent_ids

    # Fallback: first numeric dataset excluding known metadata/ID arrays
    found_ds: h5py.Dataset | None = None

    def _visitor(name: str, obj: Any) -> None:
        nonlocal found_ds
        if found_ds is not None or not isinstance(obj, h5py.Dataset):
            return
        leaf = name.rsplit("/", 1)[-1].lower()
        if leaf in _METADATA_DATASET_NAMES:
            return
        if np.issubdtype(obj.dtype, np.number):
            found_ds = obj

    field_grp.visititems(_visitor)
    if found_ds is not None:
        return _read_dataset_array(found_ds), None

    raise KeyError(f"No numeric result dataset found under '{field_grp.name}'.")


def _extract_constant_mesh_summary(post_grp: h5py.Group) -> dict[str, Any]:
    summary: dict[str, Any] = {"present": False, "entities": {}, "parts": []}
    if "constant" not in post_grp or not isinstance(post_grp["constant"], h5py.Group):
        return summary

    const = post_grp["constant"]
    summary["present"] = True

    er_root = const.get("entityresults")
    if isinstance(er_root, h5py.Group):
        for ent_type in sorted(er_root.keys()):
            ent_grp = er_root[ent_type]
            if not isinstance(ent_grp, h5py.Group):
                continue
            ent_info: dict[str, Any] = {"fields": sorted(ent_grp.keys())}
            if "COORDINATE" in ent_grp:
                try:
                    coords, _ = _resolve_field_datasets(ent_grp["COORDINATE"])
                    ent_info["count"] = int(coords.shape[0])
                except Exception:
                    pass
            elif ent_info["fields"]:
                try:
                    first_arr, _ = _resolve_field_datasets(ent_grp[ent_info["fields"][0]])
                    ent_info["count"] = int(first_arr.shape[0])
                except Exception:
                    pass
            summary["entities"][ent_type] = ent_info

    conn_root = const.get("connectivities")
    if isinstance(conn_root, h5py.Group):
        conn_counts: dict[str, int] = {}
        for elem_type in sorted(conn_root.keys()):
            elem_grp = conn_root[elem_type]
            if not isinstance(elem_grp, h5py.Group):
                continue
            eb = elem_grp.get("erfblock")
            target = eb if isinstance(eb, h5py.Group) else elem_grp
            for ds_key in ("ic", "idele", "pid"):
                if ds_key in target and isinstance(target[ds_key], h5py.Dataset):
                    conn_counts[elem_type] = int(target[ds_key].shape[0])
                    break
        if conn_counts:
            summary["connectivities"] = conn_counts

    parts_root = const.get("parts")
    if isinstance(parts_root, h5py.Group):
        parts_list: list[dict[str, Any]] = []
        part_grp = parts_root.get("PART")
        if isinstance(part_grp, h5py.Group):
            eb = part_grp.get("erfblock")
            target = eb if isinstance(eb, h5py.Group) else part_grp
            titles_ds = target.get("title")
            pids_ds = target.get("pid")
            if isinstance(titles_ds, h5py.Dataset):
                titles = np.asarray(titles_ds).tolist()
                pids = np.asarray(pids_ds).tolist() if isinstance(pids_ds, h5py.Dataset) else []
                for idx, raw_t in enumerate(titles):
                    parts_list.append(
                        {
                            "pid": int(pids[idx]) if idx < len(pids) else idx + 1,
                            "title": _decode_attr(raw_t),
                        }
                    )
        summary["parts"] = parts_list

    return summary


def _list_state_fields(state_grp: h5py.Group) -> dict[str, list[str]]:
    fields_by_entity: dict[str, list[str]] = {}
    er = state_grp.get("entityresults")
    if not isinstance(er, h5py.Group):
        return fields_by_entity
    for ent_type in sorted(er.keys()):
        ent_grp = er[ent_type]
        if isinstance(ent_grp, h5py.Group):
            fields_by_entity[ent_type] = sorted(ent_grp.keys())
    return fields_by_entity


def inspect_erfh5(file_path: str) -> dict[str, Any]:
    """Inspect `.erfh5` metadata, mesh entities, transient states, and available fields."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"ERF-HDF5 file not found: {path}")

    with h5py.File(path, "r") as h5:
        post = _find_post_group(h5)
        mesh_summary = _extract_constant_mesh_summary(post)

        states_info: list[dict[str, Any]] = []
        all_fields: dict[str, set[str]] = {}
        ss = post.get("singlestate")
        if isinstance(ss, h5py.Group):
            state_names = sorted(ss.keys(), key=_natural_state_key)
            for idx, sname in enumerate(state_names):
                sgrp = ss[sname]
                if not isinstance(sgrp, h5py.Group):
                    continue
                s_fields = _list_state_fields(sgrp)
                for et, flist in s_fields.items():
                    all_fields.setdefault(et, set()).update(flist)
                states_info.append(
                    {
                        "index": idx,
                        "name": sname,
                        "time": _extract_state_time(sgrp),
                        "entities": s_fields,
                    }
                )

    return {
        "file_path": str(path),
        "size_bytes": path.stat().st_size,
        "constant": mesh_summary,
        "state_count": len(states_info),
        "states": states_info,
        "fields_by_entity": {k: sorted(v) for k, v in sorted(all_fields.items())},
    }


def _resolve_state_group(post: h5py.Group, state: str | int) -> tuple[str, h5py.Group]:
    ss = post.get("singlestate")
    if not isinstance(ss, h5py.Group):
        raise KeyError("ERF-HDF5 file does not contain 'singlestate'.")
    state_names = sorted(ss.keys(), key=_natural_state_key)
    if not state_names:
        raise KeyError("No states found under 'singlestate'.")

    if isinstance(state, int):
        idx = state if state >= 0 else len(state_names) + state
        if idx < 0 or idx >= len(state_names):
            raise IndexError(f"State index {state} out of range (0..{len(state_names) - 1}).")
        name = state_names[idx]
        return name, ss[name]

    s = str(state).strip()
    lower = s.lower()
    if lower == "first":
        name = state_names[0]
        return name, ss[name]
    if lower == "last":
        name = state_names[-1]
        return name, ss[name]
    if s in ss:
        return s, ss[s]
    if re.match(r"^-?\d+$", s):
        idx = int(s)
        if idx < 0:
            idx = len(state_names) + idx
        if 0 <= idx < len(state_names):
            name = state_names[idx]
            return name, ss[name]
        if int(s) == len(state_names) and len(state_names) > 0:
            name = state_names[-1]
            return name, ss[name]

    raise KeyError(f"State {state!r} not found. Available states: {state_names}")


def _resolve_field_in_state(
    state_grp: h5py.Group, field_name: str, entity_type: str | None = None
) -> tuple[str, str, h5py.Group | h5py.Dataset]:
    er = state_grp.get("entityresults")
    if not isinstance(er, h5py.Group):
        raise KeyError(f"No 'entityresults' group in state '{state_grp.name}'.")

    entities = [entity_type] if entity_type else sorted(er.keys())
    available: dict[str, list[str]] = {}
    target_lower = field_name.strip().lower()

    # Pass 1: exact (case-insensitive) match
    for et in entities:
        if et not in er or not isinstance(er[et], h5py.Group):
            continue
        ent_grp = er[et]
        available[et] = sorted(ent_grp.keys())
        for fname in available[et]:
            if fname.lower() == target_lower:
                return et, fname, ent_grp[fname]

    # Pass 2: substring match
    substring_hits: list[tuple[str, str, Any]] = []
    for et, flist in available.items():
        for fname in flist:
            if target_lower in fname.lower():
                substring_hits.append((et, fname, er[et][fname]))

    if len(substring_hits) == 1:
        return substring_hits[0]
    if len(substring_hits) > 1:
        choices = [f"{et}/{fn}" for et, fn, _ in substring_hits]
        raise KeyError(
            f"Ambiguous field name {field_name!r}; multiple matches: {choices}. "
            "Specify exact field name or entity_type."
        )

    raise KeyError(
        f"Field {field_name!r} not found in state '{state_grp.name}'. "
        f"Available fields: {available}"
    )


def _compute_1d_stats(
    values: np.ndarray,
    threshold: float | None = None,
    threshold_op: str = "gt",
) -> dict[str, Any]:
    flat = np.asarray(values, dtype=np.float64).reshape(-1)
    total_count = int(flat.size)
    finite_mask = np.isfinite(flat)
    nan_count = int(total_count - np.count_nonzero(finite_mask))
    valid = flat[finite_mask]

    if valid.size == 0:
        return {
            "count": total_count,
            "valid_count": 0,
            "nan_count": nan_count,
            "min": None,
            "max": None,
            "mean": None,
            "std": None,
            "p05": None,
            "p50": None,
            "p95": None,
            "p99": None,
        }

    stats: dict[str, Any] = {
        "count": total_count,
        "valid_count": int(valid.size),
        "nan_count": nan_count,
        "min": float(np.min(valid)),
        "max": float(np.max(valid)),
        "mean": float(np.mean(valid)),
        "std": float(np.std(valid)),
        "p05": float(np.percentile(valid, 5)),
        "p50": float(np.percentile(valid, 50)),
        "p95": float(np.percentile(valid, 95)),
        "p99": float(np.percentile(valid, 99)),
    }

    if threshold is not None:
        op = threshold_op.strip().lower()
        if op == "gt":
            hits = int(np.count_nonzero(valid > threshold))
        elif op == "ge":
            hits = int(np.count_nonzero(valid >= threshold))
        elif op == "lt":
            hits = int(np.count_nonzero(valid < threshold))
        elif op == "le":
            hits = int(np.count_nonzero(valid <= threshold))
        else:
            raise ValueError(
                f"threshold_op must be 'gt', 'ge', 'lt', or 'le', got {threshold_op!r}"
            )
        stats["threshold"] = float(threshold)
        stats["threshold_op"] = op
        stats["threshold_count"] = hits
        stats["threshold_fraction"] = float(hits / valid.size)

    return stats


def extract_erfh5_field_stats(
    file_path: str,
    field_name: str,
    state: str | int = "last",
    entity_type: str | None = None,
    threshold: float | None = None,
    threshold_op: str = "gt",
) -> dict[str, Any]:
    """Compute scalar or vector-magnitude statistics for a field in an `.erfh5` file."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"ERF-HDF5 file not found: {path}")

    with h5py.File(path, "r") as h5:
        post = _find_post_group(h5)
        state_name, state_grp = _resolve_state_group(post, state)
        state_time = _extract_state_time(state_grp)
        resolved_entity, resolved_field, field_node = _resolve_field_in_state(
            state_grp, field_name, entity_type=entity_type
        )
        raw_arr, ent_ids = _resolve_field_datasets(field_node)

    arr = np.asarray(raw_arr, dtype=np.float64)
    shape = list(arr.shape)
    is_vector = arr.ndim >= 2 and arr.shape[1] > 1

    result: dict[str, Any] = {
        "file_path": str(path),
        "state": state_name,
        "time": state_time,
        "entity_type": resolved_entity,
        "field_name": resolved_field,
        "shape": shape,
        "has_entity_ids": ent_ids is not None,
    }

    if is_vector:
        mat = arr.reshape(arr.shape[0], -1)
        mag = np.linalg.norm(mat, axis=1)
        result["is_vector"] = True
        result["num_components"] = int(mat.shape[1])
        result["magnitude_stats"] = _compute_1d_stats(
            mag, threshold=threshold, threshold_op=threshold_op
        )
        result["component_stats"] = [
            {"component": i, **_compute_1d_stats(mat[:, i])}
            for i in range(mat.shape[1])
        ]
    else:
        vec = arr.reshape(-1)
        result["is_vector"] = False
        result["num_components"] = 1
        result["stats"] = _compute_1d_stats(
            vec, threshold=threshold, threshold_op=threshold_op
        )

    return result


def _infer_module_from_fields(
    all_field_names: set[str],
    constant_fields: set[str] | None = None,
    filename_lower: str = "",
) -> str:
    joined = " ".join(all_field_names).upper()
    const_joined = " ".join(constant_fields or set()).upper()

    # Priority 1: PAM-DISTORTION structural / thermomechanical curing distortion results
    distortion_markers = (
        "TRANSLATIONAL_DISPLACEMENT",
        "ND_TOTAL_DISP",
        "WARPAGE",
        "SPRING",
        "CHEMICAL_STRAIN",
        "THERMAL_STRAIN",
        "EXPANSION_STRAIN",
        "STRESS3D",
        "LAYER_STRESS",
        "LOCAL_STRESS",
    )
    if any(k in joined for k in distortion_markers) or "distortion" in filename_lower:
        return "pam_distortion"

    # Priority 2: PAM-FORM draping / forming results
    if any(k in joined for k in ("SHEAR_ANGLE", "SHEAR", "WRINKL", "FIBER_ANGLE", "THICK")):
        return "pam_form"

    # Priority 3: PAM-RTM filling / permeability / curing-only thermal results
    if (
        any(k in joined for k in ("FILL", "RESIN", "POROSITY", "CURE", "ALPHA", "PRESSURE"))
        or any(k in const_joined for k in ("PERMEABILITY", "FIBER_FRACTION"))
    ):
        return "pam_rtm"

    if any(k in joined for k in ("DISP", "STRESS")):
        return "pam_distortion"

    return "unknown"


def _find_matching_field(
    fields_by_entity: dict[str, list[str]], patterns: tuple[str, ...]
) -> tuple[str, str] | None:
    for pat in patterns:
        pat_l = pat.lower()
        for et, flist in fields_by_entity.items():
            for fname in flist:
                if fname.lower() == pat_l:
                    return et, fname
    for pat in patterns:
        pat_l = pat.lower()
        for et, flist in fields_by_entity.items():
            for fname in flist:
                if pat_l in fname.lower():
                    return et, fname
    return None


def analyze_composites_results(
    file_path: str,
    module: str = "auto",
    shear_angle_limit_deg: float = 45.0,
    dry_spot_threshold: float = 0.95,
    cure_target: float = 0.85,
) -> dict[str, Any]:
    """Perform composites engineering analytics on the final state of an `.erfh5`."""
    meta = inspect_erfh5(file_path)
    if meta["state_count"] == 0:
        raise ValueError(f"ERF-HDF5 file contains zero states under 'singlestate': {file_path}")

    last_state = meta["states"][-1]
    fields_by_entity: dict[str, list[str]] = last_state["entities"]
    all_names = {fn for flist in fields_by_entity.values() for fn in flist}
    const_names = {
        fn
        for ent_info in meta.get("constant", {}).get("entities", {}).values()
        for fn in ent_info.get("fields", [])
    }

    resolved_mod = module.strip().lower()
    if resolved_mod == "auto":
        resolved_mod = _infer_module_from_fields(
            all_names,
            constant_fields=const_names,
            filename_lower=Path(meta["file_path"]).name.lower(),
        )

    analysis: dict[str, Any] = {
        "file_path": meta["file_path"],
        "detected_module": resolved_mod,
        "state": last_state["name"],
        "time": last_state["time"],
        "available_fields_by_entity": fields_by_entity,
        "constant_fields": sorted(const_names),
        "metrics": {},
        "missing_expected_fields": [],
    }

    if resolved_mod == "pam_rtm":
        fill_hit = _find_matching_field(
            fields_by_entity, ("FILLING_FACTOR", "FILL_FACTOR", "FILL", "RESIN_FILL", "SATURATION")
        )
        if fill_hit:
            et, fn = fill_hit
            st = extract_erfh5_field_stats(
                file_path, fn, state=last_state["name"], entity_type=et,
                threshold=dry_spot_threshold, threshold_op="lt"
            )
            s = st.get("stats") or st.get("magnitude_stats", {})
            dry_frac = s.get("threshold_fraction", 0.0)
            analysis["metrics"]["filling"] = {
                "field": f"{et}/{fn}",
                "mean_fill": s.get("mean"),
                "min_fill": s.get("min"),
                "dry_spot_threshold": dry_spot_threshold,
                "dry_spot_entity_count": s.get("threshold_count"),
                "dry_spot_fraction": dry_frac,
                "impregnated_fraction": (1.0 - dry_frac) if dry_frac is not None else None,
            }
        else:
            if any(k in " ".join(all_names).upper() for k in ("CURE", "TEMPERATURE")):
                analysis["missing_expected_fields"].append(
                    "FILLING_FACTOR / FILL (expected if FLOW=0 curing-only thermal run)"
                )
            else:
                analysis["missing_expected_fields"].append("FILLING_FACTOR / FILL")

        cure_hit = _find_matching_field(
            fields_by_entity, ("DEGREE_OF_CURE", "CURE", "ALPHA", "CONVERSION")
        )
        if cure_hit:
            et, fn = cure_hit
            st = extract_erfh5_field_stats(
                file_path, fn, state=last_state["name"], entity_type=et,
                threshold=cure_target, threshold_op="ge"
            )
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["cure"] = {
                "field": f"{et}/{fn}",
                "min_cure": s.get("min"),
                "mean_cure": s.get("mean"),
                "max_cure": s.get("max"),
                "cure_target": cure_target,
                "cured_fraction": s.get("threshold_fraction"),
            }
        else:
            analysis["missing_expected_fields"].append("DEGREE_OF_CURE / CURE")

        rate_hit = _find_matching_field(fields_by_entity, ("CURE_RATE",))
        if rate_hit:
            et, fn = rate_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["cure_rate"] = {"field": f"{et}/{fn}", **s}

        temp_hit = _find_matching_field(fields_by_entity, ("TEMPERATURE", "TEMP"))
        if temp_hit:
            et, fn = temp_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["temperature"] = {"field": f"{et}/{fn}", **s}

        pres_hit = _find_matching_field(fields_by_entity, ("PRESSURE", "P_RESIN"))
        if pres_hit:
            et, fn = pres_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["pressure"] = {"field": f"{et}/{fn}", **s}

        poro_hit = _find_matching_field(fields_by_entity, ("POROSITY", "VOID_CONTENT", "VOID"))
        if poro_hit:
            et, fn = poro_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["porosity"] = {"field": f"{et}/{fn}", **s}

        # Constant fiber volume fraction if available
        const_entities = meta.get("constant", {}).get("entities", {})
        for cet, cinfo in const_entities.items():
            if "FIBER_FRACTION" in cinfo.get("fields", []):
                with h5py.File(meta["file_path"], "r") as h5:
                    post = _find_post_group(h5)
                    fnode = post["constant"]["entityresults"][cet]["FIBER_FRACTION"]
                    vf_arr, _ = _resolve_field_datasets(fnode)
                analysis["metrics"]["fiber_fraction"] = {
                    "field": f"constant/{cet}/FIBER_FRACTION",
                    **_compute_1d_stats(vf_arr),
                }
                break

    elif resolved_mod == "pam_form":
        shear_hit = _find_matching_field(
            fields_by_entity, ("SHEAR_ANGLE", "SHEAR", "FIBER_ANGLE", "ANGLE")
        )
        if shear_hit:
            et, fn = shear_hit
            with h5py.File(meta["file_path"], "r") as h5:
                post = _find_post_group(h5)
                _, sgrp = _resolve_state_group(post, last_state["name"])
                _, _, fnode = _resolve_field_in_state(sgrp, fn, entity_type=et)
                arr, _ = _resolve_field_datasets(fnode)
            abs_vals = np.abs(np.asarray(arr, dtype=np.float64)).reshape(-1)
            abs_stats = _compute_1d_stats(
                abs_vals, threshold=shear_angle_limit_deg, threshold_op="gt"
            )
            analysis["metrics"]["shear_angle_deg"] = {
                "field": f"{et}/{fn}",
                "limit_deg": shear_angle_limit_deg,
                "max_abs_shear_deg": abs_stats["max"],
                "mean_abs_shear_deg": abs_stats["mean"],
                "p95_abs_shear_deg": abs_stats["p95"],
                "exceed_limit_count": abs_stats.get("threshold_count"),
                "exceed_limit_fraction": abs_stats.get("threshold_fraction"),
            }
        else:
            analysis["missing_expected_fields"].append("SHEAR_ANGLE")

        thick_hit = _find_matching_field(fields_by_entity, ("THICKNESS", "THICK"))
        if thick_hit:
            et, fn = thick_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["thickness"] = {"field": f"{et}/{fn}", **s}
        else:
            analysis["missing_expected_fields"].append("THICKNESS")

        wrinkl_hit = _find_matching_field(fields_by_entity, ("WRINKL", "COMPRESSION"))
        if wrinkl_hit:
            et, fn = wrinkl_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["wrinkling"] = {"field": f"{et}/{fn}", **s}

    elif resolved_mod == "pam_distortion":
        disp_hit = _find_matching_field(
            fields_by_entity,
            ("Translational_Displacement", "ND_TOTAL_DISP", "DISPLACEMENT", "DISP", "WARPAGE"),
        )
        if disp_hit:
            et, fn = disp_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            mag = st.get("magnitude_stats") or st.get("stats", {})
            analysis["metrics"]["displacement"] = {
                "field": f"{et}/{fn}",
                "max_magnitude": mag.get("max"),
                "mean_magnitude": mag.get("mean"),
                "p95_magnitude": mag.get("p95"),
                "component_stats": st.get("component_stats"),
            }
        else:
            analysis["missing_expected_fields"].append("Translational_Displacement / DISPLACEMENT")

        stress_hit = _find_matching_field(
            fields_by_entity,
            (
                "Stress3D",
                "Layer_Stress_3D",
                "Local_Stress_Tensor",
                "RESIDUAL_STRESS",
                "VON_MISES",
                "STRESS",
            ),
        )
        if stress_hit:
            et, fn = stress_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("magnitude_stats") or st.get("stats", {})
            analysis["metrics"]["stress"] = {"field": f"{et}/{fn}", **s}
        else:
            analysis["missing_expected_fields"].append("Stress3D / STRESS")

        chem_hit = _find_matching_field(fields_by_entity, ("Chemical_strain3D", "CHEMICAL_STRAIN"))
        if chem_hit:
            et, fn = chem_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("magnitude_stats") or st.get("stats", {})
            analysis["metrics"]["chemical_strain"] = {"field": f"{et}/{fn}", **s}

        therm_hit = _find_matching_field(fields_by_entity, ("Thermal_strain3D", "THERMAL_STRAIN"))
        if therm_hit:
            et, fn = therm_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("magnitude_stats") or st.get("stats", {})
            analysis["metrics"]["thermal_strain"] = {"field": f"{et}/{fn}", **s}

        cure_hit = _find_matching_field(
            fields_by_entity, ("Degree_cure", "ND_DEGREE_CURE", "DEGREE_OF_CURE", "CURE")
        )
        if cure_hit:
            et, fn = cure_hit
            st = extract_erfh5_field_stats(
                file_path, fn, state=last_state["name"], entity_type=et,
                threshold=cure_target, threshold_op="ge"
            )
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["cure"] = {
                "field": f"{et}/{fn}",
                "min_cure": s.get("min"),
                "mean_cure": s.get("mean"),
                "max_cure": s.get("max"),
                "cure_target": cure_target,
                "cured_fraction": s.get("threshold_fraction"),
            }

        temp_hit = _find_matching_field(fields_by_entity, ("TEMP", "ND_TEMPERATURE", "TEMPERATURE"))
        if temp_hit:
            et, fn = temp_hit
            st = extract_erfh5_field_stats(file_path, fn, state=last_state["name"], entity_type=et)
            s = st.get("stats") or st.get("magnitude_stats", {})
            analysis["metrics"]["temperature"] = {"field": f"{et}/{fn}", **s}

    else:
        for et, flist in sorted(fields_by_entity.items()):
            for fn in flist[:6]:
                st = extract_erfh5_field_stats(
                    file_path, fn, state=last_state["name"], entity_type=et
                )
                analysis["metrics"][f"{et}/{fn}"] = (
                    st.get("magnitude_stats") or st.get("stats")
                )

    return analysis


def export_erfh5_field_csv(
    file_path: str,
    field_name: str,
    output_csv: str,
    state: str | int = "last",
    entity_type: str | None = None,
    include_coordinates: bool = False,
) -> dict[str, Any]:
    """Export an ERF-HDF5 field (and optional nodal coordinates) to CSV."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"ERF-HDF5 file not found: {path}")

    out_path = Path(output_csv).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    coords_arr: np.ndarray | None = None
    with h5py.File(path, "r") as h5:
        post = _find_post_group(h5)
        state_name, state_grp = _resolve_state_group(post, state)
        resolved_entity, resolved_field, field_node = _resolve_field_in_state(
            state_grp, field_name, entity_type=entity_type
        )
        raw_arr, ent_ids = _resolve_field_datasets(field_node)

        if include_coordinates and resolved_entity.upper() == "NODE":
            const = post.get("constant")
            if isinstance(const, h5py.Group):
                er = const.get("entityresults")
                if isinstance(er, h5py.Group) and "NODE" in er and "COORDINATE" in er["NODE"]:
                    coords_arr, _ = _resolve_field_datasets(er["NODE"]["COORDINATE"])

    arr = np.asarray(raw_arr)
    if arr.ndim == 1:
        arr_2d = arr.reshape(-1, 1)
    else:
        arr_2d = arr.reshape(arr.shape[0], -1)

    n_rows, n_cols = arr_2d.shape
    if ent_ids is None or ent_ids.shape[0] != n_rows:
        ids = np.arange(1, n_rows + 1, dtype=np.int64)
    else:
        ids = ent_ids.reshape(-1)

    use_coords = (
        coords_arr is not None
        and coords_arr.shape[0] == n_rows
        and coords_arr.shape[1] >= 3
    )

    headers = ["entity_id"]
    if use_coords:
        headers.extend(["x", "y", "z"])
    if n_cols == 1:
        headers.append(resolved_field)
    else:
        headers.extend([f"{resolved_field}_{i}" for i in range(n_cols)])
        headers.append(f"{resolved_field}_mag")

    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        for idx in range(n_rows):
            row: list[Any] = [int(ids[idx])]
            if use_coords and coords_arr is not None:
                row.extend(
                    [
                        float(coords_arr[idx, 0]),
                        float(coords_arr[idx, 1]),
                        float(coords_arr[idx, 2]),
                    ]
                )
            vals = [float(arr_2d[idx, c]) for c in range(n_cols)]
            row.extend(vals)
            if n_cols > 1:
                mag = math.sqrt(sum(v * v for v in vals))
                row.append(mag)
            writer.writerow(row)

    return {
        "file_path": str(path),
        "output_csv": str(out_path),
        "state": state_name,
        "entity_type": resolved_entity,
        "field_name": resolved_field,
        "row_count": n_rows,
        "num_components": n_cols,
        "included_coordinates": bool(use_coords),
    }
