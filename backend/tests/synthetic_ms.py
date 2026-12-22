"""Synthetic .mzXML and .mzML generators with known ground-truth HDX-MS uptake."""

from __future__ import annotations

import base64
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from open_hde.core.chemistry import DEUTERIUM_SHIFT, max_exchangeable_amides, monoisotopic_mz
from open_hde.core.fitting import _binomial_pmf, _convolve_template
from open_hde.core.isotopes import C13_SHIFT, natural_isotope_distribution


@dataclass
class SyntheticPeptideSignal:
    sequence: str
    charge: int
    apex_rt_min: float
    rt_sigma_min: float
    amplitude: float
    uptake_fraction: float  # 0.0 for non-deuterated, 0..1 for deuterated
    include_ms2: bool = False
    interference_channel: int | None = None
    interference_intensity: float = 0.0


def _generate_scan_peaks(
    rt_min: float, signals: list[SyntheticPeptideSignal], is_reference: bool
) -> tuple[np.ndarray, np.ndarray]:
    mz_list: list[float] = []
    int_list: list[float] = []

    for sig in signals:
        env_factor = float(
            np.exp(-0.5 * ((rt_min - sig.apex_rt_min) / sig.rt_sigma_min) ** 2)
        )
        if env_factor < 1e-3:
            continue

        mono = monoisotopic_mz(sig.sequence, sig.charge)
        p0 = natural_isotope_distribution(sig.sequence, sig.charge)
        n_exch = max_exchangeable_amides(sig.sequence)

        if is_reference or sig.uptake_fraction <= 0.0:
            probs = p0
            step = C13_SHIFT / sig.charge
        else:
            deut = _binomial_pmf(n_exch, sig.uptake_fraction)
            k_len = n_exch + len(p0)
            probs = _convolve_template(p0, deut, k_len)
            step = DEUTERIUM_SHIFT / sig.charge

        for k, prob in enumerate(probs):
            val = sig.amplitude * env_factor * float(prob)
            if sig.interference_channel is not None and k == sig.interference_channel:
                val += sig.interference_intensity * env_factor
            if val > 1.0:
                mz_list.append(mono + k * step)
                int_list.append(val)

    if not mz_list:
        return np.array([200.0], dtype=np.float64), np.array([1.0], dtype=np.float64)

    mzs = np.asarray(mz_list, dtype=np.float64)
    ints = np.asarray(int_list, dtype=np.float64)
    order = np.argsort(mzs)
    return mzs[order], ints[order]


