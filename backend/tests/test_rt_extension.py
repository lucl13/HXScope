"""Tests for on-demand per-file RT cache extension, slice merging, and Sync RT auto-extension."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import pytest

from hxscope.api.app import create_app
from hxscope.core.xic import PeptideSlice, merge_peptide_slices
from hxscope.io.fasta import FastaEntry
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.models import AnalysisConfig
from hxscope.pipeline import InputFileEntry, build_project
from hxscope.storage import slice_store
from hxscope.storage.slice_store import SliceStore
from tests.synthetic_ms import SyntheticPeptideSignal, write_synthetic_mzxml


PROTEIN_SEQ = "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKRKGGTWEIKDGHIHVE"


def _make_slice(
    rts: list[float],
    *,
    peptide_id: int = 1,
    file_id: int = 2,
    charge: int = 2,
    with_profile: bool = False,
) -> PeptideSlice:
    n = len(rts)
    iso = np.array([500.0, 500.5, 501.0], dtype=np.float64)
    ch = np.arange(n * 3, dtype=np.float32).reshape((n, 3)) + 1.0
    al = np.ones((n, 2), dtype=np.float32)
    raw_mz_list = []
    raw_int_list = []
    offsets = [0]
    for i, rt in enumerate(rts):
        raw_mz_list.append(np.array([500.0 + i * 0.01, 500.5 + i * 0.01], dtype=np.float32))
        raw_int_list.append(np.array([rt * 10.0, rt * 20.0], dtype=np.float32))
        offsets.append(offsets[-1] + 2)
    prof = (
        np.full((n, 3, 4), 2.5, dtype=np.float32)
        if with_profile
        else None
    )
    return PeptideSlice(
        peptide_id=peptide_id,
        file_id=file_id,
        charge=charge,
        isotope_mzs=iso,
        scan_rts=np.asarray(rts, dtype=np.float32),
        channel_intensities=ch,
        aliasing_intensities=al,
        raw_offsets=np.asarray(offsets, dtype=np.int32),
        raw_mz=np.concatenate(raw_mz_list) if raw_mz_list else np.empty(0, dtype=np.float32),
        raw_intensity=np.concatenate(raw_int_list) if raw_int_list else np.empty(0, dtype=np.float32),
        profile_grids=prof,
        is_centroided=not with_profile,
    )


def test_archive_update_copies_untouched_blocks(tmp_path, monkeypatch):
    store = SliceStore(tmp_path)
    initial = {i: _make_slice([1, 2], peptide_id=i, with_profile=i == 3) for i in (1, 2, 3)}
    path = store.append_peptides_to_file_slices(2, initial)

    def blocks():
        with path.open("rb") as fh:
            index = store._read_index(fh)
            data = path.read_bytes()
            return {pid: data[start:start + size] for pid, (start, size) in index.items()}

    before = blocks()
    packed = []
    pack = slice_store._pack_slice

    def record(slc):
        packed.append(slc.peptide_id)
        return pack(slc)

    with monkeypatch.context() as patch:
        patch.setattr(slice_store, "_pack_slice", record)
        patch.setattr(slice_store, "_unpack_slice", lambda _: pytest.fail("Decoded an old block"))
        store.append_peptides_to_file_slices(
            2, {i: _make_slice([1, 2, 3], peptide_id=i) for i in (2, 4)}
        )
    assert packed == [2, 4]
    after = blocks()
    for pid in (1, 3):
        assert before[pid] == after[pid]
    assert store.read_slice(2, 3).profile_grids is not None
    np.testing.assert_array_equal(store.read_slice(2, 2).scan_rts, [1, 2, 3])
    SliceStore(tmp_path).validate(2, {1, 2, 3, 4})


def test_archive_update_failure_preserves_original(tmp_path, monkeypatch):
    store = SliceStore(tmp_path)
    path = store.write_file_slices(2, {1: _make_slice([1, 2])})
    before = path.read_bytes()

    def fail(_):
        raise OSError("Write failed")

    monkeypatch.setattr(slice_store, "_pack_slice", fail)
    with pytest.raises(OSError, match="Write failed"):
        store.append_peptides_to_file_slices(2, {2: _make_slice([3], peptide_id=2)})
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]
    np.testing.assert_array_equal(store.read_slice(2, 1).scan_rts, [1, 2])


def test_merge_peptide_slices_deduplicates_and_preserves_csr_and_profiles() -> None:
    base = _make_slice([5.0, 6.0, 7.0], with_profile=True)
    right = _make_slice([7.0, 8.0, 9.0], with_profile=True)
    merged = merge_peptide_slices(base, right)
    assert np.allclose(merged.scan_rts, [5.0, 6.0, 7.0, 8.0, 9.0])
    assert merged.channel_intensities.shape == (5, 3)
    assert merged.aliasing_intensities.shape == (5, 2)
    assert merged.raw_offsets.tolist() == [0, 2, 4, 6, 8, 10]
    assert merged.profile_grids is not None
    assert merged.profile_grids.shape == (5, 3, 4)

    left = _make_slice([2.0, 3.0, 5.0], with_profile=True)
    merged2 = merge_peptide_slices(merged, left)
    assert np.allclose(merged2.scan_rts, [2.0, 3.0, 5.0, 6.0, 7.0, 8.0, 9.0])
    assert merged2.raw_offsets.tolist() == [0, 2, 4, 6, 8, 10, 12, 14]
    # First scan's raw spectrum corresponds to RT 2.0 (intensities 20, 40)
    assert np.allclose(merged2.raw_intensity[0:2], [20.0, 40.0])
    # Last scan's raw spectrum corresponds to RT 9.0 (intensities 90, 180)
    assert np.allclose(merged2.raw_intensity[12:14], [90.0, 180.0])


def _make_long_gradient_project(
    tmp_path: Path, *, nterm_fast_exchange: int = 1
) -> tuple[Path, dict[str, Path]]:
    pep_csv = tmp_path / "peptides.csv"
    pep_csv.write_text("Sequence,Charge,RT_min\nVHVDGVTYT,2,10.0\n", encoding="utf-8")

    # Full gradient spans 1.0 to 20.0 min; ref peak sits at 10.0 min.
    # With slice_rt_half_width_min=3.0, initial cached slices cover [7.0, 13.0].
    # TP1 has its true peak shifted out to 14.5 min (beyond initial 13.0 min cache).
    ref_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_0s_ref.mzXML",
        [SyntheticPeptideSignal("VHVDGVTYT", 2, 10.0, 0.14, 1.0e5, 0.0, include_ms2=True)],
        is_reference=True,
        rt_start_min=1.0,
        rt_end_min=20.0,
        n_scans=380,
    )
    tp1_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_30s.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 14.5, 0.14, 1.2e5, 0.45),
        ],
        is_reference=False,
        rt_start_min=1.0,
        rt_end_min=20.0,
        n_scans=380,
    )
    tp2_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_300s.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 10.05, 0.14, 1.0e5, 0.60),
            SyntheticPeptideSignal("VHVDGVTYT", 2, 14.5, 0.14, 0.9e5, 0.65),
        ],
        is_reference=False,
        rt_start_min=1.0,
        rt_end_min=20.0,
        n_scans=380,
    )

    proj_dir = tmp_path / "rt_ext_demo.hdxproj"
    build_project(
        project_dir=proj_dir,
        project_name="RtExtDemo",
        peptide_list_path=pep_csv,
        column_mapping=PeptideColumnMapping(sequence="Sequence", charge="Charge", rt="RT_min"),
        input_files=[
            InputFileEntry(str(ref_mzxml), role="reference", state="Apo", timepoint_sec=0.0, replicate=1, reference_group="Apo"),
            InputFileEntry(str(tp1_mzxml), role="deuterated", state="Apo", timepoint_sec=30.0, replicate=1, reference_group="Apo"),
            InputFileEntry(str(tp2_mzxml), role="deuterated", state="Apo", timepoint_sec=300.0, replicate=1, reference_group="Apo"),
        ],
        protein=FastaEntry(name="TestProt", header="TestProt", sequence=PROTEIN_SEQ),
        config=AnalysisConfig(
            default_fit_mode="unimodal", d2o_fraction=0.90, slice_rt_half_width_min=3.0,
            nterm_fast_exchange=nterm_fast_exchange,
        ),
    )
    return proj_dir, {"ref": ref_mzxml, "tp1": tp1_mzxml, "tp2": tp2_mzxml}


def test_extend_rt_preserves_cached_channels_after_settings_change(tmp_path: Path) -> None:
    project, paths = _make_long_gradient_project(tmp_path, nterm_fast_exchange=2)
    with TestClient(create_app(project_dir=project)) as client:
        rows = client.get("/api/peptides/1").json()["rows"]
        fid = next(r["file"]["file_id"] for r in rows if r["file"]["name"] == paths["tp1"].name)
        before = SliceStore(project).read_slice(fid, 1)
        assert before is not None
        settings = client.put("/api/project/settings", json={"nterm_fast_exchange": 1})
        assert settings.status_code == 200
        assert settings.json()["config"]["nterm_fast_exchange"] == 1
        for direction, view in [("left", [7, 11]), ("right", [9, 13])]:
            response = client.post(
                f"/api/peptides/1/files/{fid}/extend-rt",
                json={"direction": direction, "extend_min": 3, "current_rt_range": view},
            )
            assert response.status_code == 200
            assert response.json()["rt_extension"]["added_scans"] > 0

    after = SliceStore(project).read_slice(fid, 1)
    assert after is not None
    np.testing.assert_allclose(
        after.scan_rts[[0, -1]], before.scan_rts[[0, -1]] + [-3, 3],
        atol=np.max(np.diff(before.scan_rts)),
    )
    np.testing.assert_array_equal(after.isotope_mzs, before.isotope_mzs)
    start = np.searchsorted(after.scan_rts, before.scan_rts[0])
    stop = start + len(before.scan_rts)
    for field in ("scan_rts", "channel_intensities", "aliasing_intensities", "profile_grids"):
        original = getattr(before, field)
        if original is not None:
            np.testing.assert_array_equal(getattr(after, field)[start:stop], original)
    lo, hi = after.raw_offsets[[start, stop]]
    np.testing.assert_array_equal(after.raw_offsets[start:stop + 1] - lo, before.raw_offsets)
    np.testing.assert_array_equal(after.raw_mz[lo:hi], before.raw_mz)
    np.testing.assert_array_equal(after.raw_intensity[lo:hi], before.raw_intensity)


def test_extend_rt_single_tp_persists_and_handles_boundaries(tmp_path: Path) -> None:
    proj_dir, paths = _make_long_gradient_project(tmp_path)
    with TestClient(create_app(project_dir=proj_dir)) as client:
        _run_extend_rt_assertions(client, paths)


def _run_extend_rt_assertions(client: TestClient, paths: dict[str, Path]) -> None:

    detail = client.get("/api/peptides/1").json()
    rows = {r["file"]["name"]: r for r in detail["rows"]}
    tp1_id = rows["prot_30s.mzXML"]["file"]["file_id"]
    tp2_id = rows["prot_300s.mzXML"]["file"]["file_id"]

    # Initially all rows are cached around [7.0, 13.0] and displayed with identical 4.0 min span
    assert rows["prot_30s.mzXML"]["can_extend_rt"] is True
    assert rows["prot_30s.mzXML"]["cached_rt_range"][0] <= 7.1
    assert rows["prot_30s.mzXML"]["cached_rt_range"][1] <= 13.1
    init_tp1_range = rows["prot_30s.mzXML"]["rt_range"]
    init_tp2_range = rows["prot_300s.mzXML"]["rt_range"]
    init_span = init_tp1_range[1] - init_tp1_range[0]
    assert abs(init_span - 4.0) < 0.05
    assert abs((init_tp2_range[1] - init_tp2_range[0]) - init_span) < 0.05

    # Extend ONLY TP1 to the right by 3 min -> caches up to ~16.0 min and pans TP1
    # while preserving the exact same 4.0 min viewport span as other TPs!
    res = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "right", "extend_min": 3.0, "current_rt_range": init_tp1_range},
    )
    assert res.status_code == 200
    body = res.json()
    ext = body["rt_extension"]
    assert ext["file_id"] == tp1_id
    assert ext["direction"] == "right"
    assert ext["source_available"] is True
    assert ext["added_scans"] > 20
    assert ext["reached_boundary"] is False
    assert ext["cached_rt_range"][1] >= 15.8

    updated_rows = {r["file"]["name"]: r for r in body["rows"]}
    tp1_panned = updated_rows["prot_30s.mzXML"]["rt_range"]
    tp2_after = updated_rows["prot_300s.mzXML"]["rt_range"]
    # TP1 panned right to ~[11.0, 15.0] keeping the exact same 4.0 min time span as TP2!
    assert tp1_panned[1] >= 14.8
    assert abs((tp1_panned[1] - tp1_panned[0]) - init_span) < 0.05
    assert abs((tp2_after[1] - tp2_after[0]) - init_span) < 0.05
    assert updated_rows["prot_300s.mzXML"]["cached_rt_range"][1] <= 13.1
    assert tp2_after[1] <= 12.5

    # Panning TP1 back left into already-cached region uses 0 disk reads and keeps 4.0 min span
    pan_back = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "left", "extend_min": 3.0, "current_rt_range": tp1_panned},
    ).json()
    assert pan_back["rt_extension"]["added_scans"] == 0
    assert pan_back["rt_extension"]["reached_boundary"] is False
    back_range = next(r for r in pan_back["rows"] if r["file"]["file_id"] == tp1_id)["rt_range"]
    assert abs(back_range[0] - init_tp1_range[0]) < 0.1
    assert abs((back_range[1] - back_range[0]) - init_span) < 0.05

    # Extending RT cache does not create a spurious Undo history entry
    hist = client.get("/api/project/history").json()
    assert hist["entries"] == []

    # Committing an RT window over the newly uncovered 14.5 min peak succeeds with strong signal
    ev = client.post(
        f"/api/peptides/1/files/{tp1_id}/evaluate",
        json={"rt_start_min": 14.2, "rt_end_min": 14.8, "fit_mode": "unimodal", "commit": True},
    )
    assert ev.status_code == 200
    ev_row = next(r for r in ev.json()["rows"] if r["file"]["file_id"] == tp1_id)
    assert ev_row["measurement"]["r2"] > 0.90
    assert ev_row["measurement"]["uptake_da"] is not None
    assert ev_row["measurement"]["uptake_da"] > 1.5

    # Reloading peptide detail keeps TP1 centered around its saved [14.2, 14.8] peak
    # with the exact same 4.0 min viewport span as TP2!
    reloaded = client.get("/api/peptides/1").json()
    reloaded_tp1 = next(r for r in reloaded["rows"] if r["file"]["file_id"] == tp1_id)
    reloaded_tp2 = next(r for r in reloaded["rows"] if r["file"]["file_id"] == tp2_id)
    assert reloaded_tp1["cached_rt_range"][1] >= 15.8
    assert reloaded_tp1["rt_range"][0] <= 14.2 and reloaded_tp1["rt_range"][1] >= 14.8
    assert abs((reloaded_tp1["rt_range"][1] - reloaded_tp1["rt_range"][0]) - init_span) < 0.05
    assert abs((reloaded_tp2["rt_range"][1] - reloaded_tp2["rt_range"][0]) - init_span) < 0.05

    # Sync RT to [14.2, 14.8] automatically extends TP2's slice so TP2 captures the 14.5 peak too
    sync_res = client.post(
        "/api/peptides/1/sync-rt",
        json={"rt_start_min": 14.2, "rt_end_min": 14.8, "reference_group": "Apo"},
    )
    assert sync_res.status_code == 200
    synced_tp2 = next(r for r in sync_res.json()["rows"] if r["file"]["file_id"] == tp2_id)
    assert synced_tp2["cached_rt_range"][1] >= 15.0
    assert synced_tp2["measurement"]["r2"] > 0.90

    # Extending TP1 repeatedly to the right hits the 20.0 min gradient boundary cleanly
    r2 = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "right", "extend_min": 6.0, "current_rt_range": [16.0, 20.0]},
    ).json()
    assert r2["rt_extension"]["reached_boundary"] is True
    assert r2["rt_extension"]["cached_rt_range"][1] >= 19.8

    # Extending TP1 left from its cached start adds earlier scans down to ~4.0 min, then past 1.0 hits start boundary
    l1 = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "left", "extend_min": 3.0, "current_rt_range": [7.0, 11.0]},
    ).json()
    assert l1["rt_extension"]["added_scans"] > 20
    assert l1["rt_extension"]["cached_rt_range"][0] <= 4.2
    l2 = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "left", "extend_min": 5.0, "current_rt_range": [4.0, 8.0]},
    ).json()
    assert l2["rt_extension"]["reached_boundary"] is True
    assert l2["rt_extension"]["cached_rt_range"][0] <= 1.2

    # Fast single-row patch mode returns only the updated row's XIC/ranges without full detail rebuild
    fp_res = client.post(
        f"/api/peptides/1/files/{tp1_id}/extend-rt",
        json={"direction": "right", "extend_min": 3.0, "current_rt_range": init_tp1_range, "fast_patch": True},
    )
    assert fp_res.status_code == 200
    fp = fp_res.json()
    assert fp["fast_patch"] is True
    assert fp["file_id"] == tp1_id
    assert "rows" not in fp
    assert fp["rt_range"][1] >= 14.8
    assert abs((fp["rt_range"][1] - fp["rt_range"][0]) - init_span) < 0.05
    assert len(fp["xic"]["rts"]) > 100

    # Missing raw MS file degrades gracefully instead of returning 500
    paths["tp2"].unlink()
    missing_res = client.post(
        f"/api/peptides/1/files/{tp2_id}/extend-rt",
        json={"direction": "left", "extend_min": 3.0, "current_rt_range": [7.0, 11.0]},
    )
    assert missing_res.status_code == 200
    assert missing_res.json()["rt_extension"]["source_available"] is False
    assert missing_res.json()["rt_extension"]["added_scans"] == 0
