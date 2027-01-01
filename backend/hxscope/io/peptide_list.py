"""Flexible tabular Peptide List importer with interactive column mapping."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional

import numpy as np

if TYPE_CHECKING:
    import pandas as pd

from hxscope.core.chemistry import (
    clean_sequence,
    max_exchangeable_amides,
    monoisotopic_mz,
)
from hxscope.core.isotopes import (
    natural_isotope_distribution,
    theoretical_natural_centroid_mz,
)
from hxscope.io.fasta import locate_peptide_in_protein
from hxscope.models import PeptideTarget

RTUnit = Literal["min", "sec", "auto"]
DuplicatePolicy = Literal["keep_first", "average_rt", "keep_all"]


@dataclass
class PeptideColumnMapping:
    """User-selected column names from an arbitrary peptide list file."""

    sequence: str
    start: Optional[str] = None
    end: Optional[str] = None
    charge: Optional[str] = None
    rt: Optional[str] = None
    protein: Optional[str] = None
    rt_unit: RTUnit = "auto"
    default_charges: list[int] = field(default_factory=lambda: [1, 2, 3])
    duplicate_policy: DuplicatePolicy = "keep_first"
    sheet_name: Optional[str] = None
    delimiter: Optional[str] = None


@dataclass
class PeptideListPreview:
    """Preview payload returned to the Import Wizard for column selection."""

    columns: list[str]
    sample_rows: list[dict[str, str]]
    total_rows: int
    suggested_mapping: dict[str, Optional[str]]
    suggested_rt_unit: Literal["min", "sec"]
    sheet_names: list[str] = field(default_factory=list)
    detected_delimiter: Optional[str] = None


@dataclass
class PeptideImportReport:
    """Validated peptide targets and import diagnostics."""

    targets: list[PeptideTarget]
    total_input_rows: int
    accepted_targets: int
    skipped_rows: int
    duplicate_rows_collapsed: int
    resolved_rt_unit: Literal["min", "sec"]
    warnings: list[str] = field(default_factory=list)
    tims_scans: dict[str, dict[str, float]] = field(default_factory=dict)


_COLUMN_PATTERNS: dict[str, list[str]] = {
    "sequence": [
        r"^seq(uence)?$",
        r"^peptide(_?seq(uence)?)?$",
        r"^stripped_?seq",
        r"^modified_?seq",
    ],
    "start": [r"^start(_?(pos|res|idx))?$", r"^begin$", r"^from$", r"^res_?start$"],
    "end": [r"^end(_?(pos|res|idx))?$", r"^stop$", r"^to$", r"^res_?end$"],
    "charge": [r"^z$", r"^charge(_?state)?$", r"^precursor_?charge$"],
    "rt": [
        r"^rt(_?(min|sec|apex|center|time))?$",
        r"^retention(_?time)?",
        r"^apex_?time$",
        r"^elution(_?(time|sec|min))?$",
        r"^center_?rt$",
    ],
    "protein": [r"^protein(_?(id|name))?$", r"^accession$"],
}


def _detect_delimiter(path: Path) -> str:
    """Auto-detect delimiter for CSV/TSV/TXT files."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        sample_lines = []
        for _ in range(25):
            line = fh.readline()
            if not line:
                break
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                sample_lines.append(line)
    sample = "".join(sample_lines)
    if not sample:
        return ","

    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;| ")
        return dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in ("\t", ",", ";", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else ","


def _count_leading_comment_lines(path: Path) -> int:
    """Count full-line comments starting with '#' at the top of a file.

    Avoids passing ``comment='#'`` to pandas, which would truncate MS headers
    containing '#' inside column names (e.g. ``compound #``, ``# fragment matches``).
    """
    skip = 0
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                skip += 1
            else:
                break
    return skip


def _read_raw_dataframe(
    path: str | Path,
    sheet_name: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> tuple[pd.DataFrame, list[str], Optional[str]]:
    """Read any CSV, TSV, TXT, or Excel file into a pandas DataFrame."""
    import pandas as pd

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Peptide list file not found: {p}")

    suffix = p.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        xl = pd.ExcelFile(p)
        sheets = list(xl.sheet_names)
        chosen = sheet_name if sheet_name in sheets else sheets[0]
        df = pd.read_excel(xl, sheet_name=chosen)
        df.columns = [str(c).strip() for c in df.columns]
        return df, sheets, None

    delim = delimiter or _detect_delimiter(p)
    skip = _count_leading_comment_lines(p)
    if delim == " ":
        df = pd.read_csv(p, sep=r"\s+", engine="python", skiprows=skip, encoding="utf-8-sig")
    else:
        df = pd.read_csv(p, sep=delim, skiprows=skip, encoding="utf-8-sig")
    df.columns = [str(c).strip() for c in df.columns]
    return df, [], delim


def guess_column_mapping(columns: list[str]) -> dict[str, Optional[str]]:
    """Heuristically guess Sequence/Start/End/Charge/RT/Protein column names."""
    guessed: dict[str, Optional[str]] = {k: None for k in _COLUMN_PATTERNS}
    used: set[str] = set()

    for field_name, patterns in _COLUMN_PATTERNS.items():
        for pat in patterns:
            regex = re.compile(pat, re.IGNORECASE)
            for col in columns:
                if col in used:
                    continue
                if regex.search(col.strip()):
                    guessed[field_name] = col
                    used.add(col)
                    break
            if guessed[field_name] is not None:
                break
    return guessed


def guess_rt_unit(rt_values: list[float], col_name: Optional[str] = None) -> Literal["min", "sec"]:
    """Guess whether RT values are in minutes or seconds."""
    if col_name:
        low = col_name.lower()
        if "sec" in low or "(s)" in low or low.endswith("_s"):
            return "sec"
        if "min" in low or "(m)" in low or low.endswith("_m"):
            return "min"
    clean = [v for v in rt_values if np.isfinite(v) and v > 0]
    if not clean:
        return "min"
    # Typical LC gradients are 5-90 minutes (300-5400 seconds)
    return "sec" if float(np.median(clean)) > 120.0 else "min"


def preview_peptide_list(
    path: str | Path,
    max_rows: int = 20,
    sheet_name: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> PeptideListPreview:
    """Inspect an arbitrary peptide table and suggest column mappings."""
    import pandas as pd

    df, sheets, delim = _read_raw_dataframe(path, sheet_name=sheet_name, delimiter=delimiter)
    cols = list(df.columns)
    suggested = guess_column_mapping(cols)

    rt_col = suggested.get("rt")
    rt_vals: list[float] = []
    if rt_col and rt_col in df.columns:
        rt_vals = pd.to_numeric(df[rt_col], errors="coerce").dropna().tolist()
    rt_unit = guess_rt_unit(rt_vals, col_name=rt_col)

    preview_df = df.head(max_rows).fillna("")
    sample_rows = [
        {col: str(row[col]) for col in cols} for _, row in preview_df.iterrows()
    ]
    return PeptideListPreview(
        columns=cols,
        sample_rows=sample_rows,
        total_rows=len(df),
        suggested_mapping=suggested,
        suggested_rt_unit=rt_unit,
        sheet_names=sheets,
        detected_delimiter=delim,
    )


def _parse_charge(val: object) -> Optional[int]:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    s = str(val).strip()
    if not s:
        return None
    m = re.search(r"(\d+)", s)
    if not m:
        return None
    z = int(m.group(1))
    return z if 1 <= z <= 20 else None


def _parse_optional_int(val: object) -> Optional[int]:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    try:
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return None


def _parse_optional_float(val: object) -> Optional[float]:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    try:
        v = float(str(val).strip())
        return v if np.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def load_peptide_list(
    path: str | Path,
    mapping: PeptideColumnMapping,
    protein_sequence: Optional[str] = None,
    nterm_fast_exchange: int = 1,
) -> PeptideImportReport:
    """Load and validate an arbitrary peptide list using explicit column mapping."""
    import pandas as pd

    df, _, _ = _read_raw_dataframe(
        path, sheet_name=mapping.sheet_name, delimiter=mapping.delimiter
    )

    if mapping.sequence not in df.columns:
        raise ValueError(
            f"Mapped Sequence column {mapping.sequence!r} not found in columns {list(df.columns)}"
        )

    for opt_name, col in (
        ("Start", mapping.start),
        ("End", mapping.end),
        ("Charge", mapping.charge),
        ("RT", mapping.rt),
        ("Protein", mapping.protein),
    ):
        if col is not None and col not in df.columns:
            raise ValueError(
                f"Mapped {opt_name} column {col!r} not found in columns {list(df.columns)}"
            )

    # Determine RT unit
    resolved_rt_unit: Literal["min", "sec"] = "min"
    if mapping.rt is not None:
        if mapping.rt_unit == "auto":
            rt_vals = pd.to_numeric(df[mapping.rt], errors="coerce").dropna().tolist()
            resolved_rt_unit = guess_rt_unit(rt_vals, col_name=mapping.rt)
        else:
            resolved_rt_unit = mapping.rt_unit

    warnings: list[str] = []
    skipped = 0
    raw_entries: list[dict] = []
    # Matched precursor scan numbers are on the instrument axis, unlike exported 1/K0.
    scan_columns = {col: col[len("TIMS scan ["):-1] for col in df.columns
                    if isinstance(col, str) and col.startswith("TIMS scan [") and col.endswith("]")}

    prot_upper = protein_sequence.upper().strip() if protein_sequence else None

    for row_idx, row in df.iterrows():
        raw_seq = row[mapping.sequence]
        if raw_seq is None or (isinstance(raw_seq, float) and np.isnan(raw_seq)):
            skipped += 1
            continue
        try:
            seq = clean_sequence(str(raw_seq))
        except ValueError as exc:
            skipped += 1
            if len(warnings) < 25:
                warnings.append(f"Row {int(row_idx) + 1}: {exc}")
            continue

        start = _parse_optional_int(row[mapping.start]) if mapping.start else None
        end = _parse_optional_int(row[mapping.end]) if mapping.end else None

        if (start is None or end is None) and prot_upper:
            matches = locate_peptide_in_protein(seq, prot_upper)
            if len(matches) == 1:
                start, end = matches[0]
            elif len(matches) > 1:
                start, end = matches[0]
                if len(warnings) < 25:
                    warnings.append(
                        f"Sequence {seq} matched {len(matches)} positions in FASTA; using {start}-{end}."
                    )

        rt_min: Optional[float] = None
        if mapping.rt:
            rt_val = _parse_optional_float(row[mapping.rt])
            if rt_val is not None:
                rt_min = rt_val / 60.0 if resolved_rt_unit == "sec" else rt_val

        protein = (
            str(row[mapping.protein]).strip()
            if mapping.protein and pd.notna(row[mapping.protein])
            else None
        )

        if mapping.charge:
            z = _parse_charge(row[mapping.charge])
            if z is None:
                skipped += 1
                if len(warnings) < 25:
                    warnings.append(f"Row {int(row_idx) + 1}: invalid charge {row[mapping.charge]!r}")
                continue
            charges = [z]
        else:
            charges = sorted(set(int(c) for c in mapping.default_charges if c >= 1))

        for z in charges:
            raw_entries.append(
                {
                    "sequence": seq,
                    "charge": z,
                    "start": start,
                    "end": end,
                    "rt_min": rt_min,
                    "protein": protein,
                    "scans": {group: scan for col, group in scan_columns.items()
                              if (scan := _parse_optional_float(row[col])) is not None and scan >= 0},
                }
            )

    # Deduplicate according to policy
    collapsed = 0
    deduped: list[dict] = []
    if mapping.duplicate_policy == "keep_all":
        deduped = raw_entries
    else:
        grouped: dict[tuple[str, int], list[dict]] = {}
        order: list[tuple[str, int]] = []
        for entry in raw_entries:
            key = (entry["sequence"], entry["charge"])
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(entry)

        for key in order:
            items = grouped[key]
            collapsed += len(items) - 1
            base = dict(items[0])
            if mapping.duplicate_policy == "average_rt":
                rts = [it["rt_min"] for it in items if it["rt_min"] is not None]
                base["rt_min"] = float(np.mean(rts)) if rts else None
            deduped.append(base)

    # Sort cleanly by (start, end, sequence, charge)
    deduped.sort(
        key=lambda d: (
            d["start"] if d["start"] is not None else 10**9,
            d["end"] if d["end"] is not None else 10**9,
            d["sequence"],
            d["charge"],
        )
    )

    # Build enriched PeptideTarget objects with exact chemistry & natural envelopes
    targets: list[PeptideTarget] = []
    for pid, entry in enumerate(deduped, start=1):
        seq = entry["sequence"]
        z = entry["charge"]
        p0 = natural_isotope_distribution(seq, charge=z)
        targets.append(
            PeptideTarget(
                peptide_id=pid,
                sequence=seq,
                charge=z,
                start=entry["start"],
                end=entry["end"],
                input_rt_min=entry["rt_min"],
                protein=entry["protein"],
                monoisotopic_mz=monoisotopic_mz(seq, z),
                max_exchangeable=max_exchangeable_amides(seq, nterm_fast_exchange),
                natural_envelope=[float(x) for x in p0],
                natural_centroid_mz=theoretical_natural_centroid_mz(seq, z),
            )
        )

    return PeptideImportReport(
        targets=targets,
        tims_scans={str(pid): entry["scans"] for pid, entry in enumerate(deduped, 1) if entry["scans"]},
        total_input_rows=len(df),
        accepted_targets=len(targets),
        skipped_rows=skipped,
        duplicate_rows_collapsed=collapsed,
        resolved_rt_unit=resolved_rt_unit,
        warnings=warnings,
    )


def parse_peptides_text(
    text: str,
    *,
    protein_sequence: Optional[str] = None,
    default_charges: Optional[list[int]] = None,
    nterm_fast_exchange: int = 1,
    start_peptide_id: int = 1,
) -> tuple[list[PeptideTarget], list[str]]:
    """Parse pasted peptide lines (`SEQ`, `SEQ, charge`, or `SEQ, charge, rt_min`)."""
    charges_default = sorted(set(int(c) for c in (default_charges or [1, 2, 3]) if 1 <= int(c) <= 20))
    if not charges_default:
        charges_default = [2]

    prot_upper = protein_sequence.upper().strip() if protein_sequence else None
    warnings: list[str] = []
    seen: set[tuple[str, int]] = set()
    targets: list[PeptideTarget] = []
    next_id = int(start_peptide_id)

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[\t,;]+|\s+", line) if p.strip()]
        if not parts:
            continue
        # Skip obvious header lines
        if parts[0].lower() in {"sequence", "peptide", "seq"}:
            continue
        try:
            seq = clean_sequence(parts[0])
        except ValueError as exc:
            warnings.append(f"Line {line_no}: {exc}")
            continue

        z_parsed = _parse_charge(parts[1]) if len(parts) >= 2 else None
        rt_min = _parse_optional_float(parts[2]) if len(parts) >= 3 else None
        if len(parts) == 2 and z_parsed is None:
            # Handle `SEQUENCE  5.4` where second token is a float RT
            rt_maybe = _parse_optional_float(parts[1])
            if rt_maybe is not None and "." in parts[1]:
                rt_min = rt_maybe

        start = None
        end = None
        if prot_upper:
            matches = locate_peptide_in_protein(seq, prot_upper)
            if matches:
                start, end = matches[0]

        z_list = [z_parsed] if z_parsed is not None else charges_default
        for z in z_list:
            key = (seq, z)
            if key in seen:
                continue
            seen.add(key)
            p0 = natural_isotope_distribution(seq, charge=z)
            targets.append(
                PeptideTarget(
                    peptide_id=next_id,
                    sequence=seq,
                    charge=z,
                    start=start,
                    end=end,
                    input_rt_min=rt_min,
                    protein=None,
                    monoisotopic_mz=monoisotopic_mz(seq, z),
                    max_exchangeable=max_exchangeable_amides(seq, nterm_fast_exchange),
                    natural_envelope=[float(x) for x in p0],
                    natural_centroid_mz=theoretical_natural_centroid_mz(seq, z),
                )
            )
            next_id += 1

    return targets, warnings
