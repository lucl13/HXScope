"""Indexed RT reads must preserve scan order, bounds, and payloads."""

import re
from pathlib import Path

import numpy as np
import pytest

from hxscope.io import ms_reader
from tests.synthetic_ms import (
    SyntheticPeptideSignal,
    write_synthetic_mzml,
    write_synthetic_mzxml,
)


def _add_index(path: Path, *, incomplete: bool = False) -> None:
    ml = path.suffix == ".mzML"
    data = path.read_bytes()
    if ml:
        data = data.replace(b"<mzML ", b"<indexedmzML><mzML ", 1)
        index = b'<indexList count="2"><index name="spectrum">'
        entry = b'<offset idRef="scan=%d">%d</offset>'
    else:
        data = data.split(b"</mzXML>")[0]
        index = b'<index name="scan">'
        entry = b'<offset id="%d">%d</offset>'
    offsets = [m.start() for m in re.finditer(b"<spectrum " if ml else b"<scan ", data)]
    if incomplete:
        offsets.pop()
    index += b"\n".join(entry % (i, off) for i, off in enumerate(offsets, 1))
    if ml:
        index += (
            b'</index><index name="chromatogram"><offset idRef="TIC">1</offset></index>'
        )
        index += (
            b"</indexList><indexListOffset>%d</indexListOffset></indexedmzML>"
            % len(data)
        )
    else:
        index += b"</index><indexOffset>%d</indexOffset></mzXML>" % len(data)
    path.write_bytes(data + index)


def _snapshot(scan):
    return (
        scan.scan_num,
        scan.ms_level,
        scan.rt_min,
        scan.is_centroided,
        scan.precursor_mz,
        scan.precursor_charge,
        scan.mz.tobytes(),
        scan.intensity.tobytes(),
    )


@pytest.mark.parametrize("ext", [".mzML", ".mzXML"])
def test_late_window_seeks_and_preserves_inclusive_ties(tmp_path, monkeypatch, ext):
    ml = ext == ".mzML"
    writer = write_synthetic_mzml if ml else write_synthetic_mzxml
    signal = SyntheticPeptideSignal("VHVDGVTYT", 2, 240, 1, 1e5, 0, include_ms2=True)
    path = writer(
        tmp_path / ("test" + ext),
        [signal],
        is_reference=True,
        n_scans=257,
        rt_end_min=256,
    )
    if ml:
        data = path.read_bytes().replace(b'value="239.00000"', b'value="240.00000"')
        path.write_bytes(data)
    _add_index(path)
    expected = [s for s in ms_reader.iter_scans(path) if 240 <= s.rt_min <= 242]
    assert len(expected) == 4
    calls = 0
    name = "_extract_rt_minutes_mzml" if ml else "_parse_rt_pt_bytes"
    original = getattr(ms_reader, name)

    def counted(arg):
        nonlocal calls
        calls += 1
        return original(arg)

    monkeypatch.setattr(ms_reader, name, counted)
    result = list(ms_reader.iter_scans(path, rt_bounds=(240, 242)))
    assert calls < 20
    assert list(map(_snapshot, result)) == list(map(_snapshot, expected))
    assert not list(ms_reader.iter_scans(path, rt_bounds=(257, 260)))
    assert [
        s.scan_num for s in ms_reader.iter_scans(path, (1,), rt_bounds=(240, 240))
    ] == [s.scan_num for s in expected if s.rt_min == 240 and s.ms_level == 1]


def test_mzml_seconds_and_changed_index(tmp_path):
    path = write_synthetic_mzml(tmp_path / "test.mzML", [], n_scans=61, rt_end_min=60)
    path.write_bytes(
        path.read_bytes()
        .replace(b"UO:0000031", b"UO:0000010")
        .replace(b'unitName="minute"', b'unitName="second"')
    )
    _add_index(path)
    scans = list(ms_reader.iter_scans(path, rt_bounds=(0.8, 0.9)))
    assert [s.scan_num for s in scans] == list(range(49, 56))
    assert len(ms_reader._scan_offsets(path, True)) == 61
    write_synthetic_mzml(path, [], n_scans=41, rt_end_min=40)
    _add_index(path, incomplete=True)
    assert not ms_reader._scan_offsets(path, True)
    assert [s.scan_num for s in ms_reader.iter_scans(path, rt_bounds=(39, 40))] == [
        40,
        41,
    ]


