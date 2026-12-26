"""Parsers and safe parametric editors for PAM .pc decks and PAM-RTM parameter files."""

from __future__ import annotations

import difflib
import math
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MESH_KEYWORDS = {
    "NODE",
    "SHELL",
    "SOLID",
    "BEAM",
    "PENTA",
    "TETRA",
    "HEXA",
    "PRISM",
    "PYRAM",
    "MASS",
    "SPRIN",
    "BAR",
    "TRIA",
    "QUAD",
}

BLOCK_END_KEYWORDS = {
    "RUNEND",
    "OCTRL",
    "TCTRL",
    "ECTRL",
    "CCTRL",
    "ACTRL",
    "ICTRL",
    "PRCTRL",
    "HEAT",
    "CKCTRL",
    "PICIMP",
    "CATIMP",
    "CUREBC",
    "INTEM",
    "PART",
    "CATEXP",
    "METIS",
    "MCTRL",
    "PCTRL",
    "CTRL",
}

PRIMARY_ID_COLS = {
    "PART": "IDPRT",
    "MATER": "IDMAT",
    "PLY": "IDPLY",
    "LAYER": "IDLAYER",
    "FUNCT": "IDFUN",
    "PICIMP": "IDPICIMP",
    "CATIMP": "IDCATIMP",
    "TIED": "IDEL",
    "NODE": "IDNOD",
    "SHELL": "IDSHL",
    "SOLID": "IDSOL",
}

_CARD_HEADER_RE = re.compile(r"^([A-Z0-9_]+)\s*/(.*)$")
_END_BLOCK_RE = re.compile(r"^END_([A-Z0-9_]+)\b")
_CONCAT_ID_RE = re.compile(r"(?<=[A-Z0-9])(?=ID[A-Z]{2,})")
_DIRECTIVE_RE = re.compile(
    r"^(INPUTVERSION|SOLVER|ANALYSIS|UNIT|RESTARTFILES|DATACHECK|AUTOSLEEP|SIGNAL)\b\s*(.*)$"
)


@dataclass
class HeaderColumn:
    """Column span parsed from a `$#` fixed-width comment header."""

    name: str
    start: int
    end: int


@dataclass
class PcCard:
    """Parsed structural representation of a single non-mesh `.pc` keyword card."""

    index: int
    keyword: str
    card_id: str | None
    card_type: str | None
    name: str | None
    start_line: int  # 1-based inclusive (may include preceding $# header)
    keyword_line: int  # 1-based line of `<KEY> / ...`
    end_line: int  # 1-based inclusive
    lines: list[str] = field(default_factory=list)
    parsed_fields: dict[str, str] = field(default_factory=dict)
    kv_options: dict[str, str] = field(default_factory=dict)


