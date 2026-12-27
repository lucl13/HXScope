"""Built-in realistic synthetic HX-MS demo project generator (`hxscope demo`)."""

from __future__ import annotations

import base64
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from hxscope.core.chemistry import DEUTERIUM_SHIFT, max_exchangeable_amides, monoisotopic_mz
from hxscope.core.fitting import _binomial_pmf, _convolve_template
from hxscope.core.isotopes import C13_SHIFT, natural_isotope_distribution
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.models import AnalysisConfig
from hxscope.pipeline import BuildSummary, InputFileEntry, build_project


@dataclass
class _DemoSignal:
    sequence: str
    charge: int
    apex_rt_min: float
    rt_sigma_min: float
    amplitude: float
    uptake_fraction: float
    bimodal: Optional[tuple[float, float, float]] = None  # (p_low, p_high, frac_high)
    contaminant_rt: Optional[float] = None
    contaminant_amp: float = 0.0
    contaminant_spike_ch: Optional[int] = None


def _write_demo_mzxml(
    path: Path,
    signals: list[_DemoSignal],
    is_reference: bool,
    rt_start: float = 2.0,
    rt_end: float = 9.0,
    n_scans: int = 240,
) -> Path:
    rts = np.linspace(rt_start, rt_end, n_scans)
    scan_xmls: list[str] = []
    scan_num = 0
    ms2_done: set[int] = set()

    for rt in rts:
        scan_num += 1
        mz_list: list[float] = []
        int_list: list[float] = []

        for sig in signals:
            env_f = float(np.exp(-0.5 * ((float(rt) - sig.apex_rt_min) / sig.rt_sigma_min) ** 2))
            contam_f = (
                float(np.exp(-0.5 * ((float(rt) - sig.contaminant_rt) / 0.085) ** 2))
                if sig.contaminant_rt is not None
                else 0.0
            )
            if env_f < 1e-3 and contam_f < 1e-3:
                continue

            mono = monoisotopic_mz(sig.sequence, sig.charge)
            p0 = natural_isotope_distribution(sig.sequence, sig.charge)
            n_exch = max_exchangeable_amides(sig.sequence)

            if is_reference or sig.uptake_fraction <= 0.0:
                probs = p0
                step = C13_SHIFT / sig.charge
            elif sig.bimodal is not None:
                p1, p2, fh = sig.bimodal
                k_len = n_exch + len(p0) + 1
                probs = (1.0 - fh) * _convolve_template(p0, _binomial_pmf(n_exch, p1), k_len) + fh * _convolve_template(p0, _binomial_pmf(n_exch, p2), k_len)
                step = DEUTERIUM_SHIFT / sig.charge
            else:
                k_len = n_exch + len(p0) + 1
                probs = _convolve_template(p0, _binomial_pmf(n_exch, sig.uptake_fraction), k_len)
                step = DEUTERIUM_SHIFT / sig.charge

            contam_probs = None
            if contam_f >= 1e-3:
                k_len = n_exch + len(p0) + 1
                contam_probs = _convolve_template(p0, _binomial_pmf(n_exch, 0.82), k_len)

            for k in range(len(probs)):
                val = sig.amplitude * env_f * float(probs[k])
                if contam_probs is not None and k < len(contam_probs):
                    val += sig.contaminant_amp * contam_f * float(contam_probs[k])
                    if sig.contaminant_spike_ch == k:
                        val += sig.contaminant_amp * 0.65 * contam_f
                if val > 5.0:
                    mz_list.append(mono + k * step)
                    int_list.append(val)

        if not mz_list:
            mzs = np.array([300.0], dtype=np.float64)
            ints = np.array([10.0], dtype=np.float64)
        else:
            mzs = np.asarray(mz_list, dtype=np.float64)
            ints = np.asarray(int_list, dtype=np.float64)
            order = np.argsort(mzs)
            mzs, ints = mzs[order], ints[order]

        inter = np.empty(len(mzs) * 2, dtype=">f8")
        inter[0::2] = mzs
        inter[1::2] = ints
        comp = zlib.compress(inter.tobytes())
        b64 = base64.b64encode(comp).decode("ascii")
        scan_xmls.append(
            f'    <scan num="{scan_num}" msLevel="1" peaksCount="{len(mzs)}" '
            f'centroided="1" retentionTime="PT{float(rt) * 60.0:.3f}S">\n'
            f'      <peaks precision="64" byteOrder="network" pairOrder="m/z-int" '
            f'compressionType="zlib" compressedLen="{len(comp)}">{b64}</peaks>\n'
            f"    </scan>"
        )

        if is_reference:
            for idx, sig in enumerate(signals):
                if idx not in ms2_done and abs(float(rt) - sig.apex_rt_min) < 0.08:
                    ms2_done.add(idx)
                    scan_num += 1
                    pmz = monoisotopic_mz(sig.sequence, sig.charge)
                    c2 = zlib.compress(np.array([200.0, 50.0], dtype=">f8").tobytes())
                    b2 = base64.b64encode(c2).decode("ascii")
                    scan_xmls.append(
                        f'    <scan num="{scan_num}" msLevel="2" peaksCount="1" '
                        f'centroided="1" retentionTime="PT{float(rt) * 60.0:.3f}S">\n'
                        f'      <precursorMz precursorCharge="{sig.charge}">{pmz:.6f}</precursorMz>\n'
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
    path.write_text(xml_text, encoding="utf-8")
    return path


def create_demo_project(output_dir: str | Path) -> BuildSummary:
    """Create a 6-peptide, 6-timepoint realistic demo `.hdxproj` bundle."""
    peptides_spec = [
        ("GSHMTQVHVDGV", 1, 12, 2, 3.20, [0.0, 0.22, 0.42, 0.68, 0.80, 0.88]),
        ("VHVDGVTYT", 7, 15, 2, 4.10, [0.0, 0.18, 0.45, 0.72, 0.84, 0.88]),
        ("TYTFSNPEEAKK", 13, 24, 2, 5.10, [0.0, 0.14, 0.34, 0.60, 0.78, 0.88]),
        ("NPEEAKKFADEM", 18, 29, 2, 6.00, [0.0, 0.12, 0.25, 0.55, 0.75, 0.88]),
        ("KFADEMAKGTW", 24, 34, 2, 6.85, [0.0, 0.28, 0.52, 0.74, 0.82, 0.88]),
        ("GTWEIKLNVTKQA", 35, 47, 3, 7.65, [0.0, 0.10, 0.20, 0.48, 0.70, 0.88]),
    ]
    timepoints = [
        ("demo_0s_ref.mzXML", "reference", 0.0, 0.0),
        ("demo_30s.mzXML", "deuterated", 30.0, 0.04),
        ("demo_100s.mzXML", "deuterated", 100.0, 0.08),
        ("demo_1000s.mzXML", "deuterated", 1000.0, 0.12),
        ("demo_10000s.mzXML", "deuterated", 10000.0, 0.15),
        ("demo_FD.mzXML", "fully_deuterated", -1.0, -0.05),
    ]

    with tempfile.TemporaryDirectory(prefix="openhde_demo_") as tmp:
        tmp_path = Path(tmp)
        fasta = tmp_path / "demo.fasta"
        protein = "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKGTWGTWEIKLNVTKQA"
        fasta.write_text(f">Demo_Protein\n{protein}\n", encoding="utf-8")
        pep_csv = tmp_path / "demo_peptides.csv"
        lines = ["Sequence,Start,End,Charge,RT_min"]
        for seq, s, e, z, rt, _ in peptides_spec:
            lines.append(f"{seq},{s},{e},{z},{rt:.2f}")
        pep_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

        entries: list[InputFileEntry] = []
        for tp_idx, (fname, role, tp_sec, drift) in enumerate(timepoints):
            sigs: list[_DemoSignal] = []
            for seq, _, _, z, ref_rt, fracs in peptides_spec:
                bimodal = (0.14, 0.78, 0.56) if (seq == "NPEEAKKFADEM" and tp_idx == 3) else None
                contam_rt = (ref_rt + drift + 0.20) if (seq == "TYTFSNPEEAKK" and tp_idx == 2) else None
                contam_amp = 7.5e4 if contam_rt is not None else 0.0
                contam_spike = 7 if contam_rt is not None else None
                sigs.append(
                    _DemoSignal(
                        sequence=seq,
                        charge=z,
                        apex_rt_min=ref_rt + drift,
                        rt_sigma_min=0.09,
                        amplitude=1.0e5,
                        uptake_fraction=fracs[tp_idx],
                        bimodal=bimodal,
                        contaminant_rt=contam_rt,
                        contaminant_amp=contam_amp,
                        contaminant_spike_ch=contam_spike,
                    )
                )
            ms_file = _write_demo_mzxml(tmp_path / fname, sigs, is_reference=(role == "reference"))
            entries.append(
                InputFileEntry(
                    path=str(ms_file),
                    role=role,  # type: ignore[arg-type]
                    state="Apo",
                    timepoint_sec=tp_sec,
                    replicate=1,
                    reference_group="rep1",
                    name=fname,
                )
            )

        return build_project(
            project_dir=output_dir,
            project_name="Demo_Protein",
            peptide_list_path=pep_csv,
            fasta_path=fasta,
            column_mapping=PeptideColumnMapping(
                sequence="Sequence", start="Start", end="End", charge="Charge", rt="RT_min"
            ),
            input_files=entries,
            config=AnalysisConfig(d2o_fraction=0.90),
        )