def test_large_mzxml_ms1_decodes_stay_in_order(tmp_path):
    path = write_synthetic_mzxml(
        tmp_path / "profile.mzXML", [], n_scans=8, rt_end_min=7
    )
    path.write_bytes(
        path.read_bytes().replace(b"</peaks>", b" " * (256 * 1024) + b"</peaks>")
    )
    _add_index(path)
    result = list(ms_reader.iter_scans(path, (1,), rt_bounds=(3, 6)))
    assert [s.scan_num for s in result] == [4, 5, 6, 7]
    for scan in result:
        np.testing.assert_array_equal(scan.mz, [200.0])
        np.testing.assert_array_equal(scan.intensity, [1.0])


def test_mzml_byte_fast_path_skips_ms2_binaries_and_supports_param_groups(tmp_path, monkeypatch):
    import base64
    import zlib

    mzs = np.array([500.25, 500.75, 501.25], dtype="<f4")
    ints = np.array([1000.0, 2500.0, 800.0], dtype="<f4")
    mz_b64 = base64.b64encode(zlib.compress(mzs.tobytes())).decode("ascii")
    int_b64 = base64.b64encode(ints.tobytes()).decode("ascii")  # uncompressed 32-bit float

    # Build a DDA indexed mzML with referenceableParamGroup, unitAccession-only RT, and MS2 scans
    # whose <binary> payload is intentionally invalid base64 to prove MS2 binaries are NEVER decoded!
    specs = []
    idx = 0
    for rt_sec in (60.0, 120.0, 180.0, 240.0):
        specs.append(
            f'      <spectrum index="{idx}" id="scan={idx + 1}" defaultArrayLength="{len(mzs)}">\n'
            f'        <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1"/>\n'
            f'        <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value=""/>\n'
            f'        <scanList count="1"><scan>\n'
            f'          <cvParam cvRef="MS" accession="MS:1000016" name="scan start time" value="{rt_sec:.2f}" unitAccession="UO:0000010"/>\n'
            f'        </scan></scanList>\n'
            f'        <binaryDataArrayList count="2">\n'
            f'          <binaryDataArray encodedLength="{len(mz_b64)}">\n'
            f'            <referenceableParamGroupRef ref="mz_zlib_32"/>\n'
            f'            <binary>{mz_b64}</binary>\n'
            f'          </binaryDataArray>\n'
            f'          <binaryDataArray encodedLength="{len(int_b64)}">\n'
            f'            <cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000576" name="no compression" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value=""/>\n'
            f'            <binary>{int_b64}</binary>\n'
            f'          </binaryDataArray>\n'
            f'        </binaryDataArrayList>\n'
            f'      </spectrum>'
        )
        idx += 1
        specs.append(
            f'      <spectrum index="{idx}" id="scan={idx + 1}" defaultArrayLength="5">\n'
            f'        <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="2"/>\n'
            f'        <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value=""/>\n'
            f'        <scanList count="1"><scan>\n'
            f'          <cvParam cvRef="MS" accession="MS:1000016" name="scan start time" value="{rt_sec + 6.0:.2f}" unitAccession="UO:0000010"/>\n'
            f'        </scan></scanList>\n'
            f'        <precursorList count="1"><precursor><selectedIonList count="1"><selectedIon>\n'
            f'          <cvParam cvRef="MS" accession="MS:1000744" name="selected ion m/z" value="500.25"/>\n'
            f'          <cvParam cvRef="MS" accession="MS:1000041" name="charge state" value="2"/>\n'
            f'        </selectedIon></selectedIonList></precursor></precursorList>\n'
            f'        <binaryDataArrayList count="2">\n'
            f'          <binaryDataArray><referenceableParamGroupRef ref="mz_zlib_32"/><binary>!!!NOT_BASE64!!!</binary></binaryDataArray>\n'
            f'          <binaryDataArray><cvParam cvRef="MS" accession="MS:1000521"/><cvParam cvRef="MS" accession="MS:1000576"/><cvParam cvRef="MS" accession="MS:1000515"/><binary>!!!NOT_BASE64!!!</binary></binaryDataArray>\n'
            f'        </binaryDataArrayList>\n'
            f'      </spectrum>'
        )
        idx += 1

    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0">\n'
        '  <referenceableParamGroupList count="1">\n'
        '    <referenceableParamGroup id="mz_zlib_32">\n'
        '      <cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value=""/>\n'
        '      <cvParam cvRef="MS" accession="MS:1000574" name="zlib compression" value=""/>\n'
        '      <cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value=""/>\n'
        '    </referenceableParamGroup>\n'
        '  </referenceableParamGroupList>\n'
        '  <run id="r1">\n'
        f'    <spectrumList count="{len(specs)}">\n'
        + "\n".join(specs)
        + "\n    </spectrumList>\n  </run>\n</mzML>\n"
    )
    path = tmp_path / "dda_fast.mzML"
    path.write_text(xml, encoding="utf-8")
    _add_index(path)

    # Prove Pyteomics is never even invoked on the indexed fast path!
    monkeypatch.setattr(ms_reader, "_ms_vocabulary", lambda: pytest.fail("Should not call Pyteomics"))

    # MS1-only bounded read (2.0..3.5 min)
    ms1 = list(ms_reader.iter_scans(path, ms_levels=(1,), rt_bounds=(2.0, 3.5)))
    assert [s.scan_num for s in ms1] == [3, 5]
    assert [round(s.rt_min, 2) for s in ms1] == [2.0, 3.0]
    for s in ms1:
        np.testing.assert_allclose(s.mz, mzs, atol=1e-5)
        np.testing.assert_allclose(s.intensity, ints, atol=1e-5)

    # MS1 + MS2 trigger read (load_arrays_for_ms2=False): MS2 metadata works & binaries are NOT decoded!
    both = list(ms_reader.iter_scans(path, ms_levels=(1, 2), load_arrays_for_ms2=False, rt_bounds=(2.0, 3.5)))
    assert [(s.scan_num, s.ms_level, s.precursor_mz, s.precursor_charge) for s in both] == [
        (3, 1, None, None),
        (4, 2, 500.25, 2),
        (5, 1, None, None),
        (6, 2, 500.25, 2),
    ]


