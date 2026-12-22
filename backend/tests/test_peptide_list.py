"""Unit tests for universal arbitrary-format Peptide List import & column mapping."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from open_hde.io.peptide_list import (
    PeptideColumnMapping,
    load_peptide_list,
    preview_peptide_list,
)


def test_arbitrary_tsv_with_custom_headers_and_sec_rt(tmp_path: Path):
    tsv = tmp_path / "custom_peptides.tsv"
    tsv.write_text(
        "# comment line\n"
        "MySeq\tResFrom\tResTo\tIonZ\tElutionSec\n"
        "K.VHVDGVTYT.F\t7\t15\t+2\t312.0\n"
        "TYTFSNPEEAKK\t13\t24\t3+\t450.0\n"
        "VHVDGVTYT\t7\t15\t2\t318.0\n",
        encoding="utf-8",
    )

    prev = preview_peptide_list(tsv)
    assert prev.detected_delimiter == "\t"
    assert prev.total_rows == 3
    assert "MySeq" in prev.columns

    mapping = PeptideColumnMapping(
        sequence="MySeq",
        start="ResFrom",
        end="ResTo",
        charge="IonZ",
        rt="ElutionSec",
        rt_unit="auto",
        duplicate_policy="average_rt",
    )
    report = load_peptide_list(tsv, mapping=mapping)
    assert report.resolved_rt_unit == "sec"
    assert report.accepted_targets == 2
    assert report.duplicate_rows_collapsed == 1

    first = report.targets[0]
    assert first.sequence == "VHVDGVTYT"
    assert first.start == 7 and first.end == 15
    assert first.charge == 2
    # Average of 312s and 318s = 315s = 5.25 min
    assert first.input_rt_min == pytest.approx(5.25, abs=1e-6)


def test_excel_without_start_end_or_charge_uses_fasta_and_defaults(tmp_path: Path):
    xlsx = tmp_path / "peptides.xlsx"
    df = pd.DataFrame(
        {
            "Peptide": ["VHVDGVTYT", "GTWEIK"],
            "RT_min": [4.2, 6.8],
        }
    )
    df.to_excel(xlsx, index=False)

    protein_seq = "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKGTWEIK"
    prev = preview_peptide_list(xlsx)
    assert prev.suggested_mapping["sequence"] == "Peptide"
    assert prev.suggested_mapping["rt"] == "RT_min"
    assert prev.suggested_rt_unit == "min"

    mapping = PeptideColumnMapping(
        sequence="Peptide",
        rt="RT_min",
        default_charges=[1, 2],
    )
    report = load_peptide_list(xlsx, mapping=mapping, protein_sequence=protein_seq)
    assert report.accepted_targets == 4  # 2 peptides x 2 default charges
    vhv = [t for t in report.targets if t.sequence == "VHVDGVTYT"]
    assert all(t.start == 7 and t.end == 15 for t in vhv)
    assert sorted(t.charge for t in vhv) == [1, 2]


def test_csv_with_hash_characters_inside_column_names(tmp_path: Path):
    csv_f = tmp_path / "ms_export.csv"
    csv_f.write_text(
        "compound #,Sequence,Start,End,z,RT (min),# fragment matches,title\n"
        '151,GSHMTQV,1,7,2,2.19,2,"Cmpd 151 #317"\n',
        encoding="utf-8",
    )
    prev = preview_peptide_list(csv_f)
    assert "Sequence" in prev.columns
    assert "compound #" in prev.columns
    assert prev.suggested_mapping["sequence"] == "Sequence"
    report = load_peptide_list(
        csv_f,
        PeptideColumnMapping(sequence="Sequence", start="Start", end="End", charge="z", rt="RT (min)"),
    )
    assert report.accepted_targets == 1
    assert report.targets[0].sequence == "GSHMTQV"