def _is_blank_or_comment(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("$") or stripped.startswith("#")


def _is_column_header_line(line: str) -> bool:
    stripped = line.lstrip()
    if not stripped.startswith("$#"):
        return False
    rest = stripped[2:].strip()
    # Exclude separator lines like `$#---`
    if not rest or set(rest) <= {"-", "=", "+", " ", "\t"}:
        return False
    return True


def _parse_header_columns(
    header_line: str, keyword_slash_idx: int | None = None
) -> list[HeaderColumn]:
    """Extract fixed-width column spans from a `$#` comment line."""
    # Find the offset of `$#`
    prefix_idx = header_line.find("$#")
    if prefix_idx < 0:
        return []
    body_start = prefix_idx + 2
    tokens = list(re.finditer(r"\S+", header_line[body_start:]))
    if not tokens:
        return []

    cols: list[HeaderColumn] = []
    expanded: list[tuple[str, int, int]] = []
    for match in tokens:
        raw_tok = match.group(0)
        m_start = body_start + match.start()
        parts = _CONCAT_ID_RE.split(raw_tok)
        if len(parts) > 1:
            cursor = m_start
            for p in parts:
                expanded.append((p, cursor, cursor + len(p)))
                cursor += len(p)
        else:
            expanded.append((raw_tok, m_start, body_start + match.end()))

    prev_end = 0
    for idx, (tok_name, _tok_start, tok_end) in enumerate(expanded):
        if idx == 0 and keyword_slash_idx is not None:
            # Preserve `<KEYWORD> /` (plus a separator space if wide enough)
            col_start = keyword_slash_idx + 1
            if tok_end - col_start >= 2:
                col_start += 1
        else:
            col_start = prev_end
        if tok_end <= col_start:
            tok_end = col_start + len(tok_name)
        cols.append(HeaderColumn(name=tok_name, start=col_start, end=tok_end))
        prev_end = tok_end
    return cols


def _extract_value_in_span(line: str, col: HeaderColumn) -> str:
    if col.start >= len(line):
        return ""
    raw = line[col.start : min(col.end, len(line))].strip()
    return raw


def _parse_keyword_header_fields(
    keyword: str, line: str, header_line: str | None
) -> tuple[str | None, str | None, dict[str, str]]:
    """Parse ID, type, and fixed-width header fields from the `<KEY> / ...` line."""
    slash_idx = line.find("/")
    parsed: dict[str, str] = {}
    if header_line and _is_column_header_line(header_line):
        cols = _parse_header_columns(header_line, keyword_slash_idx=slash_idx)
        for col in cols:
            if col.name.upper() == "BLANK":
                continue
            val = _extract_value_in_span(line, col)
            if val != "":
                parsed[col.name] = val

    after_slash = line[slash_idx + 1 :].strip() if slash_idx >= 0 else ""
    parts = after_slash.split()
    card_id: str | None = None
    card_type: str | None = None

    if parsed:
        primary_col = PRIMARY_ID_COLS.get(keyword)
        if primary_col and primary_col in parsed:
            card_id = parsed[primary_col]
        else:
            for key in ("IDMAT", "IDPRT", "IDPLY", "IDLAYER", "IDFUN", "IDEL", "IDNOD", "ID"):
                if key in parsed:
                    card_id = parsed[key]
                    break
        for key in ("MATYP", "ATYPE", "FUNTYP", "ITYP", "TYPE"):
            if key in parsed:
                card_type = parsed[key]
                break

    if card_id is None and parts:
        # Heuristic: first integer-like token after `/` is typically card ID
        if re.match(r"^-?\d+$", parts[0]):
            card_id = parts[0]
            if len(parts) > 1 and keyword in {"MATER", "PART", "FUNCT", "PLY", "STACK"}:
                card_type = parts[1]
        else:
            # Handle packed fixed-width tokens like `5SHELL` in `PART  /        5SHELL          3`
            packed = re.match(r"^(-?\d+)([A-Za-z_]+)$", parts[0])
            if packed:
                card_id = packed.group(1)
                card_type = packed.group(2)
            elif parts[0].startswith("'") or parts[0].startswith('"'):
                card_id = after_slash.strip()

    return card_id, card_type, parsed


def _parse_card_internals(card: PcCard, raw_lines: list[str]) -> None:
    """Populate name, `$#`-aligned fields, and key-value options for a parsed card."""
    kw_offset = card.keyword_line - card.start_line
    kw_line = raw_lines[kw_offset]
    prev_header = raw_lines[kw_offset - 1] if kw_offset > 0 else None
    card_id, card_type, hdr_fields = _parse_keyword_header_fields(
        card.keyword, kw_line, prev_header
    )
    card.card_id = card_id
    card.card_type = card_type
    card.parsed_fields.update(hdr_fields)

    pending_header: str | None = None
    in_end_block = card.keyword in BLOCK_END_KEYWORDS

    for rel_idx in range(kw_offset + 1, len(raw_lines)):
        line = raw_lines[rel_idx]
        stripped = line.strip()
        if not stripped:
            continue
        if _is_column_header_line(line):
            pending_header = line
            continue
        if stripped.startswith("$") or stripped.startswith("#"):
            continue
        if _END_BLOCK_RE.match(stripped) or stripped == "END":
            pending_header = None
            continue

        if stripped.upper().startswith("NAME "):
            card.name = stripped[5:].strip()
            card.kv_options["NAME"] = card.name
            pending_header = None
            continue
        if stripped.upper() == "NAME":
            card.name = ""
            pending_header = None
            continue
        if stripped.upper().startswith("ULIB "):
            card.kv_options["ULIB"] = stripped[5:].strip()
            pending_header = None
            continue

        if pending_header is not None:
            cols = _parse_header_columns(pending_header)
            for col in cols:
                if col.name.upper() in {"BLANK", "TITLE"}:
                    continue
                val = _extract_value_in_span(line, col)
                if val != "":
                    card.parsed_fields[col.name] = val
            pending_header = None
            continue

        # Parse control/block option lines (`TIME 1.0`, `INIT_MASS_SCALE 1e-4`, etc.)
        if in_end_block or card.keyword in {"CATEXP", "TIED", "BOUNC", "VEL3D", "DIS3D"}:
            tokens = stripped.split(None, 1)
            if tokens and re.match(r"^[A-Za-z][A-Za-z0-9_]*$", tokens[0]):
                opt_key = tokens[0]
                opt_val = tokens[1].strip() if len(tokens) > 1 else ""
                card.kv_options[opt_key] = opt_val


class PcDeckParser:
    """Line-accurate parser for PAM `.pc` input decks."""

    def __init__(self, file_path: Path | str) -> None:
        self.file_path = Path(file_path)
        self.raw_text = self.file_path.read_text(encoding="utf-8", errors="replace")
        self.lines = self.raw_text.splitlines(keepends=True)
        self.header_directives: dict[str, str] = {}
        self.keyword_counts: dict[str, int] = {}
        self.mesh_counts: dict[str, int] = {}
        self.cards: list[PcCard] = []
        self._parse()

    def _parse(self) -> None:
        n = len(self.lines)
        i = 0
        card_idx = 0
        last_col_header_idx: int | None = None

        while i < n:
            line = self.lines[i]
            stripped = line.strip()

            if stripped.upper() == "ENDDATA" or stripped.upper().startswith("#*END OF DATA"):
                break

            if _is_column_header_line(line):
                last_col_header_idx = i
                i += 1
                continue

            if _is_blank_or_comment(line):
                last_col_header_idx = None
                i += 1
                continue

            # Check top-level `<KEYWORD> / ...` (must not be indented sub-line)
            hdr_match = None
            if not line[0].isspace():
                hdr_match = _CARD_HEADER_RE.match(stripped)

            if hdr_match:
                keyword = hdr_match.group(1).upper()
                self.keyword_counts[keyword] = self.keyword_counts.get(keyword, 0) + 1

                if keyword in MESH_KEYWORDS:
                    self.mesh_counts[keyword] = self.mesh_counts.get(keyword, 0) + 1
                    last_col_header_idx = None
                    i += 1
                    continue

                if keyword == "TITLE":
                    self.header_directives["TITLE"] = hdr_match.group(2).strip()
                    last_col_header_idx = None
                    i += 1
                    continue

                start_idx = (
                    last_col_header_idx
                    if (last_col_header_idx is not None and last_col_header_idx == i - 1)
                    else i
                )
                kw_idx = i
                last_col_header_idx = None

                # Advance to card end
                j = i + 1
                if keyword in BLOCK_END_KEYWORDS:
                    end_marker = f"END_{keyword}"
                    while j < n:
                        s = self.lines[j].strip()
                        if s.upper().startswith(end_marker):
                            j += 1
                            break
                        if s.upper() == "ENDDATA":
                            break
                        j += 1
                else:
                    while j < n:
                        next_line = self.lines[j]
                        next_stripped = next_line.strip()
                        if (
                            next_stripped.upper() == "ENDDATA"
                            or next_stripped.upper().startswith("#*END OF DATA")
                        ):
                            break
                        if next_line and not next_line[0].isspace():
                            if _CARD_HEADER_RE.match(next_stripped) or _END_BLOCK_RE.match(
                                next_stripped.upper()
                            ):
                                break
                            # Stop before a `$#` header that introduces the next `<KEY> /` card
                            if _is_column_header_line(next_line) and j + 1 < n:
                                peek = self.lines[j + 1]
                                if (
                                    peek
                                    and not peek[0].isspace()
                                    and _CARD_HEADER_RE.match(peek.strip())
                                ):
                                    break
                        j += 1

                # Trim trailing blank/comment lines not belonging to this card
                end_excl = j
                while end_excl > kw_idx + 1 and _is_blank_or_comment(self.lines[end_excl - 1]):
                    end_excl -= 1

                raw_slice = [ln.rstrip("\r\n") for ln in self.lines[start_idx:end_excl]]
                card = PcCard(
                    index=card_idx,
                    keyword=keyword,
                    card_id=None,
                    card_type=None,
                    name=None,
                    start_line=start_idx + 1,
                    keyword_line=kw_idx + 1,
                    end_line=end_excl,
                    lines=raw_slice,
                )
                _parse_card_internals(card, raw_slice)
                self.cards.append(card)
                card_idx += 1
                i = end_excl
                continue

            # Top-level header directives without `/`
            if not line[0].isspace():
                dir_match = _DIRECTIVE_RE.match(stripped)
                if dir_match:
                    self.header_directives[dir_match.group(1).upper()] = dir_match.group(2).strip()
            last_col_header_idx = None
            i += 1


def inspect_pc_deck(file_path: str, include_cards: bool = True) -> dict[str, Any]:
    """Summarize directives, mesh counts, materials, parts, and control cards of a `.pc` deck."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"PC file not found: {path}")

    parser = PcDeckParser(path)

    def _summarize(card: PcCard) -> dict[str, Any]:
        return {
            "index": card.index,
            "keyword": card.keyword,
            "id": card.card_id,
            "type": card.card_type,
            "name": card.name,
            "line_range": [card.start_line, card.end_line],
            "fields": card.parsed_fields,
            "options": card.kv_options,
        }

    materials = [_summarize(c) for c in parser.cards if c.keyword == "MATER"]
    parts = [_summarize(c) for c in parser.cards if c.keyword == "PART"]
    functions = [_summarize(c) for c in parser.cards if c.keyword == "FUNCT"]
    plies = [
        _summarize(c)
        for c in parser.cards
        if c.keyword in {"PLY", "STACK", "LAMIN", "LAYER", "ORTHF", "STAGE", "CUREBC"}
    ]
    includes = [_summarize(c) for c in parser.cards if c.keyword in {"INCLU", "PICIMP", "CATIMP"}]
    control_kws = {
        "RUNEND",
        "OCTRL",
        "TCTRL",
        "ECTRL",
        "CCTRL",
        "ACTRL",
        "ICTRL",
        "PRCTRL",
        "HEAT",
        "CKCTRL",
    }
    controls = [_summarize(c) for c in parser.cards if c.keyword in control_kws]

    result: dict[str, Any] = {
        "file_path": str(path),
        "line_count": len(parser.lines),
        "header_directives": parser.header_directives,
        "mesh_counts": parser.mesh_counts,
        "keyword_counts": parser.keyword_counts,
        "materials": materials,
        "parts": parts,
        "functions_count": len(functions),
        "composites_cards": plies,
        "includes": includes,
        "control_cards": controls,
    }
    if include_cards:
        result["cards"] = [_summarize(c) for c in parser.cards]
    return result


def get_pc_card(
    file_path: str,
    keyword: str,
    card_id: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Retrieve matching keyword card(s) with raw lines and parsed fields from a `.pc` deck."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"PC file not found: {path}")

    parser = PcDeckParser(path)
    target_kw = keyword.strip().rstrip("/").upper()
    matches: list[PcCard] = []
    for card in parser.cards:
        if card.keyword != target_kw:
            continue
        if card_id is not None and (
            card.card_id is None or str(card.card_id) != str(card_id).strip()
        ):
            continue
        if name is not None and (card.name is None or name.lower() not in card.name.lower()):
            continue
        matches.append(card)

    if not matches:
        available = sorted({c.keyword for c in parser.cards})
        raise KeyError(
            f"No '{target_kw}' card matched (card_id={card_id!r}, name={name!r}). "
            f"Available non-mesh keywords: {available}"
        )

    return {
        "file_path": str(path),
        "keyword": target_kw,
        "match_count": len(matches),
        "matches": [
            {
                "index": c.index,
                "keyword": c.keyword,
                "id": c.card_id,
                "type": c.card_type,
                "name": c.name,
                "line_range": [c.start_line, c.end_line],
                "fields": c.parsed_fields,
                "options": c.kv_options,
                "raw_text": "\n".join(c.lines),
            }
            for c in matches
        ],
    }


def _preserve_line_ending(original: str, updated_body: str) -> str:
    if original.endswith("\r\n"):
        return updated_body + "\r\n"
    if original.endswith("\n"):
        return updated_body + "\n"
    return updated_body


def _format_fixed_field_edit(
    line_body: str, col: HeaderColumn, new_val_str: str
) -> tuple[str, str]:
    """Replace a `$#`-aligned fixed-width column safely without shifting neighbors."""
    width = col.end - col.start
    # If the header column spans an oversized empty gap (e.g., after BLANK), anchor right
    if width > 16 and len(line_body) >= col.end:
        prefix_region = line_body[col.start : col.end - 10]
        if prefix_region.strip() == "":
            anchor_start = col.end - 10
            width = 10
            col_start = anchor_start
        else:
            col_start = col.start
    else:
        col_start = col.start

    if len(new_val_str) > width:
        raise ValueError(
            f"Value '{new_val_str}' (len={len(new_val_str)}) exceeds fixed column width "
            f"{width} for field '{col.name}'."
        )

    padded = line_body.ljust(col.end)
    old_val = padded[col_start : col.end].strip()
    formatted = new_val_str.rjust(width)
    new_body = padded[:col_start] + formatted + padded[col.end :]
    # Preserve original length or trim only trailing added spaces beyond original length
    if len(line_body) < col.end:
        new_body = new_body.rstrip()
    return old_val, new_body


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
    """Safely update a parameter in a `.pc` card, returning backup path and unified diff."""
    src_path = Path(file_path).expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"PC file not found: {src_path}")

    parser = PcDeckParser(src_path)
    target_kw = target_keyword.strip().rstrip("/").upper()
    param = parameter_name.strip()
    param_upper = param.upper()
    new_val_str = str(new_value).strip()

    candidates = [
        c
        for c in parser.cards
        if c.keyword == target_kw
        and (card_id is None or str(c.card_id) == str(card_id).strip())
        and (card_name is None or (c.name is not None and card_name.lower() in c.name.lower()))
    ]
    if not candidates:
        raise KeyError(
            f"No '{target_kw}' card matched (card_id={card_id!r}, card_name={card_name!r})."
        )
    if len(candidates) > 1:
        ids = [f"id={c.card_id}/name={c.name}" for c in candidates]
        raise ValueError(
            f"Ambiguous match: {len(candidates)} '{target_kw}' cards matched ({', '.join(ids)}). "
            "Specify card_id or card_name."
        )

    card = candidates[0]
    lines = list(parser.lines)
    edited_line_num: int | None = None
    old_val: str | None = None

    start_idx = card.start_line - 1
    end_idx = card.end_line  # exclusive
    kw_idx = card.keyword_line - 1

    # Strategy 1: Update `NAME` or `ULIB` line inside card
    if param_upper in {"NAME", "ULIB"}:
        for idx in range(kw_idx + 1, end_idx):
            raw = lines[idx]
            stripped = raw.strip()
            if stripped.upper().startswith(f"{param_upper} ") or stripped.upper() == param_upper:
                old_val = stripped[len(param_upper) :].strip()
                new_body = f"{param_upper} {new_val_str}"
                lines[idx] = _preserve_line_ending(raw, new_body)
                edited_line_num = idx + 1
                break

    # Strategy 2: Update `$#`-aligned fixed-width column on header line or inside card
    if edited_line_num is None:
        # Check header preceding keyword line first
        if kw_idx > start_idx and _is_column_header_line(lines[kw_idx - 1]):
            slash_idx = lines[kw_idx].find("/")
            cols = _parse_header_columns(lines[kw_idx - 1], keyword_slash_idx=slash_idx)
            for col in cols:
                if col.name.upper() == param_upper:
                    raw = lines[kw_idx]
                    old_val, new_body = _format_fixed_field_edit(
                        raw.rstrip("\r\n"), col, new_val_str
                    )
                    lines[kw_idx] = _preserve_line_ending(raw, new_body)
                    edited_line_num = kw_idx + 1
                    break

    if edited_line_num is None:
        pending_hdr: str | None = None
        for idx in range(kw_idx + 1, end_idx):
            raw = lines[idx]
            stripped = raw.strip()
            if not stripped:
                continue
            if _is_column_header_line(raw):
                pending_hdr = raw
                continue
            if stripped.startswith("$") or stripped.startswith("#"):
                continue
            if pending_hdr is not None:
                cols = _parse_header_columns(pending_hdr)
                for col in cols:
                    if col.name.upper() == param_upper:
                        old_val, new_body = _format_fixed_field_edit(
                            raw.rstrip("\r\n"), col, new_val_str
                        )
                        lines[idx] = _preserve_line_ending(raw, new_body)
                        edited_line_num = idx + 1
                        break
                pending_hdr = None
                if edited_line_num is not None:
                    break

    # Strategy 3: Update key-value option inside control/block card (e.g. TIME, INIT_MASS_SCALE)
    if edited_line_num is None:
        for idx in range(kw_idx + 1, end_idx):
            raw = lines[idx]
            stripped = raw.strip()
            if not stripped or stripped.startswith("$") or stripped.startswith("#"):
                continue
            match = re.match(r"^(\s*)([A-Za-z][A-Za-z0-9_]*)(\s+)(.+?)\s*$", raw.rstrip("\r\n"))
            if match and match.group(2).upper() == param_upper:
                indent, key_tok, sep, rest = (
                    match.group(1),
                    match.group(2),
                    match.group(3),
                    match.group(4),
                )
                rest_tokens = rest.split()
                if len(rest_tokens) >= 2 and len(new_val_str.split()) == 1:
                    # e.g., `CONTOUR_PLOT STATE         10` -> update last numeric/value token
                    last_tok = rest_tokens[-1]
                    last_pos = rest.rfind(last_tok)
                    old_val = last_tok
                    prefix_rest = rest[:last_pos]
                    target_w = len(last_tok)
                    formatted_last = (
                        new_val_str.rjust(target_w) if len(new_val_str) <= target_w else new_val_str
                    )
                    new_rest = prefix_rest + formatted_last
                else:
                    old_val = rest
                    target_w = len(rest)
                    new_rest = (
                        new_val_str.rjust(target_w) if len(new_val_str) <= target_w else new_val_str
                    )
                new_body = f"{indent}{key_tok}{sep}{new_rest}"
                lines[idx] = _preserve_line_ending(raw, new_body)
                edited_line_num = idx + 1
                break

    if edited_line_num is None:
        raise KeyError(
            f"Parameter '{param}' not found in '{target_kw}' card "
            f"(id={card.card_id}, name={card.name}). "
            f"Known fields: {list(card.parsed_fields)}, known options: {list(card.kv_options)}."
        )

    new_text = "".join(lines)
    dest_path = Path(output_path).expanduser().resolve() if output_path else src_path
    backup_path: Path | None = None

    if dest_path == src_path and create_backup:
        backup_path = Path(f"{src_path}.bak")
        shutil.copy2(src_path, backup_path)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(new_text, encoding="utf-8")

    diff = "".join(
        difflib.unified_diff(
            parser.raw_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(src_path),
            tofile=str(dest_path),
        )
    )

    return {
        "file_path": str(dest_path),
        "source_path": str(src_path),
        "backup_path": str(backup_path) if backup_path else None,
        "keyword": target_kw,
        "card_id": card.card_id,
        "card_name": card.name,
        "parameter": param,
        "old_value": old_val,
        "new_value": new_val_str,
        "line_number": edited_line_num,
        "diff": diff,
    }


def _is_binary_bytes(sample: bytes) -> bool:
    if b"\x00" in sample:
        return True
    # Check non-printable control chars excluding tab/newline/CR
    ctrl = sum(1 for b in sample if b < 32 and b not in (9, 10, 13))
    return len(sample) > 0 and (ctrl / len(sample)) > 0.15


def inspect_rtm_parameters(file_path: str) -> dict[str, Any]:
    """Inspect PAM-RTM ASCII parameter files (`*p.dat`, `.dat`, `.rtm`) or `.ori` files."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"RTM parameter/orientation file not found: {path}")

    sample = path.read_bytes()[:4096]
    if _is_binary_bytes(sample):
        return {
            "file_path": str(path),
            "format": "binary",
            "size_bytes": path.stat().st_size,
            "is_editable_ascii": False,
            "message": (
                f"'{path.name}' appears to be a binary/compressed file rather than an ASCII "
                "parameter deck. Inspect companion '*p.dat' / '.pc' / '.ori' files or use the "
                "Visual-Environment script bridge."
            ),
        }

    # Orientation file (.ori) - stream line-by-line to handle large >50MB mesh files efficiently
    if path.suffix.lower() == ".ori":
        line_count = 0
        entry_count = 0
        norm_errors = 0
        max_ortho_dot = 0.0
        elem_types: dict[str, int] = {}
        sample_entries: list[dict[str, Any]] = []
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for idx, raw in enumerate(fh, start=1):
                line_count = idx
                stripped = raw.strip()
                if not stripped or stripped.startswith(("#", "$", "!")):
                    continue
                elem_type = None
                m_ori = re.match(r"^([A-Za-z0-9_]+)\s*/\s*(.+)$", stripped)
                if m_ori:
                    elem_type = m_ori.group(1).upper()
                    tokens = m_ori.group(2).split()
                else:
                    tokens = stripped.split()
                try:
                    nums = [float(t) for t in tokens]
                except ValueError:
                    continue
                if len(nums) >= 4:
                    entry_count += 1
                    if elem_type:
                        elem_types[elem_type] = elem_types.get(elem_type, 0) + 1
                    v1 = nums[1:4]
                    n1 = math.sqrt(sum(c * c for c in v1))
                    if abs(n1 - 1.0) > 1e-2:
                        norm_errors += 1
                    v2 = nums[4:7] if len(nums) >= 7 else None
                    n2 = math.sqrt(sum(c * c for c in v2)) if v2 else None
                    if v2 and n2 is not None:
                        if abs(n2 - 1.0) > 1e-2:
                            norm_errors += 1
                        dot = abs(sum(a * b for a, b in zip(v1, v2)))
                        if dot > max_ortho_dot:
                            max_ortho_dot = dot
                    if len(sample_entries) < 5:
                        sample_entries.append(
                            {
                                "line": idx,
                                "element_type": elem_type,
                                "entity_id": int(nums[0]),
                                "vector1": v1,
                                "norm1": round(n1, 6),
                                "vector2": v2,
                                "norm2": round(n2, 6) if n2 is not None else None,
                            }
                        )
        return {
            "file_path": str(path),
            "format": "ori_ascii",
            "is_editable_ascii": False,
            "line_count": line_count,
            "orientation_entry_count": entry_count,
            "element_types": elem_types,
            "non_unit_vector_count": norm_errors,
            "max_orthogonality_dot": round(max_ortho_dot, 6),
            "sample_entries": sample_entries,
        }

    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    # ASCII key-value parameter file (`p.dat`, `.rtm`, `.d`, `.dat`)
    parameters: list[dict[str, Any]] = []
    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "$", "!")):
            continue
        if "--->" in stripped:
            key, val = [p.strip() for p in stripped.split("--->", 1)]
            parameters.append(
                {"line": idx, "key": key, "index": None, "value": val, "style": "arrow"}
            )
            continue
        if "=" in stripped:
            key, val = [p.strip() for p in stripped.split("=", 1)]
            parameters.append(
                {"line": idx, "key": key, "index": None, "value": val, "style": "equals"}
            )
            continue
        if ":" in stripped and not re.match(r"^[A-Za-z]:\\", stripped):
            key, val = [p.strip() for p in stripped.split(":", 1)]
            if key and " " not in key:
                parameters.append(
                    {"line": idx, "key": key, "index": None, "value": val, "style": "colon"}
                )
                continue
        tokens = stripped.split()
        if len(tokens) == 2:
            parameters.append(
                {"line": idx, "key": tokens[0], "index": None, "value": tokens[1], "style": "space"}
            )
        elif len(tokens) == 3 and re.match(r"^\d+$", tokens[1]):
            parameters.append(
                {
                    "line": idx,
                    "key": tokens[0],
                    "index": tokens[1],
                    "value": tokens[2],
                    "style": "indexed_space",
                }
            )
        elif len(tokens) >= 2:
            parameters.append(
                {
                    "line": idx,
                    "key": tokens[0],
                    "index": None,
                    "value": " ".join(tokens[1:]),
                    "style": "space",
                }
            )

    return {
        "file_path": str(path),
        "format": "rtm_ascii",
        "is_editable_ascii": True,
        "line_count": len(lines),
        "parameter_count": len(parameters),
        "parameters": parameters,
    }