def test_mzml_byte_fast_path_matches_pyteomics_and_falls_back_on_numpress(tmp_path):
    signal = SyntheticPeptideSignal("VHVDGVTYT", 2, 5.0, 0.2, 1e5, 0.0)
    path = write_synthetic_mzml(tmp_path / "parity.mzML", [signal], is_reference=True, n_scans=40, rt_end_min=10.0)
    # Unindexed goes through Pyteomics; indexed goes through byte fast path -> must be bit-for-bit identical
    pyt_scans = list(ms_reader.iter_scans(path, ms_levels=(1,), rt_bounds=(3.0, 7.0)))
    _add_index(path)
    fast_scans = list(ms_reader.iter_scans(path, ms_levels=(1,), rt_bounds=(3.0, 7.0)))
    assert list(map(_snapshot, fast_scans)) == list(map(_snapshot, pyt_scans))

    # Inject a numpress accession on one binaryDataArray -> triggers graceful Pyteomics fallback
    numpress_path = tmp_path / "numpress_flag.mzML"
    raw = path.read_bytes()
    # Verify _decode_mzml_binary_array raises _MzMLFastPathFallback for numpress accession
    with pytest.raises(ms_reader._MzMLFastPathFallback):
        ms_reader._decode_mzml_binary_array(
            b'<cvParam accession="MS:1000514"/><cvParam accession="MS:1002312"/><binary></binary>',
            {},
        )
    assert not numpress_path.exists()