def write_synthetic_mzxml(
    path: str | Path,
    signals: list[SyntheticPeptideSignal],
    is_reference: bool = False,
    rt_start_min: float = 0.0,
    rt_end_min: float = 10.0,
    n_scans: int = 200,
) -> Path:
    """Write a valid standards-compliant .mzXML file readable by pyteomics."""
    out = Path(path)
    rts = np.linspace(rt_start_min, rt_end_min, n_scans)
    scan_xmls: list[str] = []
    scan_num = 0

    ms2_emitted: set[int] = set()
    for rt in rts:
        scan_num += 1
        mzs, ints = _generate_scan_peaks(float(rt), signals, is_reference=is_reference)
        interleaved = np.empty(len(mzs) * 2, dtype=">f8")
        interleaved[0::2] = mzs
        interleaved[1::2] = ints
        compressed = zlib.compress(interleaved.tobytes())
        b64 = base64.b64encode(compressed).decode("ascii")

        scan_xmls.append(
            f'    <scan num="{scan_num}" msLevel="1" peaksCount="{len(mzs)}" '
            f'centroided="1" retentionTime="PT{float(rt) * 60.0:.3f}S">\n'
            f'      <peaks precision="64" byteOrder="network" pairOrder="m/z-int" '
            f'compressionType="zlib" compressedLen="{len(compressed)}">{b64}</peaks>\n'
            f"    </scan>"
        )

        if is_reference:
            for idx, sig in enumerate(signals):
                if sig.include_ms2 and idx not in ms2_emitted and abs(float(rt) - sig.apex_rt_min) < 0.1:
                    ms2_emitted.add(idx)
                    scan_num += 1
                    prec_mz = monoisotopic_mz(sig.sequence, sig.charge)
                    empty_arr = np.array([150.0, 100.0], dtype=">f8")
                    c2 = zlib.compress(empty_arr.tobytes())
                    b2 = base64.b64encode(c2).decode("ascii")
                    scan_xmls.append(
                        f'    <scan num="{scan_num}" msLevel="2" peaksCount="1" '
                        f'centroided="1" retentionTime="PT{float(rt) * 60.0:.3f}S">\n'
                        f'      <precursorMz precursorCharge="{sig.charge}">{prec_mz:.6f}</precursorMz>\n'
                        f'      <peaks precision="64" byteOrder="network" pairOrder="m/z-int" '
                        f'compressionType="zlib" compressedLen="{len(c2)}">{b2}</peaks>\n'
                        f"    </scan>"
                    )

    xml_text = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>\n'
        '<mzXML xmlns="http://sashimi.sourceforge.net/schema_revision/mzXML_3.2">\n'
        f'  <msRun scanCount="{scan_num}">\n'
        + "\n".join(scan_xmls)
        + "\n  </msRun>\n</mzXML>\n"
    )
    out.write_text(xml_text, encoding="utf-8")
    return out


def write_synthetic_mzml(
    path: str | Path,
    signals: list[SyntheticPeptideSignal],
    is_reference: bool = False,
    rt_start_min: float = 0.0,
    rt_end_min: float = 10.0,
    n_scans: int = 120,
) -> Path:
    """Write a valid minimal .mzML file readable by pyteomics."""
    out = Path(path)
    rts = np.linspace(rt_start_min, rt_end_min, n_scans)
    spec_xmls: list[str] = []

    for idx, rt in enumerate(rts):
        mzs, ints = _generate_scan_peaks(float(rt), signals, is_reference=is_reference)
        mz_b64 = base64.b64encode(zlib.compress(mzs.astype("<f8").tobytes())).decode("ascii")
        int_b64 = base64.b64encode(zlib.compress(ints.astype("<f8").tobytes())).decode("ascii")

        spec_xmls.append(
            f'      <spectrum index="{idx}" id="scan={idx + 1}" defaultArrayLength="{len(mzs)}">\n'
            f'        <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1"/>\n'
            f'        <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value=""/>\n'
            f"        <scanList count=\"1\">\n"
            f"          <scan>\n"
            f'            <cvParam cvRef="MS" accession="MS:1000016" name="scan start time" '
            f'value="{float(rt):.5f}" unitCvRef="UO" unitAccession="UO:0000031" unitName="minute"/>\n'
            f"          </scan>\n"
            f"        </scanList>\n"
            f'        <binaryDataArrayList count="2">\n'
            f'          <binaryDataArray encodedLength="{len(mz_b64)}">\n'
            f'            <cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000574" name="zlib compression" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value=""/>\n'
            f"            <binary>{mz_b64}</binary>\n"
            f"          </binaryDataArray>\n"
            f'          <binaryDataArray encodedLength="{len(int_b64)}">\n'
            f'            <cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000574" name="zlib compression" value=""/>\n'
            f'            <cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value=""/>\n'
            f"            <binary>{int_b64}</binary>\n"
            f"          </binaryDataArray>\n"
            f"        </binaryDataArrayList>\n"
            f"      </spectrum>"
        )

    xml_text = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0">\n'
        '  <run id="synthetic_run">\n'
        f'    <spectrumList count="{len(spec_xmls)}">\n'
        + "\n".join(spec_xmls)
        + "\n    </spectrumList>\n  </run>\n</mzML>\n"
    )
    out.write_text(xml_text, encoding="utf-8")
    return out
