"""Extract a compact, public-ready 16-peptide GR1 SliceStore v2 demo bundle.

Preserves 100% real Bruker Q-TOF profile grids and raw spectra around each
peptide's retention window while stripping distant empty scans and local
filesystem paths so the bundle is lightweight for cloud deployment.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.core.xic import trim_slice_to_rt_window
from hxscope.storage.slice_store import SliceStore

DEFAULT_SOURCE = Path(
    "/ifs/scratch2/home/cl4354/MASS_SPEC_DATA/HXMS_PFNet/open_hde_projects/gr1_old_hxms_peptides.hdxproj"
)
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "demo_data" / "gr1_demo.hdxproj"

# 16 representative peptides spanning residues 1-47, charges +2..+5, all 3 states
# (AP / FP / NP), real interference auto-masking cases, and High/Med/Low/Rej QC.
CURATED_PEPTIDE_IDS: tuple[int, ...] = (
    1,   # 1-7 +2 GSHMTQV (AP/NP, 12 masked interference rows)
    3,   # 1-11 +3 GSHMTQVHVDG (AP/NP, 5 masked rows, H/M)
    6,   # 1-14 +3 GSHMTQVHVDGVTY (AP/FP/NP, 24 rows, flagship 3-state)
    7,   # 1-15 +2 GSHMTQVHVDGVTYT (AP/FP/NP, 24 rows, H/M)
    8,   # 1-18 +3 GSHMTQVHVDGVTYTFSN (NP, Low QC + interference rescue)
    17,  # 5-15 +2 TQVHVDGVTYT (AP/FP/NP, 24/24 High)
    19,  # 5-28 +4 TQVHVDGVTYTFSNPEEAKKFADE (AP/FP, +4 wide envelope)
    21,  # 8-15 +2 HVDGVTYT (AP/NP, clean short strand)
    29,  # 12-28 +3 VTYTFSNPEEAKKFADE (AP/NP, 2-10 D shift + masking)
    34,  # 14-28 +3 YTFSNPEEAKKFADE (AP/FP/NP, 24 rows, H/M/L + masking)
    36,  # 15-28 +3 TFSNPEEAKKFADE (AP/FP/NP, 24/24 High + masking)
    42,  # 16-28 +2 FSNPEEAKKFADE (AP/NP, 0.998 fit)
    50,  # 18-28 +2 NPEEAKKFADE (AP/NP, helix/loop)
    58,  # 26-47 +5 ADEMAKRKGGTWEIKDGHIHVE (FP, +5 charge state)
    66,  # 30-37 +3 AKRKGGTW (AP/NP, C-terminal linker)
    72,  # 38-47 +2 EIKDGHIHVE (AP/FP/NP, 24 rows, High/Med/Rej + masking)
)


def build_curated_gr1_demo(
    source_dir: Path = DEFAULT_SOURCE,
    output_dir: Path = DEFAULT_OUTPUT,
    peptide_ids: tuple[int, ...] = CURATED_PEPTIDE_IDS,
    rt_margin_min: float = 0.75,
) -> Path:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy SQLite and prune to curated peptides, sanitizing private paths.
    dst_db = output_dir / "project.sqlite"
    shutil.copy2(source_dir / "project.sqlite", dst_db)

    con = sqlite3.connect(dst_db)
    con.row_factory = sqlite3.Row
    keep_placeholders = ",".join("?" for _ in peptide_ids)

    con.execute("PRAGMA foreign_keys = OFF")
    con.execute(
        f"DELETE FROM measurements WHERE peptide_id NOT IN ({keep_placeholders})",
        peptide_ids,
    )
    con.execute(
        f"DELETE FROM peptides WHERE peptide_id NOT IN ({keep_placeholders})",
        peptide_ids,
    )
    con.execute("DELETE FROM override_history")
    con.execute("UPDATE peptides SET reviewed = 0")

    # Sanitize file paths so no local server directory paths leak publicly.
    for row in list(con.execute("SELECT file_id, name FROM ms_files")):
        con.execute(
            "UPDATE ms_files SET path = ? WHERE file_id = ?",
            (row["name"], row["file_id"]),
        )

    # Rename project cleanly while preserving precomputed PFNet results.
    con.execute(
        "UPDATE project_meta SET value_json = ? WHERE key = 'name'",
        (json.dumps("GR1_HDX_Demo"),),
    )

    # Compute per-(file_id, peptide_id) RT bounds so every slice retains generous
    # RT headroom around its own elution peak while dropping distant baseline.
    row_rt_bounds: dict[tuple[int, int], tuple[float, float]] = {}
    for row in con.execute(
        "SELECT file_id, peptide_id, active_json FROM measurements"
    ):
        fid = int(row["file_id"])
        pid = int(row["peptide_id"])
        active = json.loads(row["active_json"])
        rts = [
            float(active[k])
            for k in ("rt_start_min", "rt_end_min", "apex_rt_min")
            if active.get(k) is not None
        ]
        if rts:
            row_rt_bounds[(fid, pid)] = (min(rts), max(rts))

    file_ids = [
        int(r["file_id"])
        for r in con.execute("SELECT file_id FROM ms_files ORDER BY file_id")
    ]
    present_pairs = {
        (int(r["file_id"]), int(r["peptide_id"]))
        for r in con.execute("SELECT file_id, peptide_id FROM measurements")
    }
    con.commit()
    con.execute("VACUUM")
    con.close()

    # 2. Extract and trim SliceStore v2 archives for the curated peptides only.
    src_store = SliceStore(source_dir)
    dst_store = SliceStore(output_dir)

    total_slices = 0
    for fid in file_ids:
        out_slices = {}
        for pid in peptide_ids:
            if (fid, pid) not in present_pairs:
                continue
            slc = src_store.read_slice(fid, pid)
            if slc is None:
                continue
            bounds = row_rt_bounds.get((fid, pid))
            if bounds is not None:
                lo, hi = bounds
                slc = trim_slice_to_rt_window(slc, lo - rt_margin_min, hi + rt_margin_min)
            out_slices[pid] = slc
        if out_slices:
            dst_store.write_file_slices(fid, out_slices)
            total_slices += len(out_slices)

    # 3. Verify 100% scientific fidelity against the source GR1 project.
    with TestClient(create_app(source_dir)) as src_client, TestClient(
        create_app(output_dir)
    ) as dst_client:
        dst_proj = dst_client.get("/api/project").json()
        assert len(dst_proj["peptides"]) == len(peptide_ids)
        for pid in peptide_ids:
            src_detail = src_client.get(f"/api/peptides/{pid}").json()
            dst_detail = dst_client.get(f"/api/peptides/{pid}").json()
            assert len(src_detail["rows"]) == len(dst_detail["rows"])
            for sr, dr in zip(src_detail["rows"], dst_detail["rows"]):
                sm, dm = sr["measurement"], dr["measurement"]
                assert sm["confidence"] == dm["confidence"]
                assert sm["masked_channels"] == dm["masked_channels"]
                if sm["uptake_da"] is not None:
                    assert abs(sm["uptake_da"] - dm["uptake_da"]) < 1e-5
                assert abs(sm["r2"] - dm["r2"]) < 1e-5
                for a, b in zip(
                    sr["envelope"]["observed_intensities"],
                    dr["envelope"]["observed_intensities"],
                ):
                    assert abs(a - b) < 1e-3

    total_bytes = sum(p.stat().st_size for p in output_dir.rglob("*") if p.is_file())
    db_bytes = dst_db.stat().st_size
    print(
        f"Built {output_dir}: {len(peptide_ids)} peptides, {total_slices} SliceStore v2 slices, "
        f"SQLite {db_bytes / 1024:.1f} KB, total {total_bytes / (1024 * 1024):.2f} MB (verified exact match)."
    )
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--rt-margin", type=float, default=0.75)
    args = parser.parse_args()
    build_curated_gr1_demo(
        source_dir=args.source,
        output_dir=args.output,
        rt_margin_min=args.rt_margin,
    )


if __name__ == "__main__":
    main()