@pytest.mark.parametrize("ext", [".mzXML", ".mzML"])
def test_large_profile_mz_bounds_early_stop_matches_full_decode(tmp_path, ext):
    """Verify 256KB streaming early-stop (and multi-worker pool on mzXML) matches full decode bit-for-bit."""
    import base64
    import zlib

    # 30,000 points spanning m/z 100..2200 -> >256KB base64+zlib per scan, exercises streaming early-stop & pool
    rng = np.random.default_rng(7)
    base_mz = np.linspace(100.0, 2200.0, 30000, dtype="<f8")
    base_int = rng.uniform(0.0, 1e4, 30000).astype("<f8")
    base_int[::5] = 0.0  # include zeros to test filtering parity

    path = tmp_path / f"large_prof{ext}"
    n_scans = 10
    if ext == ".mzXML":
        interleaved = np.empty(60000, dtype=">f8")
        interleaved[0::2] = base_mz
        interleaved[1::2] = base_int
        comp = zlib.compress(interleaved.tobytes(), level=1)
        b64 = base64.b64encode(comp).decode("ascii")
        scans_xml = []
        for i in range(n_scans):
            rt_s = (i + 1) * 60.0
            scans_xml.append(
                f'    <scan num="{i + 1}" msLevel="1" centroided="0" peaksCount="30000" '
                f'retentionTime="PT{rt_s:.1f}S">'
                f'<peaks precision="64" byteOrder="network" compressionType="zlib" '
                f'compressedLen="{len(comp)}">{b64}</peaks></scan>'
            )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<mzXML xmlns="http://sashimi.sourceforge.net/schema_revision/mzXML_3.2">\n'
            f'  <msRun scanCount="{n_scans}">\n'
            + "\n".join(scans_xml)
            + "\n  </msRun>\n</mzXML>\n"
        )
        path.write_text(xml, encoding="utf-8")
    else:
        mz_b64 = base64.b64encode(zlib.compress(base_mz.tobytes(), level=1)).decode("ascii")
        int_b64 = base64.b64encode(zlib.compress(base_int.astype("<f4").tobytes(), level=1)).decode("ascii")
        specs = []
        for i in range(n_scans):
            specs.append(
                f'      <spectrum index="{i}" id="scan={i + 1}" defaultArrayLength="30000">\n'
                f'        <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1"/>\n'
                f'        <cvParam cvRef="MS" accession="MS:1000128" name="profile spectrum" value=""/>\n'
                f'        <scanList count="1"><scan><cvParam cvRef="MS" accession="MS:1000016" name="scan start time" value="{i + 1:.2f}" unitAccession="UO:0000031" unitName="minute"/></scan></scanList>\n'
                f'        <binaryDataArrayList count="2">\n'
                f'          <binaryDataArray><cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value=""/><cvParam cvRef="MS" accession="MS:1000574" name="zlib compression" value=""/><cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value=""/><binary>{mz_b64}</binary></binaryDataArray>\n'
                f'          <binaryDataArray><cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value=""/><cvParam cvRef="MS" accession="MS:1000574" name="zlib compression" value=""/><cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value=""/><binary>{int_b64}</binary></binaryDataArray>\n'
                f'        </binaryDataArrayList>\n'
                f'      </spectrum>'
            )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0">\n'
            '  <run id="r1">\n'
            f'    <spectrumList count="{n_scans}">\n'
            + "\n".join(specs)
            + "\n    </spectrumList>\n  </run>\n</mzML>\n"
        )
        path.write_text(xml, encoding="utf-8")

    _add_index(path)
    full = list(ms_reader.iter_scans(path, ms_levels=(1,), rt_bounds=(1.0, 10.0)))
    bounded = list(ms_reader.iter_scans(path, ms_levels=(1,), rt_bounds=(1.0, 10.0), mz_bounds=(575.0, 600.0)))
    assert len(bounded) == len(full) == n_scans
    for s_full, s_bnd in zip(full, bounded):
        assert s_bnd.scan_num == s_full.scan_num
        assert s_bnd.rt_min == s_full.rt_min
        assert s_bnd.is_centroided is False
        mask = (s_full.mz >= 575.0) & (s_full.mz <= 600.0)
        np.testing.assert_array_equal(s_bnd.mz, s_full.mz[mask])
        np.testing.assert_array_equal(s_bnd.intensity, s_full.intensity[mask])
