"""Tests for 3D structure parsing, auto-alignment, persistence, and FastAPI endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.core.structure import (
    analyze_structure_metadata,
    detect_structure_format,
    parse_structure_chains,
)
from hxscope.demo import create_demo_project
from hxscope.storage.project_db import ProjectDB


SAMPLE_PDB = """\
HEADER    TEST STRUCTURE
ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 10.00           C
ATOM      2  CA  GLY A   2       4.000   2.000   3.000  1.00 10.00           C
ATOM      3  CA  LEU A   3       7.000   2.000   3.000  1.00 10.00           C
ATOM      4  CA  SER B  11      10.000   2.000   3.000  1.00 10.00           C
ATOM      5  CA  VAL B  12      13.000   2.000   3.000  1.00 10.00           C
ATOM      6  CA  THR B  13      16.000   2.000   3.000  1.00 10.00           C
ATOM      7  CA  TYR B  14      19.000   2.000   3.000  1.00 10.00           C
ATOM      8  CA  ASP B  15      22.000   2.000   3.000  1.00 10.00           C
END
"""

SAMPLE_CIF = """\
data_TEST
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.label_atom_id
_atom_site.label_comp_id
_atom_site.auth_asym_id
_atom_site.auth_seq_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.pdbx_PDB_model_num
ATOM 1 CA MET A 5 1.0 2.0 3.0 1
ATOM 2 CA GLN A 6 4.0 2.0 3.0 1
ATOM 3 CA ILE A 7 7.0 2.0 3.0 1
ATOM 4 CA PHE A 8 10.0 2.0 3.0 1
ATOM 5 CA VAL A 9 13.0 2.0 3.0 1
ATOM 6 CA MET A 5 1.0 2.0 3.0 2
"""


def test_parse_pdb_and_auto_align_chain_and_offset() -> None:
    fmt = detect_structure_format("demo.pdb", SAMPLE_PDB)
    assert fmt == "pdb"
    chains = parse_structure_chains(SAMPLE_PDB, "pdb")
    assert set(chains.keys()) == {"A", "B"}
    assert len(chains["B"]) == 5

    # Project sequence has N-terminal 'GG' before 'SVTYD' -> S is at project res 3, model B res 11 -> offset = -8
    meta = analyze_structure_metadata(
        SAMPLE_PDB,
        "pdb",
        name="demo",
        source="upload:demo.pdb",
        protein_sequence="GGSVTYD",
    )
    assert meta["chain"] == "B"
    assert meta["residue_offset"] == -8
    assert meta["match_fraction"] == pytest.approx(1.0)


def test_parse_cif_first_model_only() -> None:
    fmt = detect_structure_format("demo.cif", SAMPLE_CIF)
    assert fmt == "cif"
    chains = parse_structure_chains(SAMPLE_CIF, "cif")
    assert list(chains.keys()) == ["A"]
    assert chains["A"] == [(5, "M"), (6, "Q"), (7, "I"), (8, "F"), (9, "V")]

    meta = analyze_structure_metadata(
        SAMPLE_CIF,
        "cif",
        name="cif_model",
        source="upload:demo.cif",
        protein_sequence="MQIFVKTLTG",
    )
    assert meta["chain"] == "A"
    assert meta["residue_offset"] == -4
    assert meta["match_fraction"] == pytest.approx(1.0)


def test_structure_api_upload_settings_fetch_and_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_dir = tmp_path / "demo_struct.hdxproj"
    create_demo_project(proj_dir)

    # Seed mock PFNet log_kex in project_meta to verify passthrough
    with ProjectDB(proj_dir) as db:
        seq = str(db.get_meta("protein_sequence") or "")
        db.set_meta(
            "pfnet_result",
            {
                "protein_sequence": seq,
                "log_kex": [-2.5 if i % 2 == 0 else None for i in range(len(seq))],
                "confidence": [0.95 if i % 2 == 0 else None for i in range(len(seq))],
            },
        )

    app = create_app(project_dir=proj_dir)
    client = TestClient(app)

    # Initially empty, but returns PFNet log_kex + derived dG (kJ/mol) and log10(PF)
    r0 = client.get("/api/structure")
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["loaded"] is False
    assert isinstance(d0["pfnet_log_kex"], list)
    assert len(d0["pfnet_log_kex"]) == len(seq)
    assert isinstance(d0["pfnet_dg_kj_mol"], list)
    assert len(d0["pfnet_dg_kj_mol"]) == len(seq)
    assert d0["pfnet_dg_kj_mol"][0] is None  # N-terminal residue has no amide dG
    assert any(v is not None and v > 0 for v in d0["pfnet_dg_kj_mol"])
    assert isinstance(d0["pfnet_log_pf"], list)

    # Upload PDB
    r_up = client.post(
        "/api/structure/upload",
        files={"file": ("test_model.pdb", SAMPLE_PDB.encode("utf-8"), "text/plain")},
    )
    assert r_up.status_code == 200
    d_up = r_up.json()
    assert d_up["loaded"] is True
    assert d_up["meta"]["format"] == "pdb"
    assert d_up["meta"]["name"] == "test_model"
    assert (proj_dir / "structure_model.pdb").is_file()

    # Update chain & residue offset
    r_set = client.put(
        "/api/structure/settings",
        json={"chain": "A", "residue_offset": 12},
    )
    assert r_set.status_code == 200
    assert r_set.json()["meta"]["chain"] == "A"
    assert r_set.json()["meta"]["residue_offset"] == 12

    # Invalid chain rejected
    r_bad_chain = client.put("/api/structure/settings", json={"chain": "Z"})
    assert r_bad_chain.status_code == 400

    # Load from disk path (CIF replaces PDB file cleanly)
    cif_file = tmp_path / "external_model.cif"
    cif_file.write_text(SAMPLE_CIF, encoding="utf-8")
    r_path = client.post("/api/structure/load-path", json={"path": str(cif_file)})
    assert r_path.status_code == 200
    assert r_path.json()["meta"]["format"] == "cif"
    assert (proj_dir / "structure_model.cif").is_file()
    assert not (proj_dir / "structure_model.pdb").exists()

    # Invalid remote ID rejected
    r_bad_id = client.post(
        "/api/structure/fetch",
        json={"source": "rcsb", "identifier": "../../etc/passwd"},
    )
    assert r_bad_id.status_code == 400

    # Mocked remote fetch succeeds and persists
    monkeypatch.setattr(
        "hxscope.api.structure.fetch_remote_structure",
        lambda source, ident: (SAMPLE_CIF, "cif", "1UBQ", "rcsb:1UBQ"),
    )
    r_fetch = client.post(
        "/api/structure/fetch",
        json={"source": "rcsb", "identifier": "1UBQ"},
    )
    assert r_fetch.status_code == 200
    assert r_fetch.json()["meta"]["name"] == "1UBQ"
    assert r_fetch.json()["meta"]["source"] == "rcsb:1UBQ"

    # Delete structure cleans up file and metadata
    r_del = client.delete("/api/structure")
    assert r_del.status_code == 200
    assert r_del.json()["loaded"] is False
    assert not (proj_dir / "structure_model.cif").exists()
