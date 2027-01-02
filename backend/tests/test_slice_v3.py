"""SliceStore v3 binary format, CRC32 validation, v1/v2 compatibility, and offline TIMS gating tests."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.core.xic import (
    PeptideSlice,
    TimsSparseData,
    merge_peptide_slices,
    sum_raw_spectrum_in_rt_window,
    trim_slice_to_rt_window,
)
from hxscope.demo import create_demo_project
from hxscope.io import mobility
from hxscope.models import MeasurementResult
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import (
    SliceArchiveError,
    SliceStore,
    _FOOTER_STRUCT,
    _MAGIC_END,
    _MAGIC_START,
    _S3_CODEC_ZLIB,
    _S3_CODEC_ZSTD,
    _SLICE_V3_PREFIX,
    _pack_slice,
    _pack_slice_v2,
    _unpack_slice,
)
from tests.test_rt_extension import _make_slice


def _make_tims_slice(file_id: int = 1, peptide_id: int = 1) -> PeptideSlice:
    centers = np.array([500.0, 500.5031, 501.0062, 501.5093, 502.0124], dtype=np.float64)
    scan_rts = np.linspace(4.0, 5.0, 21, dtype=np.float32)
    im_axis = np.linspace(0.80, 1.30, 51, dtype=np.float32)  # step = 0.01

    sc_list, im_list, mz_list, int_list = [], [], [], []
    # Main peptide population around 1/K0 = 1.00 (idx 18..22), interferent around 1/K0 = 1.20 (idx 39..41)
    for s_i in range(len(scan_rts)):
        rt_weight = float(np.exp(-0.5 * ((scan_rts[s_i] - 4.5) / 0.12) ** 2))
        for im_i, im_w in [(18, 0.3), (19, 0.7), (20, 1.0), (21, 0.7), (22, 0.3)]:
            for k, w_iso in enumerate([0.45, 0.35, 0.15, 0.04, 0.01]):
                sc_list.append(s_i)
                im_list.append(im_i)
                mz_list.append(centers[k])
                int_list.append(10000.0 * rt_weight * im_w * w_iso)
        for im_i in (39, 40, 41):
            sc_list.append(s_i)
            im_list.append(im_i)
            mz_list.append(centers[2])
            int_list.append(8000.0 * rt_weight)

    ts = TimsSparseData(
        im_axis=im_axis,
        scan_idx=np.asarray(sc_list, dtype=np.uint16),
        im_idx=np.asarray(im_list, dtype=np.uint16),
        mz=np.asarray(mz_list, dtype=np.float32),
        intensity=np.asarray(int_list, dtype=np.float32),
    )
    ch = mobility._collect_channel_matrix(ts.scan_idx, ts.mz, ts.intensity, len(scan_rts), centers, 10.0)
    al = np.zeros((len(scan_rts), 4), dtype=np.float32)
    return PeptideSlice(
        peptide_id=peptide_id,
        file_id=file_id,
        charge=2,
        isotope_mzs=centers,
        scan_rts=scan_rts,
        channel_intensities=ch,
        aliasing_intensities=al,
        raw_offsets=np.zeros(len(scan_rts) + 1, dtype=np.int32),
        raw_mz=np.empty(0, dtype=np.float32),
        raw_intensity=np.empty(0, dtype=np.float32),
        profile_grids=None,
        is_centroided=True,
        tims_sparse=ts,
    )


@pytest.mark.parametrize("codec", [_S3_CODEC_ZSTD, _S3_CODEC_ZLIB])
def test_v3_pack_unpack_roundtrip_hot_cold_and_tims(codec):
    slc = _make_tims_slice(file_id=2, peptide_id=7)
    blob = _pack_slice(slc, codec=codec)
    assert blob[:2] == _SLICE_V3_PREFIX

    full = _unpack_slice(blob, include_cold=True)
    assert full.peptide_id == 7
    assert full.file_id == 2
    assert full.tims_sparse is not None
    np.testing.assert_allclose(full.isotope_mzs, slc.isotope_mzs)
    np.testing.assert_allclose(full.scan_rts, slc.scan_rts)
    np.testing.assert_allclose(full.channel_intensities, slc.channel_intensities)
    np.testing.assert_allclose(full.tims_sparse.im_axis, slc.tims_sparse.im_axis)
    np.testing.assert_array_equal(full.tims_sparse.scan_idx, slc.tims_sparse.scan_idx)
    np.testing.assert_array_equal(full.tims_sparse.im_idx, slc.tims_sparse.im_idx)
    np.testing.assert_allclose(full.tims_sparse.mz, slc.tims_sparse.mz)
    np.testing.assert_allclose(full.tims_sparse.intensity, slc.tims_sparse.intensity)

    hot_only = _unpack_slice(blob, include_cold=False)
    assert hot_only.tims_sparse is None
    assert len(hot_only.raw_mz) == 0
    np.testing.assert_allclose(hot_only.channel_intensities, slc.channel_intensities)


def test_v3_crc32_detects_bitflip_corruption(tmp_path):
    store = SliceStore(tmp_path)
    slc = _make_tims_slice(file_id=1, peptide_id=1)
    store.write_file_slices(1, {1: slc})
    store.validate(1, {1})
    assert store.file_has_tims(1) is True

    path = store._file_path(1)
    data = bytearray(path.read_bytes())
    # Flip a byte inside the compressed payload (right after header + S3 meta)
    data[len(_MAGIC_START) + 70] ^= 0xFF
    path.write_bytes(bytes(data))

    fresh = SliceStore(tmp_path)
    with pytest.raises(SliceArchiveError, match="Corrupted"):
        fresh.validate(1, {1})
    with pytest.raises(SliceArchiveError, match="Corrupted"):
        fresh.read_slice(1, 1)


def test_v3_backward_compatible_with_v1_v2_and_mixed_append(tmp_path):
    store = SliceStore(tmp_path)
    store.slices_dir.mkdir(parents=True, exist_ok=True)
    s1_v1 = _make_slice([1.0, 2.0, 3.0], file_id=1, peptide_id=1, with_profile=False)
    s2_v2 = _make_slice([1.0, 2.0, 3.0], file_id=1, peptide_id=2, with_profile=True)

    # Manually construct a legacy v1+v2 archive file
    out = store._file_path(1)
    with out.open("wb") as fh:
        fh.write(_MAGIC_START)
        idx = {}
        for pid, slc in ((1, s1_v1), (2, s2_v2)):
            off = fh.tell()
            fh.write(_pack_slice_v2(slc))
            idx[str(pid)] = [off, fh.tell() - off]
        idx_off = fh.tell()
        idx_bytes = json.dumps(idx, separators=(",", ":")).encode("utf-8")
        fh.write(idx_bytes)
        fh.write(_FOOTER_STRUCT.pack(idx_off, len(idx_bytes)))
        fh.write(_MAGIC_END)

    store.validate(1, {1, 2})
    assert store.file_has_tims(1) is False
    np.testing.assert_allclose(store.read_slice(1, 1).channel_intensities, s1_v1.channel_intensities)
    np.testing.assert_allclose(store.read_slice(1, 2).profile_grids, s2_v2.profile_grids)

    # Append a v3 TIMS peptide into the same archive (mixed v1/v2/v3 blocks)
    s3_v3 = _make_tims_slice(file_id=1, peptide_id=3)
    store.append_peptides_to_file_slices(1, {3: s3_v3})
    store.validate(1, {1, 2, 3})
    loaded_v3 = store.read_slice(1, 3)
    assert loaded_v3 is not None and loaded_v3.tims_sparse is not None
    np.testing.assert_allclose(loaded_v3.channel_intensities, s3_v3.channel_intensities)


def test_tims_sparse_offline_mobilogram_gating_trim_and_merge(tmp_path):
    slc = _make_tims_slice(file_id=1, peptide_id=1)

    prof = mobility.profile_from_tims_sparse(slc, 4.2, 4.8, 10.0)
    assert prof is not None
    assert len(prof["axis"]) == 51
    # Peak around 1.00 (idx 20) and interferent around 1.20 (idx 40)
    assert prof["intensity"][20] > 0
    assert prof["intensity"][40] > 0

    gated = mobility.gate_from_tims_sparse(slc, [0.95, 1.05], 10.0)
    # Interferent at M+2 (idx 2) around 1/K0=1.20 should be completely removed!
    assert float(gated.channel_intensities[:, 2].sum()) < float(slc.channel_intensities[:, 2].sum()) * 0.5
    # M+0 (idx 0) had no interferent at 1.20, so intensity is 100% preserved
    np.testing.assert_allclose(gated.channel_intensities[:, 0], slc.channel_intensities[:, 0], rtol=1e-5)

    # Display raw spectrum works directly from tims_sparse with empty raw_mz
    rmz, rint = sum_raw_spectrum_in_rt_window(gated, 4.3, 4.7)
    assert len(rmz) >= 3 and float(rint.sum()) > 0

    # Trim and merge preserve tims_sparse integrity
    left = trim_slice_to_rt_window(slc, 4.0, 4.5)
    right = trim_slice_to_rt_window(slc, 4.55, 5.0)
    assert left.tims_sparse is not None and right.tims_sparse is not None
    merged = merge_peptide_slices(left, right)
    assert merged.tims_sparse is not None
    assert len(merged.scan_rts) == len(slc.scan_rts)
    np.testing.assert_allclose(merged.channel_intensities, slc.channel_intensities)


def test_v3_offline_api_curation_without_source_d_files(tmp_path, monkeypatch):
    """Verify full API mobilograms + mobility curation + undo work offline with zero raw .d files."""
    proj = tmp_path / "offline_v3.hdxproj"
    create_demo_project(proj)

    # Replace file 2's slice for peptide 1 with a v3 TIMS slice and point its path to a nonexistent .d
    store = SliceStore(proj)
    with ProjectDB(proj) as db:
        peptides = db.list_peptides()
        pid = peptides[0].peptide_id
        deut = next(f for f in db.list_files() if f.role == "deuterated")
        fid = deut.file_id
        all_slcs = store.read_all_file_slices(fid)
        base = all_slcs[pid]
        n_scans = len(base.scan_rts)
        im_axis = np.linspace(0.8, 1.3, 51, dtype=np.float32)
        sc_l, im_l, mz_l, y_l = [], [], [], []
        for s_i in range(n_scans):
            for k in range(len(base.isotope_mzs)):
                val = float(base.channel_intensities[s_i, k])
                if val <= 0:
                    continue
                for im_i, w in [(19, 0.2), (20, 0.6), (21, 0.2)]:
                    sc_l.append(s_i)
                    im_l.append(im_i)
                    mz_l.append(float(base.isotope_mzs[k]))
                    y_l.append(val * w)
                # Add high-1/K0 interferent on channel 2
                if k == 2:
                    sc_l.append(s_i)
                    im_l.append(40)
                    mz_l.append(float(base.isotope_mzs[k]))
                    y_l.append(val * 2.0)
        base.tims_sparse = TimsSparseData(
            im_axis=im_axis,
            scan_idx=np.asarray(sc_l, dtype=np.uint16),
            im_idx=np.asarray(im_l, dtype=np.uint16),
            mz=np.asarray(mz_l, dtype=np.float32),
            intensity=np.asarray(y_l, dtype=np.float32),
        )
        base.raw_offsets = np.zeros(n_scans + 1, dtype=np.int32)
        base.raw_mz = np.empty(0, dtype=np.float32)
        base.raw_intensity = np.empty(0, dtype=np.float32)
        store.write_file_slices(fid, all_slcs)
        db.conn.execute("UPDATE ms_files SET path = '/nonexistent/missing.d' WHERE file_id = ?", (fid,))
        db.conn.commit()

    with TestClient(create_app(project_dir=proj)) as client:
        summary = client.get("/api/project").json()
        deut_info = next(f for f in summary["files"] if f["file_id"] == fid)
        assert deut_info["has_mobility"] is True
        assert deut_info["path_exists"] is False

        mob = client.get(f"/api/peptides/{pid}/mobilograms").json()
        assert str(fid) in mob["traces"]
        assert max(mob["traces"][str(fid)]["intensity"]) > 0

        det = client.get(f"/api/peptides/{pid}").json()
        row = next(r for r in det["rows"] if r["file"]["file_id"] == fid)
        m = row["measurement"]
        body = {
            "rt_start_min": m["rt_start_min"],
            "rt_end_min": m["rt_end_min"],
            "fit_mode": m["fit_mode"],
            "masked_channels": m["masked_channels"],
            "mobility_window": [0.95, 1.05],
        }
        prev = client.post(f"/api/peptides/{pid}/files/{fid}/evaluate", json=dict(body, commit=False))
        assert prev.status_code == 200
        comm = client.post(f"/api/peptides/{pid}/files/{fid}/evaluate", json=dict(body, commit=True))
        assert comm.status_code == 200
        # v3 should NOT create mobility/ scatter files on disk!
        assert not (proj / "mobility").exists() or not list((proj / "mobility").iterdir())
        # Reloading detail works offline from v3 tims_sparse
        det2 = client.get(f"/api/peptides/{pid}").json()
        row2 = next(r for r in det2["rows"] if r["file"]["file_id"] == fid)
        assert row2["measurement"]["mobility_window"] == [0.95, 1.05]

        # RT-only edit (no mobility_window change) should reuse cached selected_slice without re-gating
        calls = []
        orig_gate = mobility.gate_from_tims_sparse

        def counting_gate(*args, **kwargs):
            calls.append(1)
            return orig_gate(*args, **kwargs)

        monkeypatch.setattr(mobility, "gate_from_tims_sparse", counting_gate)
        rt_only = {
            "rt_start_min": m["rt_start_min"] + 0.01,
            "rt_end_min": m["rt_end_min"] - 0.01,
            "fit_mode": m["fit_mode"],
            "masked_channels": m["masked_channels"],
        }
        r_prev = client.post(f"/api/peptides/{pid}/files/{fid}/evaluate", json=dict(rt_only, commit=False))
        assert r_prev.status_code == 200
        r_comm = client.post(f"/api/peptides/{pid}/files/{fid}/evaluate", json=dict(rt_only, commit=True, fast_patch=True))
        assert r_comm.status_code == 200
        assert calls == [], "RT-only edit on cached v3 TIMS row should not re-gate tims_sparse"


def test_v3_selected_slice_respects_custom_ppm_and_profile_extend(tmp_path, monkeypatch):
    from hxscope.core.peak_picking import PROFILE_GRID_LEN
    from hxscope.core.xic import extend_peptide_slice_rt
    from hxscope.models import MeasurementResult, PeptideTarget

    slc = _make_tims_slice(peptide_id=7, file_id=1)
    # Place a peak at +18 ppm from channel 0: missed at 10 ppm, captured at 25 ppm
    ch0 = float(slc.isotope_mzs[0])
    slc.tims_sparse = TimsSparseData(
        im_axis=np.array([0.9, 1.0, 1.1], dtype=np.float32),
        scan_idx=np.array([0, 0], dtype=np.uint16),
        im_idx=np.array([1, 1], dtype=np.uint16),
        mz=np.array([ch0, ch0 * (1.0 + 18e-6)], dtype=np.float32),
        intensity=np.array([100.0, 50.0], dtype=np.float32),
    )
    store = SliceStore(tmp_path / "ppm.hdxproj")
    store.write_file_slices(1, {7: slc})
    meas = MeasurementResult(
        peptide_id=7,
        file_id=1,
        rt_start_min=10.0,
        rt_end_min=10.5,
        apex_rt_min=10.2,
        expected_rt_min=10.2,
        fit_mode="unimodal",
        masked_channels=[],
        observed_centroid_mz=ch0,
        fitted_centroid_mz=ch0,
        uptake_da=0.0,
        uptake_pct=0.0,
        r2=0.99,
        cosine=0.999,
        snr=20.0,
        rt_delta_min=0.0,
        rt_iou=1.0,
        aliasing_ratio=0.0,
        confidence="high",
        mobility_window=[0.95, 1.05],
    )
    g10 = store.selected_slice(meas, None, ppm=10.0)
    g25 = store.selected_slice(meas, None, ppm=25.0)
    assert np.isclose(g10.channel_intensities[0, 0], 100.0, rtol=1e-4)
    assert np.isclose(g25.channel_intensities[0, 0], 150.0, rtol=1e-4)

    # Profile-mode TIMS reference extension must preserve profile_grids and attach tims_sparse
    prof_base = trim_slice_to_rt_window(_make_tims_slice(file_id=1, peptide_id=7), 4.0, 4.2)
    n_base = len(prof_base.scan_rts)
    prof_base.is_centroided = False
    prof_base.profile_grids = np.ones((n_base, len(prof_base.isotope_mzs), PROFILE_GRID_LEN), dtype=np.float32)
    extra = trim_slice_to_rt_window(_make_tims_slice(file_id=1, peptide_id=7), 4.3, 4.45)
    n_extra = len(extra.scan_rts)
    extra.is_centroided = False
    extra.profile_grids = np.full((n_extra, len(extra.isotope_mzs), PROFILE_GRID_LEN), 2.0, dtype=np.float32)
    extra.tims_sparse = None

    def fake_extract(ms_path, *, file_id, targets, **kwargs):
        return {7: extra}, [], {}

    def fake_attach(path, targets, slices, ppm_tolerance):
        slices[7].tims_sparse = TimsSparseData(
            im_axis=prof_base.tims_sparse.im_axis.copy(),
            scan_idx=np.arange(n_extra, dtype=np.uint16),
            im_idx=np.full(n_extra, 20, dtype=np.uint16),
            mz=np.full(n_extra, float(extra.isotope_mzs[0]), dtype=np.float32),
            intensity=np.full(n_extra, 42.0, dtype=np.float32),
        )

    import hxscope.core.xic as xic_mod

    monkeypatch.setattr(mobility, "source_revision", lambda _p: (1, 1))
    monkeypatch.setattr(xic_mod, "extract_slices_single_pass", fake_extract)
    monkeypatch.setattr(mobility, "attach_tims_sparse_to_slices", fake_attach)
    target = PeptideTarget(
        peptide_id=7,
        sequence="PEPTIDE",
        charge=2,
        monoisotopic_mz=ch0,
        max_exchangeable=5,
        natural_envelope=[0.6, 0.3, 0.1],
    )
    merged, info = extend_peptide_slice_rt(
        tmp_path / "fake.d",
        target=target,
        existing_slice=prof_base,
        direction="right",
        extend_min=1.0,
        is_reference=True,
    )
    assert info["added_scans"] == n_extra
    assert merged.is_centroided is False
    assert merged.profile_grids is not None
    assert merged.profile_grids.shape == (n_base + n_extra, len(prof_base.isotope_mzs), PROFILE_GRID_LEN)
    assert merged.tims_sparse is not None
    assert int(merged.tims_sparse.scan_idx.max()) == n_base + n_extra - 1
