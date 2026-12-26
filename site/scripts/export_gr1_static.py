"""Export the curated 16-peptide GR1 demo project into a compact static JSON bundle.

The output (`site/public/gr1-demo-data.json`) allows `site/demo.html` to run the
full HXScope workspace 100% client-side on Cloudflare Pages with zero backend
server, while preserving real Bruker Q-TOF GR1 measurements, fine MS1 profiles,
Uptake Grid, and precomputed PFNet overlays.

Usage:
    backend/.venv/bin/python site/scripts/export_gr1_static.py
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hxscope.api.analysis import build_analysis_router
from hxscope.api.state import ProjectSession
from hxscope.core.isotopes import natural_isotope_distribution

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SEED = ROOT / "site" / "demo_data" / "gr1_demo.hdxproj"
DEFAULT_OUT = ROOT / "site" / "public" / "gr1-demo-data.json"


def _rfloat(val: Any, ndigits: int = 5) -> Any:
    if isinstance(val, bool) or val is None:
        return val
    if isinstance(val, float):
        return round(val, ndigits)
    return val


def _rlist(vals: list[float], ndigits: int) -> list[int | float]:
    if ndigits == 0:
        return [int(round(v)) for v in vals]
    return [round(float(v), ndigits) for v in vals]


def _round_obj(obj: Any, ndigits: int = 5) -> Any:
    if isinstance(obj, dict):
        return {k: _round_obj(v, ndigits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_obj(v, ndigits) for v in obj]
    return _rfloat(obj, ndigits)


def export_gr1_static(
    seed_dir: Path = DEFAULT_SEED,
    out_path: Path = DEFAULT_OUT,
) -> dict[str, Any]:
    if not (seed_dir / "project.sqlite").is_file():
        raise FileNotFoundError(
            f"Curated GR1 demo bundle not found at {seed_dir}. "
            "Run site/scripts/export_gr1_demo.py first."
        )

    app = FastAPI()
    app.state.session = ProjectSession(seed_dir)
    app.include_router(build_analysis_router())
    client = TestClient(app)

    proj = _round_obj(client.get("/api/project").json(), 5)
    grid = _round_obj(client.get("/api/uptake-grid").json(), 5)

    # Normalize demo metadata and clear filesystem path for public static bundle
    proj["name"] = "GR1_HX_Demo"
    proj["project_dir"] = "GR1_HX_Demo.hdxproj"
    proj["pfnet_available"] = False
    proj["pfnet_root"] = None

    peptides: dict[str, Any] = {}
    natural_dists: dict[str, list[float]] = {}

    for p in proj["peptides"]:
        pid = int(p["peptide_id"])
        detail = client.get(f"/api/peptides/{pid}").json()

        # Store compact theoretical natural (0s) isotope distribution for client-side refitting
        p0 = natural_isotope_distribution(p["sequence"], charge=int(p["charge"]))
        natural_dists[str(pid)] = [round(float(v), 6) for v in p0.tolist()]

        for row in detail["rows"]:
            xic = row["xic"]
            xic["rts"] = _rlist(xic["rts"], 4)
            xic["intensities"] = _rlist(xic["intensities"], 0)
            # Deduplicate ref XIC traces: the client restores them from the matching
            # reference row in the same reference_group.
            xic["ref_rts"] = []
            xic["ref_intensities"] = []

            env = row["envelope"]
            env["isotope_mzs"] = _rlist(env["isotope_mzs"], 4)
            env["observed_intensities"] = _rlist(env["observed_intensities"], 0)
            env["fitted_intensities"] = _rlist(env["fitted_intensities"], 0)
            env["residuals"] = _rlist(env["residuals"], 0)
            env["raw_mz"] = _rlist(env["raw_mz"], 4)
            env["raw_intensity"] = _rlist(env["raw_intensity"], 0)
            env["observed_centroid_mz"] = _rfloat(env["observed_centroid_mz"], 5)
            env["fitted_centroid_mz"] = _rfloat(env["fitted_centroid_mz"], 5)
            env["r2"] = _rfloat(env["r2"], 4)
            env["cosine"] = _rfloat(env["cosine"], 4)
            if env.get("bimodal_low_d") is not None:
                env["bimodal_low_d"] = _rfloat(env["bimodal_low_d"], 4)
            if env.get("bimodal_high_d") is not None:
                env["bimodal_high_d"] = _rfloat(env["bimodal_high_d"], 4)
            if env.get("bimodal_high_fraction") is not None:
                env["bimodal_high_fraction"] = _rfloat(env["bimodal_high_fraction"], 4)
            if env.get("pfnet"):
                pf = env["pfnet"]
                pf["normalized"] = _rlist(pf["normalized"], 5)
                pf["intensities"] = _rlist(pf["intensities"], 0)
                pf["centroid_mz"] = _rfloat(pf["centroid_mz"], 5)
                pf["uptake_da"] = _rfloat(pf["uptake_da"], 4)
                pf["ae"] = _rfloat(pf["ae"], 4)
                pf["delta_d"] = _rfloat(pf["delta_d"], 4)

            row["measurement"] = _round_obj(row["measurement"], 5)
            if row.get("rt_range") is not None:
                row["rt_range"] = _round_obj(row["rt_range"], 4)
            if row.get("ref_centroid_mz") is not None:
                row["ref_centroid_mz"] = _rfloat(row["ref_centroid_mz"], 5)
            if row.get("ref_apex_rt") is not None:
                row["ref_apex_rt"] = _rfloat(row["ref_apex_rt"], 4)
            if row.get("input_rt_min") is not None:
                row["input_rt_min"] = _rfloat(row["input_rt_min"], 4)

        detail["peptide"] = _round_obj(detail["peptide"], 5)
        detail["shared_rt_range"] = _round_obj(detail["shared_rt_range"], 4)
        detail["shared_mz_range"] = _round_obj(detail["shared_mz_range"], 4)
        detail["ref_centroid_mz"] = _rfloat(detail["ref_centroid_mz"], 5)
        detail["ref_apex_rt"] = _rfloat(detail["ref_apex_rt"], 4)
        detail["input_rt_min"] = _rfloat(detail["input_rt_min"], 4)
        detail["fd_uptake_da"] = _rfloat(detail["fd_uptake_da"], 4)
        detail["fd_uptake_pct"] = _rfloat(detail["fd_uptake_pct"], 3)
        detail["pfnet_mean_ae"] = _rfloat(detail["pfnet_mean_ae"], 4)
        detail["pfnet_max_ae"] = _rfloat(detail["pfnet_max_ae"], 4)
        detail["raw_uptake"] = _round_obj(detail["raw_uptake"], 4)

        peptides[str(pid)] = detail

    bundle = {
        "schema_version": 1,
        "project": proj,
        "uptake_grid": grid,
        "peptides": peptides,
        "natural_dists": natural_dists,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(bundle, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    out_path.write_bytes(raw)
    gz = gzip.compress(raw, compresslevel=9)
    print(
        f"Exported {len(peptides)} peptides ({sum(len(d['rows']) for d in peptides.values())} rows) "
        f"-> {out_path} ({len(raw) / 1024:.1f} KB raw, {len(gz) / 1024:.1f} KB gzip)"
    )
    return bundle


if __name__ == "__main__":
    export_gr1_static()