def update_rtm_parameter(
    file_path: str,
    parameter_name: str,
    new_value: str | int | float,
    output_path: str | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """Safely update an ASCII PAM-RTM parameter line, preserving comments and formatting."""
    src_path = Path(file_path).expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"RTM parameter file not found: {src_path}")

    sample = src_path.read_bytes()[:4096]
    if _is_binary_bytes(sample):
        raise ValueError(f"Cannot edit binary file '{src_path.name}' as ASCII parameters.")

    raw_text = src_path.read_text(encoding="utf-8", errors="replace")
    lines = raw_text.splitlines(keepends=True)
    target_key = parameter_name.strip()
    new_val_str = str(new_value).strip()

    edited_line: int | None = None
    old_val: str | None = None

    for idx, raw in enumerate(lines):
        body = raw.rstrip("\r\n")
        # Preserve inline `#` comment if any
        comment_part = ""
        code_part = body
        if "#" in body and not body.lstrip().startswith("#"):
            hash_pos = body.find("#")
            code_part = body[:hash_pos].rstrip()
            comment_part = "  " + body[hash_pos:]

        stripped = code_part.strip()
        if not stripped or stripped.startswith(("#", "$", "!")):
            continue

        m_arrow = re.match(r"^(\s*)(\S+)(\s*--->\s*)(.+)$", code_part)
        if m_arrow and m_arrow.group(2).lower() == target_key.lower():
            old_val = m_arrow.group(4).strip()
            prefix_part = f"{m_arrow.group(1)}{m_arrow.group(2)}{m_arrow.group(3)}"
            new_body = f"{prefix_part}{new_val_str}{comment_part}"
            lines[idx] = _preserve_line_ending(raw, new_body)
            edited_line = idx + 1
            break

        m_eq = re.match(r"^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*)(.+)$", code_part)
        if m_eq and m_eq.group(2).lower() == target_key.lower():
            old_val = m_eq.group(4).strip()
            prefix_part = f"{m_eq.group(1)}{m_eq.group(2)}{m_eq.group(3)}"
            new_body = f"{prefix_part}{new_val_str}{comment_part}"
            lines[idx] = _preserve_line_ending(raw, new_body)
            edited_line = idx + 1
            break

        m_colon = re.match(r"^(\s*)([A-Za-z0-9_.-]+)(\s*:\s*)(.+)$", code_part)
        if m_colon and m_colon.group(2).lower() == target_key.lower():
            old_val = m_colon.group(4).strip()
            prefix_part = f"{m_colon.group(1)}{m_colon.group(2)}{m_colon.group(3)}"
            new_body = f"{prefix_part}{new_val_str}{comment_part}"
            lines[idx] = _preserve_line_ending(raw, new_body)
            edited_line = idx + 1
            break

        m_idx = re.match(r"^(\s*)(\S+)(\s+\d+\s+)(\S.*)$", code_part)
        if m_idx and m_idx.group(2).lower() == target_key.lower():
            old_val = m_idx.group(4).strip()
            prefix_part = f"{m_idx.group(1)}{m_idx.group(2)}{m_idx.group(3)}"
            new_body = f"{prefix_part}{new_val_str}{comment_part}"
            lines[idx] = _preserve_line_ending(raw, new_body)
            edited_line = idx + 1
            break

        m_space = re.match(r"^(\s*)(\S+)(\s+)(.+)$", code_part)
        if m_space and m_space.group(2).lower() == target_key.lower():
            old_val = m_space.group(4).strip()
            prefix_part = f"{m_space.group(1)}{m_space.group(2)}{m_space.group(3)}"
            new_body = f"{prefix_part}{new_val_str}{comment_part}"
            lines[idx] = _preserve_line_ending(raw, new_body)
            edited_line = idx + 1
            break

    if edited_line is None:
        raise KeyError(f"Parameter '{target_key}' not found in '{src_path.name}'.")

    new_text = "".join(lines)
    dest_path = Path(output_path).expanduser().resolve() if output_path else src_path
    backup_path: Path | None = None

    if dest_path == src_path and create_backup:
        backup_path = Path(f"{src_path}.bak")
        shutil.copy2(src_path, backup_path)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(new_text, encoding="utf-8")

    diff = "".join(
        difflib.unified_diff(
            raw_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(src_path),
            tofile=str(dest_path),
        )
    )

    return {
        "file_path": str(dest_path),
        "source_path": str(src_path),
        "backup_path": str(backup_path) if backup_path else None,
        "parameter": target_key,
        "old_value": old_val,
        "new_value": new_val_str,
        "line_number": edited_line,
        "diff": diff,
    }
